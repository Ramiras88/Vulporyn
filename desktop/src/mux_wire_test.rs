use super::*;
#[test]
fn creation_binds_to_exact_receipt_or_stays_unknown() {
    let body = format!("VP43\n{ROW}END43\n");
    let ok = format!("CHANGED43 147:$9:1740288112\n{body}");
    assert_eq!(decode(1, 0, &ok).unwrap().1, Some(0));
    assert_eq!(
        decode(1, 0, &ok.replace("147:$9:", "147:$8:")).unwrap_err(),
        -6
    );
    assert_eq!(decode(1, 255, "").unwrap_err(), -2);
    // An unframed banner is not a receipt for a destructive action.
    assert_eq!(decode(2, 255, "CHANGED43bad\n").unwrap_err(), -2);
    assert_eq!(
        decode(1, 0, "CHANGED43 nonsense\nVP43\nEND43\n").unwrap_err(),
        -2
    );
    assert_eq!(
        decode(1, 255, "CHANGED43 147:$9:1740288112\n").unwrap_err(),
        -6
    );
    assert!(parse(&format!("VP43\n{}END43\n", ROW.replace("$9", "$09"))).is_err());
    assert!(create(&"a".repeat(33), "").is_err());
    assert!(create("safe", "   ").is_err());
    assert_eq!(decode(1, 44, "").unwrap_err(), -4);
    assert_eq!(decode(0, 43, "").unwrap_err(), -3);
    assert_eq!(decode(0, 255, "").unwrap_err(), -2);
    assert_eq!(decode(2, 0, &body).unwrap_err(), -2);
    assert_eq!(decode(2, 45, "").unwrap_err(), -5);
    assert_eq!(decode(2, 0, "CHANGED43\nVP43\nEND43\n").unwrap().0.len(), 0);
}
#[test]
fn tmux_format_uses_printable_separators() {
    assert!(!LIST.contains('\t'));
    assert!(parse("VP43\n1485|$0|1797612178|0|return43|/home/lab\nEND43\n").is_ok());
    assert!(parse("VP43\n1485|$0|1797612178|0|return|43|/home/lab\nEND43\n").is_err());
}
const ROW: &str = "147|$9|1740288112|1|job $()|/srv/данные\n";
#[test]
fn guarded_attach_only_uses_numeric_identity() {
    let list = parse(&format!("VP43\n{ROW}END43\n")).unwrap();
    let cmd = list[0].join();
    assert!(
        cmd.contains("attach-session")
            && cmd.contains("$9")
            && cmd.contains("147")
            && cmd.contains("1740288112")
    );
    assert!(!cmd.contains("job") && !cmd.contains(" -d") && !cmd.contains("данные"));
    assert_eq!(list[0].clients, 1);
    assert_eq!(list[0].path, "/srv/данные");
    for input in [
        "VP43\n",
        "banner\nVP43\nEND43\n",
        "VP43\n147|$9;exit|42|1|a|/b\nEND43\n",
        "VP43\n147|$9|42|1|a|/b|/c\nEND43\n",
    ] {
        assert!(parse(input).is_err());
    }
    assert!(parse(&format!("VP43\n{ROW}{ROW}END43\n")).is_err());
    assert_eq!(parse("VP43\nEND43\n").unwrap().len(), 0);
}
#[test]
fn creation_never_attaches_or_sends_keys() {
    for bad in ["", "-x", "a:b", "two words", "x'", "bad\n"] {
        assert!(create(bad, "date").is_err());
    }
    assert!(create("safe", "date\nwhoami").is_err());
    let c = create("build-2", "printf '%s' \"$HOME\"; exit 7").unwrap();
    assert!(c.contains("new-session -d") && !c.contains("send-keys") && !c.contains(" -A"));
    assert!(c.contains("exec") && c.contains("$?"));
    let row = parse(&format!("VP43\n{ROW}END43\n")).unwrap().remove(0);
    let k = row.kill();
    assert!(k.contains("kill-session") && !k.contains("job"));
}
