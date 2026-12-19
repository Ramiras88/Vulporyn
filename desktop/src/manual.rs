//! Resolve a small, non-executable subset of an interactive OpenSSH command.
//! No shell, ssh -G, Match exec, proxy, tunnel or remote command is replayed.
use super::Target;
use std::{
    env, fs,
    path::{Path, PathBuf},
};
#[derive(Default)]
struct Options {
    host: String,
    user: String,
    port: String,
    alias: String,
    known: String,
    keys: Vec<String>,
    only: String,
    agent: String,
}
fn word(v: &str) -> Option<&str> {
    if v.starts_with('"') {
        let rest = &v[1..];
        let (s, tail) = rest.split_once('"')?;
        if !tail.trim().is_empty() && !tail.trim().starts_with('#') {
            return None;
        }
        return Some(s);
    }
    let mut parts = v.split_whitespace();
    let s = parts.next()?;
    if parts.next().is_some_and(|x| !x.starts_with('#')) {
        return None;
    }
    Some(s)
}
fn apply(opts: &mut Options, key: &str, value: &str) -> Option<()> {
    let v = word(value.trim())?;
    if v.is_empty() || v.contains(['\n', '\r', '"', '\0']) {
        return None;
    }
    let field = match key {
        "hostname" => &mut opts.host,
        "user" => &mut opts.user,
        "port" => &mut opts.port,
        "hostkeyalias" => &mut opts.alias,
        "userknownhostsfile" => &mut opts.known,
        "identityfile" => {
            if opts.keys.len() >= 32 {
                return None;
            }
            opts.keys.push(v.into());
            return Some(());
        }
        "identitiesonly" if matches!(v.to_ascii_lowercase().as_str(), "yes" | "no") => {
            &mut opts.only
        }
        "identityagent" if v.eq_ignore_ascii_case("none") => &mut opts.agent,
        "stricthostkeychecking" if v.eq_ignore_ascii_case("yes") => return Some(()),
        "globalknownhostsfile" if v.eq_ignore_ascii_case("none") => return Some(()),
        _ => return None,
    };
    if field.is_empty() {
        *field = v.into()
    }
    Some(())
}
fn split(s: &str) -> Option<(String, &str)> {
    let i = s.find([' ', '\t', '='])?;
    let v = s[i..].trim_start();
    Some((
        s[..i].to_ascii_lowercase(),
        v.strip_prefix('=').unwrap_or(v).trim_start(),
    ))
}
fn read_config(opts: &mut Options, alias: &str, text: &str) -> Option<()> {
    let mut active = true;
    for raw in text.trim_start_matches('\u{feff}').lines() {
        let s = raw.trim();
        if s.is_empty() || s.starts_with('#') {
            continue;
        }
        let (key, value) = split(s)?;
        if key == "host" {
            active = false;
            for p in value.split_whitespace() {
                if p.starts_with('#') {
                    break;
                }
                if p != "*" && p.contains(['*', '?', '!', '"']) {
                    return None;
                }
                active |= p == "*" || p.eq_ignore_ascii_case(alias);
            }
            continue;
        }
        if key == "match" {
            return None;
        }
        if !active {
            continue;
        }
        match key.as_str() {
            "proxyjump" | "proxycommand" if word(value)?.eq_ignore_ascii_case("none") => continue,
            "include"
            | "proxyjump"
            | "proxycommand"
            | "canonicalizehostname"
            | "remotecommand"
            | "localcommand"
            | "knownhostscommand"
            | "certificatefile"
            | "controlpath"
            | "controlmaster" => return None,
            "hostname" | "user" | "port" | "identityfile" | "identitiesonly" | "identityagent"
            | "hostkeyalias" | "userknownhostsfile" => apply(opts, &key, value)?,
            _ => {}
        }
    }
    Some(())
}
fn local(path: &str, home: &Path) -> Option<PathBuf> {
    let p = if let Some(part) = path.strip_prefix("~/").or_else(|| path.strip_prefix("~\\")) {
        home.join(part)
    } else {
        PathBuf::from(path)
    };
    if !p.is_absolute()
        || p.to_str()?.starts_with(['\\', '/'])
        || path.contains(['%', '$', '"', '\r', '\n'])
        || p.components()
            .any(|c| matches!(c, std::path::Component::ParentDir))
    {
        return None;
    }
    if let Some(test) = env::var_os("VULPORYN_TEST_DIR") {
        let base = PathBuf::from(test);
        if !p.starts_with(base.parent()?) {
            return None;
        }
    }
    Some(p)
}
// OpenSSH also parses a port immediately after the destination. Never
// reinterpret a remote command or any argument after an explicit `--`.
fn terminal_port(args: &[String]) -> Option<(&str, &str)> {
    let (host, value) = match args {
        [host, opt] => (host, opt.strip_prefix("-p")?),
        [host, opt, value] if opt == "-p" => (host, value.as_str()),
        _ => return None,
    };
    if host.starts_with('-')
        || !value.bytes().all(|c| c.is_ascii_digit())
        || value.parse::<u16>().ok()? == 0
    {
        return None;
    }
    Some((host, value))
}
pub(super) fn resolve(args: &[String]) -> Option<(Target, Vec<String>, String)> {
    let test = env::var_os("VULPORYN_TEST_DIR");
    let home = PathBuf::from(test.clone().or_else(|| env::var_os("USERPROFILE"))?);
    let mut opts = Options::default();
    let mut file = None;
    let mut pos = 0;
    let dest = loop {
        let a = args.get(pos)?;
        pos += 1;
        if !a.starts_with('-') {
            if pos < args.len() && opts.port.is_empty() {
                let (_, port) = terminal_port(&args[pos - 1..])?;
                opts.port = port.into();
                pos = args.len();
            }
            break a;
        }
        if a == "--" {
            pos += 1;
            break args.get(pos - 1)?;
        }
        if matches!(
            a.as_str(),
            "-t" | "-tt" | "-v" | "-vv" | "-vvv" | "-q" | "-C"
        ) {
            continue;
        }
        let flag = a.get(..2)?;
        let v = if a.len() == 2 {
            pos += 1;
            args.get(pos - 1)?.as_str()
        } else {
            &a[2..]
        };
        if v.is_empty() {
            return None;
        }
        match flag {
            "-p" if opts.port.is_empty() => opts.port = v.into(),
            "-l" if opts.user.is_empty() => opts.user = v.into(),
            "-F" if file.is_none() => file = Some(v),
            "-i" => opts.keys.push(v.into()),
            "-o" => {
                let (k, s) = split(v)?;
                apply(&mut opts, &k, s)?
            }
            _ => return None,
        }
    };
    if pos != args.len() {
        return None;
    }
    let alias = if let Some((u, a)) = dest.split_once('@') {
        if !opts.user.is_empty() || u.is_empty() {
            return None;
        }
        opts.user = u.into();
        a
    } else {
        dest.as_str()
    };
    if alias.is_empty()
        || alias.starts_with('-')
        || !alias
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-:[]".contains(&b))
    {
        return None;
    }
    let cfg = match file {
        Some("none") => None,
        Some(f) => Some(local(f, &home)?),
        None => Some(home.join(".ssh").join("config")),
    };
    if let Some(c) = cfg {
        match fs::metadata(&c) {
            Ok(m) if m.is_file() && m.len() <= 1024 * 1024 => {
                read_config(&mut opts, alias, &fs::read_to_string(c).ok()?)?
            }
            Err(e) if file.is_none() && e.kind() == std::io::ErrorKind::NotFound => {}
            _ => return None,
        }
    }
    if opts.user.is_empty() {
        opts.user = env::var("USERNAME").ok()?
    }
    if opts.port.is_empty() {
        opts.port = "22".into()
    }
    let mut h = if opts.host.is_empty() {
        alias.to_owned()
    } else {
        opts.host
    };
    if h.contains(':') && !h.starts_with('[') {
        h = format!("[{h}]")
    }
    let target = Target::parse(&format!("{}@{}:{}", opts.user, h, opts.port), 0, "")?;
    if test.is_some() && (target.host != "127.0.0.1" || opts.keys.is_empty()) {
        return None;
    }
    let mut extra = vec![];
    if !opts.alias.is_empty() {
        if opts.alias.starts_with('-')
            || !opts
                .alias
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
        {
            return None;
        }
        extra.extend(["-o".into(), format!("HostKeyAlias={}", opts.alias)]);
    }
    if !opts.only.is_empty() {
        extra.extend(["-o".into(), format!("IdentitiesOnly={}", opts.only)]);
    }
    if !opts.agent.is_empty() || test.is_some() {
        extra.extend(["-o".into(), "IdentityAgent=none".into()]);
    }
    for key in opts.keys {
        let path = local(&key, &home)?;
        if !path.is_file() {
            continue;
        }
        let key = path.to_str()?.to_owned();
        if !extra.contains(&key) {
            extra.extend(["-i".into(), key])
        }
    }
    if test.is_some() && !extra.iter().any(|v| v == "-i") {
        return None;
    }
    let trust = if opts.known.is_empty() {
        home.join(".ssh").join("known_hosts")
    } else {
        local(&opts.known, &home)?
    };
    let trust = trust.to_str()?.replace('\\', "/");
    if trust.contains(['%', '$', '\r', '\n', '"']) {
        return None;
    }
    extra.extend(["-o".into(), format!("UserKnownHostsFile=\"{trust}\"")]);
    Some((target, extra, alias.into()))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "optional offline check of an explicitly selected user alias"]
    fn local_alias_check() {
        let alias = env::var("VP_CHECK_ALIAS").unwrap();
        let (target, args, _) = resolve(&[alias]).expect("unsupported configuration");
        assert!(target.port != 0 && !target.host.is_empty());
        println!(
            "resolved locally; explicit key: {}, host key alias: {}",
            args.iter().any(|a| a == "-i"),
            args.iter().any(|a| a.starts_with("HostKeyAlias="))
        );
    }
    #[test]
    fn alias_and_precedence() {
        let mut o = Options {
            port: "2201".into(),
            ..Default::default()
        };
        read_config(&mut o,"demo","Host demo\n HostName example.test\n User test\n Port 22\n HostKeyAlias local-pin\nHost *\n User ignored\n IdentityFile ~/.ssh/id_ed25519").unwrap();
        assert_eq!(
            (
                o.user.as_str(),
                o.port.as_str(),
                o.alias.as_str(),
                o.host.as_str()
            ),
            ("test", "2201", "local-pin", "example.test")
        );
        assert_eq!(o.keys.len(), 1);
    }
    #[test]
    fn port_after_destination_only() {
        let parse = |s: &str| {
            let args = s.split_whitespace().map(str::to_owned).collect::<Vec<_>>();
            terminal_port(&args).map(|(_, p)| p.to_owned())
        };
        assert_eq!(parse("user@demo -p22").as_deref(), Some("22"));
        assert_eq!(parse("user@demo -p 2222").as_deref(), Some("2222"));
        for s in [
            "user@demo -p0",
            "demo -p65536",
            "demo -p22 cat",
            "demo -- -p22",
            "demo -p+22",
            "demo -p 22 echo",
            "demo echo",
        ] {
            assert!(parse(s).is_none());
        }
    }
    #[test]
    fn no_command_replay() {
        for c in [
            "demo cmd",
            "-N demo",
            "-oProxyCommand=foo demo",
            "-L 22 demo",
            "-F relative demo",
            "-p 0 demo",
        ] {
            assert!(resolve(&c.split_whitespace().map(str::to_owned).collect::<Vec<_>>()).is_none())
        }
        assert!(read_config(&mut Options::default(), "demo", "Match exec foo").is_none());
    }
}
