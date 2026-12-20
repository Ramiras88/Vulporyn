use super::*;
fn prefix(text: &str) -> Prefix {
    let mut p = Prefix {
        mode: 1,
        ..Default::default()
    };
    for c in text.chars() {
        p.step(c as u32, 1);
    }
    p
}
#[test]
fn suggest_prefix_order_and_boundaries() {
    let mut p = prefix("git s");
    let matched = |p: &Prefix| p.candidates().map(|(_, e)| e.command).collect::<Vec<_>>();
    assert_eq!(&matched(&p)[..2], &["git status", "git show"]);
    p.step('z' as u32, 1);
    assert_eq!(p.extra, 1);
    p.step(8, 1);
    assert_eq!(p.extra, 0);
    p.step('h' as u32, 1);
    assert_eq!(matched(&p), vec!["git show"]);
    p.step(8, 1);
    assert_eq!(p.prefix(), "git s");
    assert_eq!(
        matched(&prefix("docker compose "))[0],
        "docker compose logs"
    );
    assert!(!matched(&prefix("git status")).contains(&"git status"));
    assert!(prefix("git я").blocked);
    for input in [
        "git  s", "git 's", "git $", "git s&&", " git s", "git s\t", "GIT s",
    ] {
        let p = prefix(input);
        assert!(p.extra > 0 || p.blocked);
    }
    p.step('g' as u32, 3);
    assert_eq!(p.prefix(), "git s");
}
#[test]
fn hints_local_policy_does_not_revive_stale_edits() {
    vp_suggest_enable(true);
    let input = |text| Prefix {
        mode: MODE.load(Ordering::Relaxed),
        ..prefix(text)
    };
    let old = input("git s");
    assert!(old.valid());
    vp_hint_policy(true, 4);
    assert!(!input("git").valid());
    assert!(input("git s").valid());
    vp_hint_policy(false, 2);
    assert!(vp_suggest_enabled());
    assert!(!input("git s").valid());
    vp_hint_policy(true, 2);
    assert!(!old.valid());
    assert!(input("gi").valid());
    vp_suggest_enable(false);
}

#[test]
fn suggest_only_safe_unique_commands() {
    let cmds = commands();
    assert_eq!(cmds.split('|').count(), DATA.lines().count());
    let mut seen = std::collections::HashSet::new();
    for (i, c) in cmds.split('|').enumerate() {
        assert_eq!(c, catalog()[i].command);
        assert!(seen.insert(c));
        assert!(!c.contains(['\n', '\r', '\x1b', '\'', '$', ';', '"', '`']));
    }
}
