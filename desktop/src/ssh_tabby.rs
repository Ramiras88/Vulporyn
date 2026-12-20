//! Data-only Tabby block YAML subset. Keep in sync with vp_tabby.py.
use super::{Error, SourceRow, Status};
use std::collections::HashMap;

type Map = HashMap<String, Value>;
enum Value {
    Scalar(String),
    Bool(bool),
    List(Vec<Value>),
    Map(Map),
}

fn scalar(raw: &str) -> Result<Value, Error> {
    if raw.starts_with(['\'', '"']) {
        let mut chars = raw.chars();
        let quote = chars.next().ok_or(Error::Format)?;
        let mut value = String::new();
        while let Some(c) = chars.next() {
            if c == quote {
                let tail = chars.as_str();
                if quote == '\'' && tail.starts_with('\'') {
                    chars.next();
                } else if tail.is_empty()
                    || tail.starts_with(' ') && tail.trim_start_matches(' ').starts_with('#')
                {
                    return Ok(Value::Scalar(value));
                } else {
                    break;
                }
            } else if quote == '"' && c == '\\' {
                match chars.next() {
                    Some(v @ ('\\' | '"' | '/')) => value.push(v),
                    _ => break,
                }
                continue;
            }
            value.push(c);
        }
        return Err(Error::Format);
    }
    let raw = raw
        .split_once(" #")
        .map_or(raw, |p| p.0)
        .trim_end_matches(' ');
    Ok(match raw {
        "?" | "-" => return Err(Error::Format),
        "true" | "True" | "TRUE" => Value::Bool(true),
        "false" | "False" | "FALSE" => Value::Bool(false),
        "[]" => Value::List(vec![]),
        "{}" => Value::Map(Map::new()),
        "" | "~" | "null" | "Null" | "NULL" => Value::Scalar(String::new()),
        _ if raw.starts_with(|c| "&*!|>{}[],%@`".contains(c))
            || raw.starts_with("- ")
            || raw.starts_with("? ")
            || raw.ends_with(':')
            || raw.contains(": ") =>
        {
            return Err(Error::Format)
        }
        _ => Value::Scalar(raw.to_owned()),
    })
}

fn field_pair(body: &str) -> Option<(&str, &str)> {
    let (key, value) = match body.split_once(": ") {
        Some(pair) => pair,
        None => (body.strip_suffix(':')?, ""),
    };
    let key = key.trim_end_matches(' ');
    if !key.starts_with(|c: char| c.is_ascii_alphanumeric() || c == '_')
        || !key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
    {
        return None;
    }
    Some((key, value.trim_start_matches(' ')))
}

// Expand '- key: value' to a list item and a mapping at its actual column.
type Token<'a> = (usize, &'a str, &'a str);
fn tokens(text: &str) -> Result<Vec<Token<'_>>, Error> {
    let mut tokens = Vec::new();
    for line in text.split('\n') {
        let body = line.trim_matches(' ');
        if body.is_empty() || body.starts_with('#') {
            continue;
        }
        if tokens.len() >= 65536 {
            return Err(Error::Bounds);
        }
        let indent = line.len() - line.trim_start_matches(' ').len();
        if body == "-" || body.starts_with("- ") {
            let item = body[1..].trim_start_matches(' ');
            if let Some((key, value)) = field_pair(item) {
                tokens.push((indent, "", ""));
                tokens.push((indent + body.len() - item.len(), key, value));
            } else {
                tokens.push((indent, "", item));
            }
        } else {
            let (key, value) = field_pair(body).ok_or(Error::Format)?;
            tokens.push((indent, key, value));
        }
    }
    Ok(tokens)
}

fn block(tokens: &mut &[Token<'_>], depth: usize) -> Result<Value, Error> {
    if depth > 24 {
        return Err(Error::Bounds);
    }
    let &(column, first, _) = tokens.first().ok_or(Error::Format)?;
    let mut map = Map::new();
    let mut list = Vec::new();
    while let Some(&(indent, key, raw)) = tokens.first() {
        if indent != column || first.is_empty() != key.is_empty() {
            break;
        }
        *tokens = &tokens[1..];
        let value = if raw.is_empty() || raw.starts_with('#') {
            match tokens.first() {
                Some(&(n, k, _))
                    if n > column || n == column && !key.is_empty() && k.is_empty() =>
                {
                    block(tokens, depth + 1)?
                }
                _ => Value::Scalar(String::new()),
            }
        } else {
            scalar(raw)?
        };
        if key.is_empty() {
            list.push(value);
        } else if map.insert(key.to_owned(), value).is_some() {
            return Err(Error::Format);
        }
    }
    Ok(if first.is_empty() {
        Value::List(list)
    } else {
        Value::Map(map)
    })
}

fn document(text: &str) -> Result<Map, Error> {
    if text.len() > 1024 * 1024 {
        return Err(Error::Bounds);
    }
    if text
        .chars()
        .any(|c| c != '\n' && c.is_control() || matches!(c, '\u{2028}' | '\u{2029}' | '\u{feff}'))
    {
        return Err(Error::Format);
    }
    // Encrypted vaults can precede this flag and span several lines.
    for line in text
        .split('\n')
        .filter(|line| line.starts_with("encrypted"))
    {
        if let Some(("encrypted", raw)) = field_pair(line.trim_end_matches(' ')) {
            if raw
                .split_once(" #")
                .map_or(raw, |p| p.0)
                .trim_end_matches(' ')
                != "false"
            {
                return Err(Error::Encrypted);
            }
        }
    }
    let input = tokens(text)?;
    let mut rest = input.as_slice();
    if rest.first().is_none_or(|t| t.0 != 0) {
        return Err(Error::Format);
    }
    match block(&mut rest, 0)? {
        Value::Map(root) if rest.is_empty() => Ok(root),
        _ => Err(Error::Format),
    }
}

fn records(value: Option<&Value>) -> Result<Vec<&Map>, Error> {
    let Some(Value::List(list)) = value else {
        return Err(Error::Format);
    };
    if list.len() > 4096 {
        return Err(Error::Bounds);
    }
    list.iter()
        .map(|v| match v {
            Value::Map(map) => Ok(map),
            _ => Err(Error::Format),
        })
        .collect()
}

fn field<'a>(map: &'a Map, key: &str) -> Result<&'a str, Error> {
    match map.get(key) {
        None => Ok(""),
        Some(Value::Scalar(s)) => Ok(s),
        _ => Err(Error::Format),
    }
}

fn unknown(map: &Map, keys: &[&str]) -> bool {
    map.keys().any(|k| !keys.contains(&k.as_str()))
}

const PROFILE: &[&str] = &[
    "type",
    "id",
    "name",
    "group",
    "options",
    "icon",
    "color",
    "weight",
    "disableDynamicTitle",
    "terminalColorScheme",
    "behaviorOnSessionEnd",
    "clearServiceMessagesOnConnect",
    "isTemplate",
    "isBuiltin",
];
const OPTIONS: &[&str] = &[
    "host",
    "user",
    "port",
    "auth",
    "password",
    "privateKeys",
    "privateKey",
    "identityFile",
    "passphrase",
    "keepaliveInterval",
    "keepaliveCountMax",
    "readyTimeout",
    "x11",
    "skipBanner",
    "agentForward",
    "warnOnClose",
    "algorithms",
    "scripts",
    "reuseSession",
    "input",
    "cwd",
    "rememberCwd",
    "term",
];
const ROUTES: &[&str] = &[
    "jumpHost",
    "proxyCommand",
    "socksProxyHost",
    "socksProxyPort",
    "httpProxyHost",
    "httpProxyPort",
    "forwardedPorts",
    "gateway",
    "proxy",
    "proxyJump",
    "socksProxy",
    "httpProxy",
    "tunnel",
];

// Only known non-routing options may be discarded. An unfamiliar transport
// must never become a selectable direct connection.
fn status(profile: &Map, opts: &Map) -> Result<Status, Error> {
    for record in [profile, opts] {
        for &key in ROUTES {
            match record.get(key) {
                None => (),
                Some(Value::Scalar(s)) if s.is_empty() => (),
                Some(Value::List(list)) if key == "forwardedPorts" && list.is_empty() => (),
                _ => return Ok(Status::Proxy),
            }
        }
    }
    for (record, allowed) in [(profile, PROFILE), (opts, OPTIONS)] {
        if record
            .keys()
            .any(|k| !allowed.contains(&k.as_str()) && !ROUTES.contains(&k.as_str()))
        {
            return Ok(Status::Unsupported);
        }
    }
    for key in ["isTemplate", "isBuiltin"] {
        if !matches!(profile.get(key), None | Some(Value::Bool(false))) {
            return Ok(Status::Unsupported);
        }
    }
    if field(opts, "user")?.is_empty() {
        return Ok(Status::NoUser);
    }
    if opts.contains_key("port") && field(opts, "port")?.is_empty() {
        return Ok(Status::Invalid);
    }
    match field(opts, "auth")? {
        "publicKey" | "agent" => return Ok(Status::ManualKey),
        "" | "password" | "keyboardInteractive" => (),
        _ => return Ok(Status::Unsupported),
    }
    for key in ["privateKeys", "privateKey", "identityFile"] {
        match opts.get(key) {
            None => (),
            Some(Value::Scalar(s)) if s.is_empty() => (),
            Some(Value::List(list)) if list.is_empty() => (),
            Some(Value::Map(map)) if map.is_empty() => (),
            _ => return Ok(Status::ManualKey),
        }
    }
    Ok(Status::Ready)
}

const ROOT: &[&str] = &[
    "version",
    "profiles",
    "groups",
    "profileDefaults",
    "ssh",
    "encrypted",
    "vault",
    "configSync",
    "terminal",
    "hotkeys",
    "appearance",
    "accessibility",
    "hacks",
    "recoverTabs",
    "enableAnalytics",
    "enableWelcomeTab",
    "electronFlags",
    "enableAutomaticUpdates",
    "hideTray",
    "enableExperimentalFeatures",
    "pluginBlacklist",
    "commandBlacklist",
    "providerBlacklist",
    "profileBlacklist",
    "language",
    "defaultQuickConnectProvider",
    "showProfileTree",
    "local",
    "serial",
    "telnet",
    "pluginManager",
    "clickThroughLinks",
    "titleControl",
    "colorSchemes",
];
const GROUP: &[&str] = &[
    "id",
    "name",
    "parentGroupId",
    "icon",
    "color",
    "defaults",
    "editable",
    "profiles",
];
const SSH: &[&str] = &[
    "warnOnClose",
    "winSCPPath",
    "agentType",
    "agentPath",
    "x11Display",
    "knownHosts",
    "verifyHostKeys",
    "clearServiceMessagesOnConnect",
];
const PROVIDERS: &[&str] = &["ssh", "local", "serial", "telnet", "__nonStructural"];
const DEFAULT_PROFILE: &[&str] = &[
    "disableDynamicTitle",
    "clearServiceMessagesOnConnect",
    "behaviorOnSessionEnd",
    "icon",
    "color",
    "terminalColorScheme",
    "options",
];
const DEFAULT_OPTIONS: &[&str] = &[
    "keepaliveInterval",
    "keepaliveCountMax",
    "readyTimeout",
    "x11",
    "skipBanner",
    "agentForward",
    "warnOnClose",
    "algorithms",
    "reuseSession",
    "input",
    "cwd",
    "rememberCwd",
    "term",
];

fn section<'a>(obj: &'a Map, key: &str, allowed: &[&str]) -> Result<Option<&'a Map>, Error> {
    match obj.get(key) {
        None => Ok(None),
        Some(Value::Map(value)) if !unknown(value, allowed) => Ok(Some(value)),
        _ => Err(Error::Format),
    }
}

// Never resolve inherited endpoints, authentication or routes ourselves.
fn defaults(obj: &Map, key: &str) -> Result<(), Error> {
    if let Some(providers) = section(obj, key, PROVIDERS)? {
        if let Some(ssh) = section(providers, "ssh", DEFAULT_PROFILE)? {
            section(ssh, "options", DEFAULT_OPTIONS)?;
        }
    }
    Ok(())
}

pub(super) fn parse(text: &str) -> Result<Vec<SourceRow>, Error> {
    let root = document(text)?;
    if unknown(&root, ROOT) {
        return Err(Error::Format);
    }
    section(&root, "ssh", SSH)?;
    defaults(&root, "profileDefaults")?;
    let mut groups = HashMap::new();
    if let Some(items) = root.get("groups") {
        for group in records(Some(items))? {
            defaults(group, "defaults")?;
            let id = field(group, "id")?;
            let name = field(group, "name")?;
            // Limit expansion before a single group name is fanned out to all rows.
            if name.encode_utf16().count() > 64 {
                return Err(Error::Bounds);
            }
            if let Some(value) = group.get("profiles") {
                if !matches!(value, Value::List(list) if list.is_empty()) {
                    return Err(Error::Format);
                }
            }
            if id.is_empty()
                || name.is_empty()
                || unknown(group, GROUP)
                || groups.insert(id, name).is_some()
            {
                return Err(Error::Format);
            }
        }
    }
    let mut rows = Vec::new();
    for profile in records(root.get("profiles"))? {
        let gid = field(profile, "group")?;
        let mut row = SourceRow {
            name: field(profile, "name")?.to_owned(),
            group: groups.get(gid).copied().unwrap_or(gid).to_owned(),
            ..Default::default()
        };
        if field(profile, "type")? != "ssh" {
            row.status = Status::Protocol;
        } else {
            let empty = Map::new();
            let opts = match profile.get("options") {
                Some(Value::Map(m)) => m,
                None => &empty,
                _ => return Err(Error::Format),
            };
            row.host = field(opts, "host")?.to_owned();
            row.user = field(opts, "user")?.to_owned();
            row.port = field(opts, "port")?.to_owned();
            row.status = status(profile, opts)?;
        }
        rows.push(row);
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE: &str = r#"version: 8
profiles:
  - type: ssh
    name: 'O''Brien #1' # literal hash
    group: g
    options:
      host: 2001:db8::1
      user: alice
      port: "2222"
      password: DO_NOT_COPY
      scripts:
        - send: DO_NOT_COPY
groups:
  - id: g
    name: 'ЦОД: Восток'
"#;

    #[test]
    fn route_and_key_are_local() {
        for (extra, status) in [
            ("jumpHost: gateway", Status::Proxy),
            ("proxyCommand: DO_NOT_COPY", Status::Proxy),
            ("socksProxyHost: gateway", Status::Proxy),
            ("httpProxyPort: 3128", Status::Proxy),
            ("forwardedPorts:\n        - type: Dynamic", Status::Proxy),
            ("futureTransport: hidden", Status::Unsupported),
            ("auth: publicKey", Status::ManualKey),
            ("privateKeys:\n        - DO_NOT_COPY", Status::ManualKey),
            (
                "privateKeys: []\n      jumpHost: null\n      auth: password",
                Status::Ready,
            ),
        ] {
            let data = SAMPLE
                .replace("scripts:", &format!("{extra}\n      scripts:"))
                .replace("groups:", "  - type: serial\n    name: USB\ngroups:");
            let rows = parse(&data).unwrap();
            assert_eq!(rows[0].status, status);
            assert_eq!(rows[1].status, Status::Protocol);
            assert_eq!(rows[0].user, "alice");
        }
    }

    #[test]
    fn no_default_login_or_explicit_empty_port() {
        assert_eq!(
            parse(&SAMPLE.replace("alice", "null")).unwrap()[0].status,
            Status::NoUser
        );
        assert_eq!(
            parse(&SAMPLE.replace("\"2222\"", "''")).unwrap()[0].status,
            Status::Invalid
        );
        assert_eq!(
            parse(&SAMPLE.replace("port: \"2222\"", "")).unwrap()[0].port,
            ""
        );
    }

    #[test]
    fn inert_settings_and_defaults() {
        let data = String::from(
            r#"encrypted: false
vault: DO_NOT_COPY
configSync:
  token: DO_NOT_COPY
terminal:
  colorScheme:
    name: Tabby
hotkeys:
  profile:
    ssh:custom:x:abc:
      - Ctrl-Shift-X
ssh:
  knownHosts:
    - host: elsewhere
      hash: DO_NOT_COPY
profileDefaults:
  ssh:
    disableDynamicTitle: true
    options:
      keepaliveInterval: 1500
"#,
        ) + SAMPLE
            + "    defaults:\n      ssh: {}\n";
        assert_eq!(parse(&data).unwrap()[0].status, Status::Ready);
        for bad in [
            "jumpHost: gateway",
            "port: 23",
            "unknown: route",
            "auth: publicKey",
        ] {
            assert!(matches!(
                parse(&data.replace("keepaliveInterval: 1500", bad)),
                Err(Error::Format)
            ));
            let group = data.replace(
                "ssh: {}",
                &format!("ssh:\n        options:\n          {bad}"),
            );
            assert!(matches!(parse(&group), Err(Error::Format)));
        }
        assert!(matches!(
            parse(&data.replace("knownHosts:", "proxyCommand: bad\n  knownHosts:")),
            Err(Error::Format)
        ));
    }

    #[test]
    fn encrypted() {
        for data in [
            "encrypted: true\nvault: DO_NOT_COPY",
            "encrypted: true # note",
            "encrypted: true\nvault: >-\n  DO_NOT_COPY",
            "encrypted: 'false'",
        ] {
            assert!(matches!(
                parse(&format!("{SAMPLE}{data}")),
                Err(Error::Encrypted)
            ));
        }
    }

    #[test]
    fn bad_structure_refuses_entire_file() {
        for bad in [
            "alice\n      user: bob",
            "&key alice",
            "*key",
            "!!str alice",
            "|\n        alice",
            "'alice' junk",
            "'alice",
            "[alice]",
            "{a: b}",
            ": alice",
            ":",
            "?",
            "-",
            "true",
            "alice\n      <<: *common",
            "alice\n       jumpHost: x",
            "alice\n\thost: x",
        ] {
            assert!(matches!(
                parse(&SAMPLE.replace("alice", bad)),
                Err(Error::Format)
            ));
        }
        for tail in [
            "profiles: []",
            "---\nprofiles: []",
            "  - id: g\n    name: Other",
            "proxy: enabled",
            "  - id: x\n    name: other\n    jumpHost: x",
        ] {
            assert!(matches!(
                parse(&format!("{SAMPLE}{tail}")),
                Err(Error::Format)
            ));
        }
    }

    #[test]
    fn limits() {
        let item = "- type: local\n  name: Local\n";
        let full = format!("profiles:\n{}", item.repeat(4096));
        assert_eq!(parse(&full).unwrap().len(), 4096);
        let nested: String = (0..30)
            .map(|i| format!("{}terminal:\n", " ".repeat(i)))
            .collect();
        for data in [
            full + item,
            format!("{SAMPLE}{}", "#".repeat(1024 * 1024)),
            SAMPLE.replace("ЦОД: Восток", &"😀".repeat(33)),
            format!("{SAMPLE}{nested}"),
        ] {
            assert!(matches!(parse(&data), Err(Error::Bounds)));
        }
    }

    #[test]
    fn legacy_and_group_metadata() {
        let data = SAMPLE.replace("group: g", "group: Legacy");
        assert_eq!(
            parse(data.split_once("groups:").unwrap().0).unwrap()[0].group,
            "Legacy"
        );
        assert_eq!(
            parse(&format!("{SAMPLE}    profiles: []\n")).unwrap()[0].group,
            "ЦОД: Восток"
        );
        assert!(matches!(
            parse(&format!("{SAMPLE}    profiles:\n      - type: ssh\n")),
            Err(Error::Format)
        ));
    }

    #[test]
    fn explicit_profile() {
        let rows = parse(SAMPLE).unwrap();
        assert_eq!(rows.len(), 1);
        let r = &rows[0];
        assert_eq!(r.name, "O'Brien #1");
        assert_eq!(r.host, "2001:db8::1");
        assert_eq!(r.user, "alice");
        assert_eq!(r.port, "2222");
        assert_eq!(r.group, "ЦОД: Восток");
        assert_eq!(r.status, Status::Ready);
    }
}
