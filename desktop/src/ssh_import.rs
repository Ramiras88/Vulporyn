//! Data-only SSH import. Never run ssh -G: even that can run Match exec.
use crate::ssh::Target;
use std::collections::{HashMap, HashSet};

#[path = "ssh_sources.rs"]
mod sources;
#[path = "ssh_tabby.rs"]
mod tabby;
use sources::parse_sources;

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
#[repr(u32)]
enum Status {
    Ready,
    Invalid,
    NoUser,
    Unsupported,
    Duplicate,
    ManualKey,
    Proxy,
    Protocol,
}
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(u32)]
enum Format {
    OpenSSH,
    Csv,
    Putty,
    Moba,
    Tabby,
}

impl Default for Status {
    fn default() -> Self {
        Self::Ready
    }
}

#[derive(Default, Debug)]
struct SourceRow {
    name: String,
    host: String,
    user: String,
    port: String,
    group: String,
    status: Status,
}

#[derive(Debug)]
struct Row {
    name: String,
    address: String,
    status: Status,
    group: String,
    format: Format,
}
#[derive(Debug, PartialEq)]
#[repr(u32)]
enum Error {
    Syntax = 1,
    Complex,
    Bounds,
    Empty,
    Format,
    Encrypted,
    Csv,
}
#[derive(Default)]
struct Settings {
    user: Option<String>,
    host: Option<String>,
    port: Option<String>,
    blocked: Option<Status>,
    manual_key: bool,
}
struct Block {
    patterns: Vec<String>,
    settings: Settings,
}

// Only the first '=' can be a separator. Quoted values can contain spaces.
fn fields(line: &str) -> Result<Vec<String>, Error> {
    let mut fields = Vec::new();
    let mut token = String::new();
    let mut quote = None;
    let mut equals = false;
    for c in line.chars() {
        if let Some(q) = quote {
            if c == q {
                quote = None;
            } else {
                token.push(c);
            }
        } else if c == '#' && token.is_empty() {
            break;
        } else if c == '"' || c == '\'' {
            quote = Some(c);
        } else if c == '='
            && !fields.is_empty()
            && (!token.is_empty() || fields.len() > 1 || equals)
        {
            // Inside values (for example -oOption=value), not a keyword separator.
            token.push(c);
        } else if c == ' ' || c == '\t' || c == '=' {
            if !token.is_empty() {
                fields.push(std::mem::take(&mut token));
            }
            if c == '=' {
                if equals || fields.len() != 1 {
                    return Err(Error::Syntax);
                }
                equals = true;
            }
        } else {
            token.push(c);
        }
    }
    if quote.is_some() {
        return Err(Error::Syntax);
    }
    if !token.is_empty() {
        fields.push(token);
    }
    Ok(fields)
}

// Bounded iterative matching; neither regex evaluation nor recursive backtracking.
fn matches_host(pattern: &[u8], name: &[u8]) -> bool {
    let (mut i, mut j, mut star, mut retry) = (0, 0, None, 0);
    while j < name.len() {
        if pattern.get(i) == Some(&b'*') {
            i += 1;
            star = Some(i);
            retry = j;
        } else if pattern.get(i).is_some_and(|c| *c == b'?' || *c == name[j]) {
            i += 1;
            j += 1;
        } else if let Some(after) = star {
            retry += 1;
            j = retry;
            i = after;
        } else {
            return false;
        }
    }
    pattern[i..].iter().all(|c| *c == b'*')
}

impl Settings {
    fn set(&mut self, key: &str, values: &[String]) {
        let [v] = values else {
            self.blocked = Some(if key == "proxycommand" {
                Status::Proxy
            } else {
                Status::Unsupported
            });
            return;
        };
        let lower = v.to_ascii_lowercase();
        match key {
            "user" => {
                self.user.get_or_insert_with(|| v.clone());
            }
            "hostname" => {
                self.host.get_or_insert_with(|| v.clone());
            }
            "port" => {
                self.port.get_or_insert_with(|| v.clone());
            }
            "identityfile" => self.manual_key = true,
            "identitiesonly" if lower == "yes" => self.manual_key = true,
            "proxyjump" | "proxycommand" if lower == "none" => (),
            "proxyjump" | "proxycommand" => self.blocked = Some(Status::Proxy),
            "serveraliveinterval"
            | "serveralivecountmax"
            | "connecttimeout"
            | "tcpkeepalive"
            | "compression"
            | "loglevel"
            | "visualhostkey"
            | "addkeystoagent"
            | "usekeychain" => (),
            "forwardagent" | "forwardx11" | "batchmode" | "identitiesonly" if lower == "no" => (),
            "addressfamily" if lower == "any" => (),
            "stricthostkeychecking" if lower == "ask" => (),
            _ => self.blocked = Some(Status::Unsupported),
        }
    }
    fn inherit(&mut self, other: &Self) {
        for (dst, src) in [
            (&mut self.user, &other.user),
            (&mut self.host, &other.host),
            (&mut self.port, &other.port),
        ] {
            if dst.is_none() {
                dst.clone_from(src);
            }
        }
        self.manual_key |= other.manual_key;
        self.blocked = self.blocked.or(other.blocked);
    }
    fn row(self, name: String) -> Row {
        let valid = !name.starts_with(['-', '.'])
            && !name.contains("..")
            && name.len() <= 96
            && (!name.contains(':') || name.parse::<std::net::Ipv6Addr>().is_ok());
        self.validated(name, valid)
    }
    fn validated(self, name: String, valid: bool) -> Row {
        let mut row = Row {
            name,
            address: String::new(),
            status: Status::Invalid,
            group: String::new(),
            format: Format::OpenSSH,
        };
        if !valid {
            return row;
        }
        let Some(user) = self.user else {
            row.status = Status::NoUser;
            return row;
        };
        let host = self.host.as_ref().unwrap_or(&row.name);
        let port = self.port.as_deref().unwrap_or("22");
        if port.len() > 5 || !port.bytes().all(|c| c.is_ascii_digit()) {
            return row;
        }
        let Ok(port) = port.parse::<u16>() else {
            return row;
        };
        if port == 0 || user.contains('@') || host.contains('@') {
            return row;
        }
        let mut addr = if host.contains(':') {
            let host = host
                .strip_prefix('[')
                .and_then(|s| s.strip_suffix(']'))
                .unwrap_or(host);
            let Ok(ip) = host.parse::<std::net::Ipv6Addr>() else {
                return row;
            };
            format!("{user}@[{ip}]")
        } else {
            // Some resolvers accept hexadecimal or shortened IPv4 spellings.
            // Only canonical dotted IPv4 is unambiguous in the preview.
            if host.split('.').all(|label| {
                if let Some(hex) = label
                    .strip_prefix("0x")
                    .or_else(|| label.strip_prefix("0X"))
                {
                    !hex.is_empty() && hex.bytes().all(|c| c.is_ascii_hexdigit())
                } else {
                    label.bytes().all(|c| c.is_ascii_digit())
                }
            }) && host.parse::<std::net::Ipv4Addr>().is_err()
            {
                return row;
            }
            format!("{user}@{host}")
        };
        if port != 22 {
            addr.push_str(&format!(":{port}"));
        }
        if Target::parse(&addr, 0, "").is_some() {
            row.address = addr;
            row.status = self.blocked.unwrap_or(if self.manual_key {
                Status::ManualKey
            } else {
                Status::Ready
            });
        }
        row
    }
}

#[derive(Default)]
struct Existing {
    names: HashSet<String>,
    endpoints: HashSet<String>,
}

impl Existing {
    fn check(&mut self, row: &mut Row) -> Result<(), Error> {
        if matches!(row.status, Status::Ready | Status::ManualKey) {
            let key = endpoint(&row.address).ok_or(Error::Syntax)?;
            let name = row.name.to_lowercase();
            if self.names.contains(&name) || self.endpoints.contains(&key) {
                row.status = Status::Duplicate;
            } else {
                self.names.insert(name);
                self.endpoints.insert(key);
            }
        }
        Ok(())
    }
}

// Canonicalize host, IPv6 and port, but not the case-sensitive login.
fn endpoint(address: &str) -> Option<String> {
    Target::parse(address, 0, "")?;
    let (user, dest) = address.split_once('@')?;
    let (host, tail) = if let Some(raw) = dest.strip_prefix('[') {
        let (ip, suffix) = raw.split_once(']')?;
        (
            format!("[{}]", ip.parse::<std::net::Ipv6Addr>().ok()?),
            suffix,
        )
    } else {
        let (name, suffix) = dest.split_at(dest.find(':').unwrap_or(dest.len()));
        (name.to_ascii_lowercase(), suffix)
    };
    let port = if tail.is_empty() {
        22
    } else {
        tail.strip_prefix(':')?.parse::<u16>().ok()?
    };
    Some(if port == 22 {
        format!("{user}@{host}")
    } else {
        format!("{user}@{host}:{port}")
    })
}

fn parse_config(bytes: &[u8], mut existing: Existing) -> Result<Vec<Row>, Error> {
    if bytes.len() > 1024 * 1024 {
        return Err(Error::Bounds);
    }
    let text = std::str::from_utf8(bytes).map_err(|_| Error::Syntax)?;
    let mut blocks = Vec::new();
    let mut current = Block {
        patterns: vec!["*".to_string()],
        settings: Settings::default(),
    };
    let mut ids = HashMap::new();
    let mut names = Vec::new();
    let mut count = 0;
    for line in text.trim_start_matches('\u{feff}').lines() {
        if line.chars().any(|c| c.is_control() && c != '\t') {
            return Err(Error::Syntax);
        }
        let words = fields(line)?;
        let Some((key, args)) = words.split_first() else {
            continue;
        };
        if args.is_empty() || !key.bytes().all(|c| c.is_ascii_alphanumeric()) {
            return Err(Error::Syntax);
        }
        let key = key.to_ascii_lowercase();
        if args.iter().any(|a| a.len() > 253)
            && matches!(key.as_str(), "user" | "port" | "hostname")
        {
            return Err(Error::Bounds);
        }
        match key.as_str() {
            "include" | "match" => return Err(Error::Complex),
            "host" => {
                blocks.push(current);
                current = Block {
                    patterns: Vec::new(),
                    settings: Settings::default(),
                };
                for name in args {
                    count += 1;
                    if count > 4096 {
                        return Err(Error::Bounds);
                    }
                    let pattern = name.strip_prefix('!').unwrap_or(name);
                    if pattern.is_empty()
                        || pattern.len() > 253
                        || !pattern
                            .bytes()
                            .all(|c| c.is_ascii_alphanumeric() || b"-_.*?:".contains(&c))
                    {
                        return Err(Error::Syntax);
                    }
                    // Host patterns (including !exclusions) match the original alias.
                    // Fold case only when checking saved profile names below.
                    if !name.starts_with('!')
                        && !name.contains(['*', '?'])
                        && !ids.contains_key(name)
                    {
                        ids.insert(name.clone(), names.len());
                        names.push(name.clone());
                    }
                    current.patterns.push(name.clone());
                }
            }
            k => current.settings.set(k, args),
        }
    }
    blocks.push(current);
    if names.is_empty() {
        return Err(Error::Empty);
    }
    let mut settings: Vec<_> = names.iter().map(|_| Settings::default()).collect();
    let mut declared = vec![false; names.len()];
    let mut work = 32_000_000usize;
    for block in blocks {
        if block.patterns.iter().all(|p| !p.contains(['*', '?', '!'])) {
            for p in &block.patterns {
                declared[ids[p]] = true;
                settings[ids[p]].inherit(&block.settings);
            }
            continue;
        }
        for (name, &index) in &ids {
            let mut positive = false;
            for p in &block.patterns {
                let pat = p.strip_prefix('!').unwrap_or(p);
                work = work
                    .checked_sub(pat.len() * name.len())
                    .ok_or(Error::Bounds)?;
                if matches_host(pat.as_bytes(), name.as_bytes()) {
                    positive = !p.starts_with('!');
                    if !positive {
                        break;
                    }
                }
            }
            if positive {
                declared[index] |= block.patterns.contains(name);
                settings[index].inherit(&block.settings);
            }
        }
    }
    let mut rows = Vec::new();
    for ((s, n), explicit) in settings.into_iter().zip(names).zip(declared) {
        if !explicit {
            continue;
        }
        let mut row = s.row(n);
        existing.check(&mut row)?;
        rows.push(row);
    }
    if rows.is_empty() {
        return Err(Error::Empty);
    }
    Ok(rows)
}

#[repr(C)]
struct Saved {
    name: *const u16,
    name_len: usize,
    address: *const u16,
    address_len: usize,
}

// Borrow only names and endpoints for this synchronous call. The native caller
// owns the inputs and copies each preview row before the callback returns.
#[no_mangle]
unsafe extern "C" fn vp_ssh_import(
    data: *const u8,
    size: usize,
    saved: *const Saved,
    count: usize,
    context: *mut std::ffi::c_void,
    emit: extern "C" fn(
        *mut std::ffi::c_void,
        *const u16,
        *const u16,
        u32,
        *const u16,
        u32,
    ) -> bool,
) -> u32 {
    if data.is_null() || size > 1024 * 1024 || count > 4096 || (count > 0 && saved.is_null()) {
        return Error::Bounds as u32;
    }
    let mut seen = Existing::default();
    for i in 0..count {
        let p = &*saved.add(i);
        if p.name.is_null() || p.address.is_null() || p.name_len > 32767 || p.address_len > 32767 {
            return Error::Syntax as u32;
        }
        let name = String::from_utf16_lossy(std::slice::from_raw_parts(p.name, p.name_len));
        let addr = String::from_utf16_lossy(std::slice::from_raw_parts(p.address, p.address_len));
        seen.names.insert(name.to_lowercase());
        if let Some(key) = endpoint(&addr) {
            seen.endpoints.insert(key);
        }
    }
    let rows = match parse_sources(std::slice::from_raw_parts(data, size), seen) {
        Ok(rows) => rows,
        Err(e) => return e as u32,
    };
    for r in rows {
        let name: Vec<_> = r.name.encode_utf16().chain([0]).collect();
        let addr: Vec<_> = r.address.encode_utf16().chain([0]).collect();
        let group: Vec<_> = r.group.encode_utf16().chain([0]).collect();
        if !emit(
            context,
            name.as_ptr(),
            addr.as_ptr(),
            r.status as u32,
            group.as_ptr(),
            r.format as u32,
        ) {
            return Error::Bounds as u32;
        }
    }
    0
}

#[cfg(test)]
#[path = "ssh_import_tests.rs"]
mod tests;
