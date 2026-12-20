use super::*;

#[test]
fn tabby_dispatch_and_strict_bounds() {
    let data="version: 8\nprofiles:\n  - type: ssh\n    name: QA\n    options:\n      host: qa.example\n      user: ops\n      password: DONT_IMPORT\n";
    let rows = parse_sources(data.as_bytes(), Default::default()).unwrap();
    assert_eq!(rows[0].format as u32, 4);
    assert_eq!(rows[0].address, "ops@qa.example");
    assert!(!format!("{rows:?}").contains("DONT_IMPORT"));
    assert_eq!(
        parse_sources(b"encrypted: true\nconfig: HIDDEN", Default::default()).unwrap_err(),
        Error::Encrypted
    );
    let csv = format!(
        "name,host,user,port,group\n{}",
        "web,host,user,22,QA\n".repeat(4097)
    );
    assert_eq!(
        parse_sources(csv.as_bytes(), Default::default()).unwrap_err(),
        Error::Bounds
    );
    let data = registry("").replace("\"PortNumber\"=dword:000008ae", "");
    assert_eq!(
        parse_sources(data.as_bytes(), Default::default()).unwrap()[0].status,
        Status::Invalid
    );
}

fn bookmark(fields: &str) -> String {
    format!("[Bookmarks]\nSubRep=\nImgNum=42\n[Bookmarks_1]\nSubRep=Работа\\Web\nImgNum=42\nWeb one=#109#{fields}#Terminal font#0\nOther=#98#1%example.com%23#Other#0\n")
}

#[test]
fn moba_bookmarks_do_not_discard_gateways_or_credentials() {
    let standard = "0%web.example%22%ops%%-1%-1%%%%%0%0%0%%%-1%0%0%0%%1080%%0%0%1";
    let rows = parse_sources(bookmark(standard).as_bytes(), Default::default()).unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0].format as u32, 3);
    assert_eq!(rows[0].group, "Работа\\Web");
    assert_eq!(rows[0].address, "ops@web.example");
    assert_eq!(rows[0].status, Status::Ready);
    assert_eq!(rows[1].status, Status::Protocol);
    for (index, value, status) in [
        (8, "gateway", Status::Proxy),
        (19, "1", Status::Proxy),
        (20, "socks", Status::Proxy),
        (14, "sample-key", Status::ManualKey),
        (3, "[saved]", Status::NoUser),
        (10, "bastion", Status::Proxy),
    ] {
        let mut f: Vec<_> = standard.split('%').collect();
        f[index] = value;
        let rows = parse_sources(bookmark(&f.join("%")).as_bytes(), Default::default()).unwrap();
        assert_eq!(rows[0].status, status, "field {index}");
        assert!(!format!("{rows:?}").contains(value) || value == "1");
    }
    let short = "0%web.example%22%ops%%-1%-1%%%%%0%0%0%%1080%%0%0%1";
    for suffix in ["", " ; logout"] {
        let rows = parse_sources(
            bookmark(&format!("{short}{suffix}")).as_bytes(),
            Default::default(),
        )
        .unwrap();
        assert_eq!(rows[0].status, Status::Ready);
        assert_eq!(rows[0].address, "ops@web.example");
    }
    for altered in [
        bookmark(standard).replace("ImgNum=42", "ImgNum=42\nImgNum=0"),
        bookmark(standard).replace("ImgNum=42", "ImgNum=?"),
        bookmark(&short.replace("1080", "other")),
    ] {
        assert!(parse_sources(altered.as_bytes(), Default::default()).is_err());
    }
    let bad = bookmark("0%web.example%22%ops");
    assert!(!parse_sources(bad.as_bytes(), Default::default())
        .is_ok_and(|r| r[0].status == Status::Ready));
}

fn registry(extra: &str) -> String {
    format!(
        r#"Windows Registry Editor Version 5.00

[HKEY_CURRENT_USER\Software\SimonTatham\PuTTY\SshHostKeys]
"ignored"="unrelated"
[HKEY_CURRENT_USER\Software\SimonTatham\PuTTY\Sessions\Office%20one]
"HostName"="db.example"
"PortNumber"=dword:000008ae
"Protocol"="ssh"
"UserName"="qa"
"RemoteCommand"="no-execution"
{extra}
"#
    )
}

#[test]
fn putty_unicode_and_routing() {
    let data = registry(
        "\"PublicKeyFile\"=\"demo.ppk\"\n\"ProxyMethod\"=dword:00000000\n\"ProxyHost\"=\"proxy\"",
    );
    let bytes: Vec<_> = std::iter::once(0xfeff)
        .chain(data.encode_utf16())
        .flat_map(u16::to_le_bytes)
        .collect();
    let rows = parse_sources(&bytes, Existing::default()).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].format as u32, 2);
    assert_eq!(rows[0].name, "Office one");
    assert_eq!(rows[0].address, "qa@db.example:2222");
    assert_eq!(rows[0].status, Status::ManualKey);
    assert!(!format!("{rows:?}").contains("ppk"));
    for (extra, expect) in [
        ("\"ProxyMethod\"=dword:00000005", Status::Proxy),
        ("\"ProxyType\"=dword:00000002", Status::Proxy),
        ("", Status::Ready),
    ] {
        let rows = parse_sources(registry(extra).as_bytes(), Default::default()).unwrap();
        assert_eq!(rows[0].status, expect);
    }
    for extra in [
        "\"proxyMethod\"=dword:00000001\n\"ProxyMethod\"=dword:00000000",
        "\"ProxyMethod\"=hex:00",
        "\"HOSTNAME\"=\"other\"",
    ] {
        assert!(parse_sources(registry(extra).as_bytes(), Default::default()).is_err());
    }
}

#[test]
fn reject_bad_csv_without_partial_commit() {
    for text in [
        "name,host,user,port,group,secret\na,b,c,22,,hidden",
        "name,host,user,port,group\na,b,c,22,X\na,b,c",
        "name,host,user,port,group\n\"a\"b,b,c,22,X",
        "name,host,user,port,group\na,b,c,22,\"broken",
    ] {
        assert!(parse_sources(text.as_bytes(), Existing::default()).is_err());
    }
}

#[test]
fn csv_source_preserves_groups_and_checks_the_actual_destination() {
    let data = "\u{feff}host,port,group,name,user\r\n192.0.2.1,22,Дом,\"База, 1\",dev\r\n192.0.2.1,,X,alias,dev\r\n2001:db8::2,2022,,db,ops\r\nx,0,,bad,ops\r\n";
    let rows = parse_sources(data.as_bytes(), Existing::default()).unwrap();
    assert_eq!(rows.len(), 4);
    assert_eq!(rows[0].name, "База, 1");
    assert_eq!(rows[0].group, "Дом");
    assert_eq!(rows[0].format as u32, 1);
    assert_eq!(rows[0].address, "dev@192.0.2.1");
    assert_eq!(rows[1].status, Status::Duplicate);
    assert_eq!(rows[2].address, "ops@[2001:db8::2]:2022");
    assert_eq!(rows[3].status, Status::Invalid);
}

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
