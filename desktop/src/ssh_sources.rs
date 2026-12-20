//! Untrusted local exports. Each grammar produces only inert SSH metadata.
use super::{parse_config, Error, Existing, Format, Row, Settings, SourceRow, Status};

fn label(s: &str, max: usize) -> bool {
    s.trim() == s && s.encode_utf16().count() <= max && !s.chars().any(|c| {
        c.is_control() || matches!(c, '\u{061c}' | '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2060}'..='\u{206f}' | '\u{feff}')
    })
}

fn project(raw: SourceRow, format: Format, seen: &mut Existing) -> Result<Row, Error> {
    let good_name = !raw.name.is_empty() && label(&raw.name, 96);
    let good_group = label(&raw.group, 64);
    let name = if good_name {
        raw.name
    } else {
        "—".to_owned()
    };
    let settings = Settings {
        user: (!raw.user.is_empty()).then_some(raw.user),
        host: Some(raw.host),
        port: (!raw.port.is_empty()).then_some(raw.port),
        ..Settings::default()
    };
    let mut row = settings.validated(name, good_name && good_group);
    row.format = format;
    if good_group {
        row.group = raw.group;
    }
    if row.status == Status::Ready || !matches!(raw.status, Status::Ready | Status::ManualKey) {
        row.status = raw.status;
    }
    seen.check(&mut row)?;
    Ok(row)
}

pub(super) fn parse_sources(bytes: &[u8], mut seen: Existing) -> Result<Vec<Row>, Error> {
    if bytes.len() > 1024 * 1024 {
        return Err(Error::Bounds);
    }
    let utf16 = bytes.starts_with(&[0xff, 0xfe]);
    let decoded;
    let text = if utf16 {
        if bytes.len() % 2 != 0 {
            return Err(Error::Format);
        }
        let units: Vec<_> = bytes[2..]
            .chunks_exact(2)
            .map(|p| u16::from_le_bytes([p[0], p[1]]))
            .collect();
        decoded = String::from_utf16(&units).map_err(|_| Error::Format)?;
        &decoded[..]
    } else {
        std::str::from_utf8(bytes).map_err(|_| Error::Format)?
    };
    let text = text
        .strip_prefix('\u{feff}')
        .unwrap_or(text)
        .replace("\r\n", "\n");
    if text
        .chars()
        .any(|c| c.is_control() && !matches!(c, '\n' | '\t'))
    {
        return Err(Error::Format);
    }
    let first = text
        .lines()
        .map(str::trim)
        .find(|s| !s.is_empty() && !s.starts_with('#'))
        .ok_or(Error::Empty)?;
    let (format, raw) = if matches!(first, "Windows Registry Editor Version 5.00" | "REGEDIT4") {
        (Format::Putty, putty(&text)?)
    } else if utf16 {
        return Err(Error::Format);
    } else if first.starts_with("[Bookmarks") {
        (Format::Moba, bookmarks(&text)?)
    } else if first.contains(',')
        && first
            .split(',')
            .any(|v| v.trim_matches('"').eq_ignore_ascii_case("host"))
    {
        (Format::Csv, csv(&text)?)
    } else if text.lines().any(|line| {
        line.split_once(':').is_some_and(|(key, _)| {
            matches!(
                key.trim_end_matches([' ', '\t']),
                "profiles" | "groups" | "encrypted"
            )
        })
    }) {
        (Format::Tabby, super::tabby::parse(&text)?)
    } else {
        return parse_config(bytes, seen);
    };
    if raw.len() > 4096 {
        return Err(Error::Bounds);
    }
    if raw.is_empty() {
        return Err(Error::Format);
    }
    raw.into_iter()
        .map(|row| project(row, format, &mut seen))
        .collect()
}

// Single physical record per line. A newline cannot be part of any allowed field.
fn record(line: &str) -> Result<[String; 5], Error> {
    let mut input = line.chars().peekable();
    let mut cols: [String; 5] = Default::default();
    for (i, col) in cols.iter_mut().enumerate() {
        if input.peek() == Some(&'"') {
            input.next();
            loop {
                match input.next().ok_or(Error::Csv)? {
                    '"' if input.peek() == Some(&'"') => {
                        input.next();
                        col.push('"');
                    }
                    '"' => break,
                    c => col.push(c),
                }
            }
        } else {
            while let Some(&v) = input.peek() {
                if v == ',' {
                    break;
                }
                if v == '"' {
                    return Err(Error::Csv);
                }
                col.push(v);
                input.next();
            }
        }
        if input.next() != (i < 4).then_some(',') {
            return Err(Error::Csv);
        }
    }
    Ok(cols)
}

fn csv(text: &str) -> Result<Vec<SourceRow>, Error> {
    let mut lines = text.lines().filter(|l| !l.trim().is_empty());
    let header = record(lines.next().ok_or(Error::Csv)?)?;
    let col = |key: &str| {
        header
            .iter()
            .position(|v| v.eq_ignore_ascii_case(key))
            .ok_or(Error::Csv)
    };
    let (n, h, u, p, g) = (
        col("name")?,
        col("host")?,
        col("user")?,
        col("port")?,
        col("group")?,
    );
    let mut out = Vec::new();
    for line in lines {
        if out.len() >= 4096 {
            return Err(Error::Bounds);
        }
        let mut r = record(line)?;
        let mut take = |index: usize| std::mem::take(&mut r[index]);
        out.push(SourceRow {
            name: take(n),
            host: take(h),
            user: take(u),
            port: take(p),
            group: take(g),
            status: Status::Ready,
        });
    }
    Ok(out)
}
// A .reg is never applied or opened via ShellExecute. Retain only the session
// section and a bounded allowlist of values, not the rest of the registry tree.
fn session_name(value: &str) -> Result<String, Error> {
    let mut raw = Vec::new();
    let mut it = value.bytes();
    while let Some(c) = it.next() {
        if c == b'%' {
            let digits = [
                it.next().ok_or(Error::Format)?,
                it.next().ok_or(Error::Format)?,
            ];
            if !digits.iter().all(u8::is_ascii_hexdigit) {
                return Err(Error::Format);
            }
            raw.push(
                u8::from_str_radix(std::str::from_utf8(&digits).map_err(|_| Error::Format)?, 16)
                    .map_err(|_| Error::Format)?,
            );
        } else {
            raw.push(c)
        }
    }
    String::from_utf8(raw).map_err(|_| Error::Format)
}

fn reg_str(value: &str) -> Result<String, Error> {
    let body = value
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .ok_or(Error::Format)?;
    let mut chars = body.chars();
    let mut out = String::new();
    while let Some(c) = chars.next() {
        match c {
            '\\' => match chars.next() {
                Some(c @ ('\\' | '"')) => out.push(c),
                _ => return Err(Error::Format),
            },
            '"' => return Err(Error::Format),
            _ => out.push(c),
        }
    }
    Ok(out)
}
fn dword(value: &str) -> Result<u32, Error> {
    let val = value.strip_prefix("dword:").ok_or(Error::Format)?;
    if val.len() != 8 || !val.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err(Error::Format);
    }
    u32::from_str_radix(val, 16).map_err(|_| Error::Format)
}

#[derive(Default)]
struct PuttySession {
    data: SourceRow,
    seen: std::collections::HashSet<String>,
    ssh: bool,
    proxy: bool,
    proxy_options: bool,
    manual: bool,
}
impl PuttySession {
    fn set(&mut self, line: &str) -> Result<(), Error> {
        let (key, value) = line
            .strip_prefix('"')
            .and_then(|s| s.split_once("\"="))
            .ok_or(Error::Format)?;
        if key.contains(['"', '\\']) {
            return Err(Error::Format);
        }
        let key = key.to_ascii_lowercase();
        match key.as_str() {
            "hostname" => self.data.host = reg_str(value)?,
            "username" => self.data.user = reg_str(value)?,
            "portnumber" => self.data.port = dword(value)?.to_string(),
            "protocol" => self.ssh = reg_str(value)?.eq_ignore_ascii_case("ssh"),
            "publickeyfile" | "detachedcertificate" => self.manual |= !reg_str(value)?.is_empty(),
            "proxymethod" | "proxytype" => self.proxy |= dword(value)? != 0,
            "proxyhost" | "proxytelnetcommand" | "proxycommand" => {
                self.proxy_options |= !reg_str(value)?.is_empty()
            }
            _ => return Ok(()),
        }
        if !self.seen.insert(key) {
            return Err(Error::Format);
        }
        Ok(())
    }
    fn finish(mut self) -> SourceRow {
        self.data.status = if !self.ssh {
            Status::Protocol
        } else if self.data.port.is_empty() {
            Status::Invalid
        } else if self.proxy
            || self.proxy_options
                && !self.seen.contains("proxymethod")
                && !self.seen.contains("proxytype")
        {
            Status::Proxy
        } else if self.manual {
            Status::ManualKey
        } else {
            Status::Ready
        };
        self.data
    }
}
fn putty(text: &str) -> Result<Vec<SourceRow>, Error> {
    const PREFIX: &str = r"HKEY_CURRENT_USER\Software\SimonTatham\PuTTY\Sessions\";
    let mut out = Vec::new();
    let mut session: Option<PuttySession> = None;
    let mut sections = std::collections::HashSet::new();
    let mut lines = text
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty() && !s.starts_with(';'));
    if !matches!(
        lines.next(),
        Some("Windows Registry Editor Version 5.00" | "REGEDIT4")
    ) {
        return Err(Error::Format);
    }
    for line in lines {
        if let Some(key) = line.strip_prefix('[') {
            if let Some(s) = session.take() {
                out.push(s.finish())
            }
            let key = key.strip_suffix(']').ok_or(Error::Format)?;
            if key.starts_with('-') {
                return Err(Error::Format);
            }
            if !key
                .get(..PREFIX.len())
                .is_some_and(|s| s.eq_ignore_ascii_case(PREFIX))
            {
                continue;
            }
            let raw = &key[PREFIX.len()..];
            if raw.is_empty() || raw.contains('\\') {
                return Err(Error::Format);
            }
            let name = session_name(raw)?;
            if name.eq_ignore_ascii_case("Default Settings") {
                continue;
            }
            if !sections.insert(raw.to_ascii_lowercase()) {
                return Err(Error::Format);
            }
            if sections.len() > 4096 {
                return Err(Error::Bounds);
            }
            session = Some(PuttySession {
                data: SourceRow {
                    name,
                    ..Default::default()
                },
                ..Default::default()
            });
        } else if let Some(s) = &mut session {
            s.set(line)?
        }
    }
    if let Some(s) = session {
        out.push(s.finish())
    }
    Ok(out)
}
// MobaXterm's SSH records use positional fields. Interpret only known layouts;
// never copy the password slot, terminal settings, command or identity path.
fn bookmark(name: &str, value: &str, group: &str) -> Result<SourceRow, Error> {
    let mut row = SourceRow {
        name: name.into(),
        group: group.into(),
        ..Default::default()
    };
    let (icon, data) = value
        .strip_prefix('#')
        .and_then(|v| v.split_once('#'))
        .ok_or(Error::Format)?;
    if icon.is_empty() || !icon.bytes().all(|v| v.is_ascii_digit()) {
        return Err(Error::Format);
    }
    let (settings, _) = data.split_once('#').ok_or(Error::Format)?;
    let settings = settings.trim_end_matches(' ');
    let settings = settings
        .strip_suffix("; logout")
        .unwrap_or(settings)
        .trim_end_matches(' ');
    let fields: Vec<_> = settings.split('%').take(65).collect();
    if fields[0].is_empty() || !fields[0].bytes().all(|c| c.is_ascii_digit()) {
        return Err(Error::Format);
    }
    if fields[0] != "0" {
        row.status = Status::Protocol;
        return Ok(row);
    }
    let short = fields.len() == 20
        && fields[5..]
            == [
                "-1", "-1", "", "", "", "", "0", "0", "0", "", "1080", "", "0", "0", "1",
            ];
    if !short && !(24..=64).contains(&fields.len()) {
        return Err(Error::Format);
    }
    let get = |i: usize| fields.get(i).copied().unwrap_or("");
    row.host = get(1).into();
    row.port = get(2).into();
    if !get(3).starts_with(['[', '<']) {
        row.user = get(3).into()
    }
    if !short {
        if [8, 10, 15, 20, 22, 26, 35, 36]
            .iter()
            .any(|&i| !get(i).is_empty())
            || !matches!(get(9), "" | "22")
            || !matches!(get(19), "" | "0")
        {
            row.status = Status::Proxy;
        } else if !matches!(get(27), "" | "0" | "1") || get(12) != "0" {
            row.status = Status::Unsupported;
        } else if !get(14).is_empty() {
            row.status = Status::ManualKey
        }
    }
    if row.port.is_empty() {
        row.status = Status::Invalid
    }
    Ok(row)
}
fn bookmarks(text: &str) -> Result<Vec<SourceRow>, Error> {
    let mut out = Vec::new();
    let mut group = None;
    let mut image = false;
    let mut has_rows = false;
    let mut sections = std::collections::HashSet::new();
    for line in text.lines() {
        if line.trim().is_empty() || line.trim_start().starts_with(';') {
            continue;
        }
        if let Some(section) = line.strip_prefix('[').and_then(|v| v.strip_suffix(']')) {
            if !(section == "Bookmarks"
                || section
                    .strip_prefix("Bookmarks_")
                    .is_some_and(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit())))
                || !sections.insert(section)
            {
                return Err(Error::Format);
            }
            if sections.len() > 4097 {
                return Err(Error::Bounds);
            }
            group = None;
            image = false;
            has_rows = false;
            continue;
        }
        if sections.is_empty() {
            return Err(Error::Format);
        }
        let (key, value) = line.split_once('=').ok_or(Error::Format)?;
        match key {
            "SubRep" => {
                if group.is_some() || has_rows {
                    return Err(Error::Format);
                }
                group = Some(if label(value, 64) { value } else { "\0" });
            }
            "ImgNum" => {
                if image
                    || has_rows
                    || value.is_empty()
                    || !value.bytes().all(|c| c.is_ascii_digit())
                {
                    return Err(Error::Format);
                }
                image = true;
            }
            _ => {
                if out.len() >= 4096 {
                    return Err(Error::Bounds);
                }
                out.push(bookmark(key, value, group.unwrap_or(""))?);
                has_rows = true;
            }
        }
    }
    Ok(out)
}
