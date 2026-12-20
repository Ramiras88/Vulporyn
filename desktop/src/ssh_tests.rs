use super::*;

#[test]
fn portable_managed_trust() {
    let t = Target::parse("lab@127.0.0.1:2222", 0, "").unwrap();
    let (a, vars) = t.config_mode(true).expect("isolated portable route");
    assert_eq!(a, t.config_mode(true).unwrap().0);
    assert_eq!(vars["SSH_ASKPASS_REQUIRE"], "never");
    for opt in [
        "StrictHostKeyChecking=ask",
        "GlobalKnownHostsFile=none",
        "HashKnownHosts=yes",
        "PubkeyAuthentication=no",
        "IdentityAgent=none",
        "IdentityFile=none",
        "GSSAPIAuthentication=no",
        "HostbasedAuthentication=no",
    ] {
        assert!(a.iter().any(|s| s == opt), "{opt}");
    }
    let value = a
        .iter()
        .find_map(|s| s.strip_prefix("UserKnownHostsFile="))
        .unwrap();
    let file = PathBuf::from(value.trim_matches('"'));
    let dir = file.parent().unwrap();
    assert!(dir.starts_with(env::temp_dir()) && dir != env::temp_dir());
    assert!(dir.is_dir() && !file.exists());
    assert!(Target::parse("lab@127.0.0.1", 3, "")
        .unwrap()
        .config_mode(true)
        .is_err());
    std::fs::write(&file, b"fixture").unwrap();
    clear_portable_trust();
    assert!(!dir.exists());
}

#[test]
fn retry_only_plain_managed_key_session() {
    let mut t = Target::parse("demo@127.0.0.1:2222", 0, "").unwrap();
    for auth in [0, 1, 3] {
        t.auth = auth;
        assert!(!t.retry_allowed());
    }
    t.auth = 2;
    assert!(!t.retry_allowed());
    t.key = std::env::current_exe()
        .unwrap()
        .to_string_lossy()
        .into_owned();
    t.attach_once = Some("never replay".to_owned());
    assert!(!t.retry_allowed());
    t.attach_once = None;
    t.manual_options.push("-v".into());
    assert!(!t.retry_allowed());
    t.manual_options.clear();
    assert!(t.retry_allowed());
    let original = t.arguments();
    let mut args = original.clone();
    t.restrict_retry(&mut args).unwrap();
    for rule in [
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "ConnectionAttempts=1",
        "PreferredAuthentications=publickey",
        "IdentityAgent=none",
        "IdentitiesOnly=yes",
        "PermitLocalCommand=no",
        "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no",
    ] {
        assert!(args.iter().any(|a| a == rule), "missing {rule}");
    }
    assert!(!args.iter().any(|a| a == "StrictHostKeyChecking=ask"));
    assert_eq!(args.last().unwrap(), "127.0.0.1");
    assert_eq!(t.arguments(), original);
}

// Optional fixture run; requires a disposable, pre-pinned loopback server.
#[test]
#[ignore = "requires isolated loopback fixture"]
fn pinned_loopback() {
    let port = env::var("VP_FIXTURE_PORT").unwrap().parse::<u16>().unwrap();
    let path = PathBuf::from(env::var_os("VULPORYN_TEST_DIR").unwrap());
    assert!(path.join("known_hosts").is_file());
    let t = Target::parse(
        &format!("demo@127.0.0.1:{port}"),
        2,
        &env::var("VP_FIXTURE_KEY").unwrap(),
    )
    .unwrap();
    let mut session = crate::session::Session::remote(t.clone(), 120, 26, || {}).unwrap();
    fn wait(s: &crate::session::Session, token: &str) -> bool {
        for _ in 0..140 {
            let view = s
                .snapshot()
                .iter()
                .filter_map(|cell| char::from_u32(cell.ch))
                .collect::<String>();
            if view.contains(token) {
                return true;
            }
            if s.exited() {
                eprintln!(
                    "fixture exit: {}",
                    view.split_whitespace()
                        .take(35)
                        .collect::<Vec<_>>()
                        .join(" ")
                );
                return false;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        false
    }
    if env::var_os("VP_BAD_PIN").is_some() {
        for _ in 0..100 {
            if session.exited() {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        assert!(session.exited(), "wrong host key must end the session");
        let (args, vars) = t.config().unwrap();
        let r = std::process::Command::new(Target::program())
            .args(args)
            .envs(vars)
            .output()
            .unwrap();
        assert!(!r.status.success());
        assert!(
            String::from_utf8_lossy(&r.stderr).contains("REMOTE HOST IDENTIFICATION HAS CHANGED")
        );
        return;
    }
    assert!(wait(&session, "VULPORYN_READY"));
    session.input(b"one\r");
    assert!(wait(&session, "received:one"));
    let mut other = session.duplicate(110, 25, || {}).unwrap();
    assert!(wait(&other, "VULPORYN_READY"));
    other.input(b"two\r");
    assert!(wait(&other, "received:two"));
    assert!(session.busy());
}
#[test]
fn reject_ambiguous_destinations() {
    for invalid in [
        "-oProxyCommand=x",
        "me@-help",
        "-V@host",
        "me@host:0",
        "me@host:65536",
        "me@@host",
        "me@host:-1",
        "me@host\nls",
        "user@foo bar",
        "u@1:2:3",
        "@host",
        "u@host:",
        "u@host:/abc",
        "u@[notipv6]",
        "u@.test",
        "u@127.0.0.999",
    ] {
        assert!(Target::parse(invalid, 0, "").is_none(), "{invalid:?}");
    }
    assert!(Target::parse("u@host", 2, "relative").is_none());
    assert!(Target::parse("u@host", 4, "").is_none());
}
#[test]
fn addresses_and_auth() {
    for addr in [
        "user@my-host.local",
        "user@10.1.1.5:2022",
        "test@[::1]:2200",
        "name@server",
    ] {
        let t = Target::parse(addr, 0, "").unwrap();
        let args = t.arguments();
        assert_eq!(args.last().unwrap(), &t.host);
        assert!(args.contains(&"StrictHostKeyChecking=ask".to_string()));
        assert!(args.contains(&"ClearAllForwardings=yes".to_owned()));
    }
    let p = Target::parse("admin@demo.example:2222", 1, "").unwrap();
    assert_eq!(p.port, 2222);
    assert!(p
        .arguments()
        .contains(&"PreferredAuthentications=password".to_owned()));
    let a = Target::parse("admin@demo.example", 3, "").unwrap();
    assert_eq!(a.port, 22);
    assert!(a.arguments().contains(&"IdentityFile=none".to_owned()));
}
