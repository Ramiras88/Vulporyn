use super::*;

#[test]
fn one_long_host_block_for_a_full_manager() {
    let names = (0..4096)
        .map(|i| format!("node{i}"))
        .collect::<Vec<_>>()
        .join(" ");
    let input = format!("User demo\nHost {names}\n");
    let rows = parse_config(input.as_bytes(), Existing::default()).unwrap();
    assert_eq!(rows.len(), 4096);
    assert_eq!(rows[4095].address, "demo@node4095");
}

#[test]
fn bare_ipv6_alias_and_bracketed_hostname() {
    let rows = parse_config(
        b"Host 2001:db8::1 db-a\nUser ops\nHost db-a\n HostName [2001:db8::2]",
        Existing::default(),
    )
    .unwrap();
    assert_eq!(rows[0].address, "ops@[2001:db8::1]");
    assert_eq!(rows[1].address, "ops@[2001:db8::2]");
}

#[test]
fn refuse_ambiguous_hex_numeric_hosts() {
    for host in ["0xc0000201", "192.0.2.0x01"] {
        let data = format!("User demo\nHost test\n  HostName {host}\n");
        assert_eq!(
            parse_config(data.as_bytes(), Existing::default()).unwrap()[0].status,
            Status::Invalid
        );
    }
}

#[test]
fn first_match_and_literal_hosts_only() {
    let rows = parse_config(b"\xef\xbb\xbfHost web* !web2\r\n User Ops\nHost web1 web2\n Port=00222\nHost WEB1\n HostName = \"server.example\" # comment\nHost *\n User qa\n Port 44\n", Default::default()).unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0].address, "Ops@web1:222");
    assert_eq!(rows[1].address, "qa@web2:222");
    assert!(rows[..2].iter().all(|r| r.status == Status::Ready));
    assert_eq!(rows[2].address, "qa@server.example:44");
    assert_eq!(rows[2].status, Status::Duplicate);
}

#[test]
fn host_pattern_case_cannot_drop_a_jump_or_change_a_port() {
    let rows = parse_config(
        b"User ops\nHost db-a db-b\nHost db-* !DB-A !db-b\n ProxyJump jump\n\
          Host WEB-?\n Port 2222\nHost web-a\nHost *\n Port 2200\n",
        Existing::default(),
    )
    .unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0].status, Status::Proxy);
    assert_eq!(rows[1].status, Status::Ready);
    assert_eq!(rows[2].address, "ops@web-a:2200");
}

#[test]
fn one_bad_route_never_becomes_a_direct_connection() {
    for bad in [
        "ProxyJump gateway",
        "ProxyCommand ssh -oBatchMode=yes gateway -W %h:%p",
        "ProxyCommand do not run",
        "RemoteCommand example",
        "LocalForward 1234 host:44",
        "Unknown yes",
        "StrictHostKeyChecking no",
        "ForwardAgent yes",
    ] {
        let input = format!("User demo\nHost good\n ServerAliveInterval 15\nHost bad\n {bad}\n");
        let rows = parse_config(input.as_bytes(), Default::default()).unwrap();
        assert_eq!(rows[0].status, Status::Ready);
        assert_ne!(rows[1].status, Status::Ready);
    }
}

#[test]
fn complex_scope_must_not_return_partial_results() {
    for tail in [
        "Include extra.conf",
        "Match exec never",
        "inCLude=other",
        "Host broken\n User \"unterminated",
        "Host x\0y",
        "Host x\rUser root",
    ] {
        let data = format!("Host valid\n User test\n{tail}");
        assert!(
            parse_config(data.as_bytes(), Default::default()).is_err(),
            "{tail}"
        );
    }
    assert!(parse_config(&[255], Default::default()).is_err());
    assert!(parse_config(&vec![b' '; 1024 * 1024 + 1], Default::default()).is_err());
    assert!(parse_config("Host sample\n".repeat(4097).as_bytes(), Default::default()).is_err());
}

#[test]
fn missing_user_and_invalid_destination_are_not_guessed() {
    let rows = parse_config(b"Host x\nHost *\n Port 22", Default::default()).unwrap();
    assert_eq!(rows[0].status, Status::NoUser);
    for value in [
        "Port 0",
        "Port 65536",
        "User a@b",
        "HostName %h.local",
        "HostName 192.0.2.999",
        "HostName foo:23",
        "HostName --bad",
        "User 'bad name'",
    ] {
        let data = format!("Host test\n {value}\nHost *\n User demo");
        assert_eq!(
            parse_config(data.as_bytes(), Default::default()).unwrap()[0].status,
            Status::Invalid
        );
    }
}

#[test]
fn duplicate_alias_and_canonical_address_are_blocked() {
    let mut existing = Existing::default();
    existing.names.insert("taken".into());
    existing.endpoints.insert("demo@same.example".into());
    let input = b"User demo\nHost Taken\nHost second\n HostName Same.Example\n Port 22\nHost a b\n HostName 2001:0db8::1\nHost c\n HostName 2001:db8::1\n Port 2222";
    let rows = parse_config(input, existing).unwrap();
    assert_eq!(
        rows.iter()
            .filter(|r| r.status == Status::Ready)
            .map(|r| r.address.as_str())
            .collect::<Vec<_>>(),
        ["demo@[2001:db8::1]", "demo@[2001:db8::1]:2222"]
    );
}

#[test]
fn key_metadata_is_not_a_default_import() {
    let rows = parse_config(b"User demo\nHost a\n IdentityFile \"~/.ssh/not a real key\"\nHost b\n IdentitiesOnly yes\nHost c\n ProxyJump none", Default::default()).unwrap();
    assert_eq!(rows[0].status, Status::ManualKey);
    assert_eq!(rows[0].address, "demo@a");
    assert_eq!(rows[1].status, Status::ManualKey);
    assert_eq!(rows[2].status, Status::Ready);
}

#[test]
fn negated_named_host_is_not_an_import_candidate() {
    let rows = parse_config(
        b"User tester\nHost ok\nHost denied !denied\n ProxyJump via\n",
        Default::default(),
    )
    .unwrap();
    assert_eq!(
        rows.iter()
            .filter(|r| r.status == Status::Ready)
            .map(|r| r.name.as_str())
            .collect::<Vec<_>>(),
        ["ok"]
    );
}
