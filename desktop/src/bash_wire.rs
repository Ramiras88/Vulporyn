//! Bounded, memory-only selection from the fixed Bash history probe.
use std::collections::HashMap;

pub(super) const MAX_STDOUT: usize = 65541;

// Intentionally small: never normalize whitespace, replace invalid bytes or
// extrapolate a command from arbitrary shell syntax or pasted prose.
fn simple(line: &str) -> bool {
    if line.len() > 512
        || !line
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b" _./-".contains(&b))
    {
        return false;
    }
    const TOOLS: &[&str] = &[
        "ls",
        "pwd",
        "cd",
        "du",
        "df",
        "free",
        "uptime",
        "date",
        "whoami",
        "id",
        "uname",
        "ps",
        "top",
        "htop",
        "ss",
        "ip",
        "journalctl",
        "systemctl",
        "nginx",
        "tail",
        "head",
        "cat",
        "less",
        "stat",
        "lsblk",
        "find",
        "which",
        "git",
        "docker",
        "podman",
        "kubectl",
        "grep",
        "wc",
        "sort",
        "hostname",
        "tree",
        "dmesg",
    ];
    let mut words = line.split(' ');
    TOOLS.contains(&words.next().unwrap_or_default())
        && !line.ends_with(' ')
        && !words.any(sensitive)
}

fn sensitive(word: &str) -> bool {
    const MARKERS: &[&str] = &[
        "pass",
        "pwd",
        "secret",
        "token",
        "key",
        "auth",
        "bearer",
        "basic",
        "cookie",
        "credential",
        "login",
        "private",
        "session",
        "shadow",
        ".env",
        ".netrc",
        ".ssh",
        ".pem",
        ".p12",
        ".pfx",
        ".pgp",
        ".gpg",
        "id_rsa",
        "id_ed",
        "id_dsa",
        "id_ecdsa",
        "ghp_",
        "gho_",
        "ghu_",
        "ghs_",
        "ghr_",
        "glpat-",
        "sk-",
        "akia",
        "asia",
        "xox",
        "eyj",
    ];
    let bytes = word.as_bytes();
    matches!(bytes, [b'-', b'p' | b'P', ..] | [b'-', b'u' | b'U', _, ..])
        || word
            .split('/')
            .any(|part| part.matches('.').count() >= 2 && part != "..")
        || word.split(['/', '.']).any(|s| s.len() >= 16)
        || bytes
            .windows(12)
            .any(|s| s.iter().all(u8::is_ascii_hexdigit))
        || MARKERS.iter().any(|m| {
            bytes
                .windows(m.len())
                .any(|s| s.eq_ignore_ascii_case(m.as_bytes()))
        })
}

// A Bash history entry can contain literal newlines. Once in doubt, discard
// the entire suffix, even if a payload contains a plausible timestamp. Scan
// bytes *before* validating UTF-8/length, so a bad opener cannot be skipped.
fn ambiguous(line: &[u8]) -> bool {
    let line = line.trim_ascii_end();
    if line
        .windows(10)
        .any(|s| s.eq_ignore_ascii_case(b"-----BEGIN"))
    {
        return true;
    }
    if line.iter().find(|&&b| !matches!(b, b' ' | b'\t')) == Some(&b'#') {
        return false;
    }
    if line.windows(2).any(|s| matches!(s, b"<<" | b"[["))
        || line.iter().any(|b| b"\\`{}()".contains(b))
        || line
            .split(|b| !b.is_ascii_alphanumeric() && *b != b'_')
            .any(|w| {
                matches!(
                    w,
                    b"if"
                        | b"for"
                        | b"select"
                        | b"case"
                        | b"while"
                        | b"until"
                        | b"function"
                        | b"coproc"
                        | b"do"
                        | b"then"
                        | b"else"
                        | b"elif"
                )
            })
    {
        return true;
    }
    let mut quote = None;
    for (i, &b) in line.iter().enumerate() {
        match quote {
            Some(q) if b == q => quote = None,
            None if matches!(b, b'\'' | b'"') => quote = Some(b),
            None if b == b'#' && i > 0 && b" \t|&;".contains(&line[i - 1]) => {
                return continued(line[..i].trim_ascii_end());
            }
            _ => {}
        }
    }
    quote.is_some() || continued(line)
}

fn continued(line: &[u8]) -> bool {
    line.ends_with(b"|") || line.ends_with(b"&&") || line.ends_with(b"|&")
}

pub(super) fn ranked(stdout: &[u8]) -> Option<Vec<(&str, usize)>> {
    if stdout.len() > MAX_STDOUT {
        return None;
    }
    let body = stdout.strip_prefix(b"VPH1\n")?;
    let mut end = 0;
    for record in body.split_inclusive(|&b| b == b'\n') {
        if !record.ends_with(b"\n") || ambiguous(record) {
            break;
        }
        end += record.len();
    }
    let mut seen = HashMap::<&str, usize>::new();
    let mut rows: Vec<(&str, usize)> = Vec::new();
    for raw in body[..end].rsplit(|&b| b == b'\n').skip(1) {
        let Ok(line) = std::str::from_utf8(raw) else {
            continue;
        };
        // Only count exact repeats of already vetted rows. Keep counting
        // after the 256-row cutoff without retaining any older candidates.
        if let Some(&index) = seen.get(line) {
            rows[index].1 += 1;
        } else if rows.len() < 256 && simple(line) {
            seen.insert(line, rows.len());
            rows.push((line, 1));
        }
    }
    Some(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn commands(frame: &[u8]) -> Option<Vec<&str>> {
        Some(ranked(frame)?.into_iter().map(|(line, _)| line).collect())
    }

    #[test]
    fn hints_frequency_and_recency_stay_separate() {
        let frame = b"VPH1\ngit status\ngit status\ngit show\npwd\ngit show\nls -l\ncat <<EOF\nls -l\nls -l\n";
        let result = commands(frame).unwrap();
        assert_eq!(result, ["ls -l", "git show", "pwd", "git status"]);
        assert_eq!(
            ranked(frame).unwrap(),
            [("ls -l", 1), ("git show", 2), ("pwd", 1), ("git status", 2)]
        );
    }

    #[test]
    fn only_simple_commands_with_plain_arguments() {
        let bytes = b"VPH1\n\n#1712345678\n# comment\n pwd\nls -l\t/srv\nls /\r\nls \xff\nls \x1b[31m\nls \0bad\nls \xe2\x80\xae\nls \xe2\x80\x8b\nls /srv; id\nls *\nls $HOME\nls -la /srv\nsystemctl status nginx\njournalctl -u nginx\nnginx -t\ndu -sh /srv/backup\n";
        assert_eq!(
            commands(bytes).unwrap(),
            [
                "du -sh /srv/backup",
                "nginx -t",
                "journalctl -u nginx",
                "systemctl status nginx",
                "ls -la /srv"
            ]
        );
        let mut frame = String::from("VPH1\n");
        for i in 0..300 {
            frame.push_str(&format!("ls /srv/{i}\n"));
        }
        let accepted = format!("ls /{}", "a/".repeat(254));
        assert_eq!(accepted.len(), 512);
        frame.push_str(&format!("{accepted}\n{accepted}x\n"));
        let rows = commands(frame.as_bytes()).unwrap();
        assert_eq!(rows.len(), 256);
        assert_eq!(rows[0], accepted);
        assert_eq!(rows[1], "ls /srv/299");
        assert_eq!(rows.last(), Some(&"ls /srv/45"));
    }

    #[test]
    fn skips_sensitive_or_opaque_words_without_modifying_other_entries() {
        for private in [
            "pwd ",
            "ls -pfoo",
            "ls -Udemo",
            "docker login",
            "ls --Password dummy",
            "ls -a /etc/shadow",
            "ls .env",
            "cat .netrc",
            "cat .ssh/id_rsa",
            "ls /demo.pem",
            "git -c http.extraHeader=Authorization",
            "git https://a:b@example.test",
            "env A=b",
            "git credential",
            "cat /tokens",
            "ls --api-key",
            "ls Bearer demo",
            "ls COOKIE",
            "ls session",
            "ls ghp_mock",
            "ls sk-test",
            "ls ABCdef123qwertyUi",
            "ls 012345abcdef",
            "ls aaaaa.bbbbb.ccccc",
            "ls /private/path",
            "ls /srv/secrets",
            "ls -a /auth",
            "rm -rf /",
            "env password",
            "pwd # comment",
            "env",
            "history",
            "ls -uX",
        ] {
            let frame = format!("VPH1\npwd\n{private}\nls -l\n");
            assert_eq!(commands(frame.as_bytes()).unwrap(), ["ls -l", "pwd"]);
        }
    }

    #[test]
    fn no_resync_inside_possible_multiline_payloads() {
        let long = format!("echo {}'", "x".repeat(513));
        for opener in [
            b"echo 'abc".as_slice(),
            b"echo \"",
            b"cat <<-EOF",
            b"ls \\",
            b"ls |",
            b"ls && ",
            b"ls | # comment",
            b"if true; then",
            b"  while :; do",
            b"case abc in",
            b"cmd() {",
            b"[[",
            b"ls; for i in a",
            b"foo=$( ",
            b"cat <<\xff",
            b"cat `",
            b"-----BEGIN PRIVATE KEY-----",
            b"ls |&",
            b"echo x#y \"",
            b"echo \"abc\" | # more",
            b"ls && # comment",
            b"#-----BEGIN PRIVATE KEY-----",
            b"ls |#no-space",
            b"\r#cat <<EOF",
            long.as_bytes(),
        ] {
            let frame = [
                b"VPH1\npwd\n".as_slice(),
                opener,
                b"\n#1712345678\nls /srv\nEOF\n",
            ]
            .concat();
            assert_eq!(commands(&frame).unwrap(), ["pwd"]);
        }
        assert_eq!(commands(b"VPH1\n# don't\necho 'hi'\nls\n").unwrap(), ["ls"]);
    }

    #[test]
    fn complete_frame_only_newest_unique_first() {
        let bytes = b"VPH1\npwd\ngit status --short\ndocker ps\npwd\nls -la /srv";
        assert_eq!(
            commands(bytes).unwrap(),
            ["pwd", "docker ps", "git status --short"]
        );
        assert!(commands(b"VPH1\n").unwrap().is_empty());
        for bad in [
            b"".as_slice(),
            b"VPH1",
            b"VPH1\r\npwd\n",
            b"banner\nVPH1\npwd\n",
        ] {
            assert!(commands(bad).is_none());
        }
        let mut frame = b"VPH1\n".to_vec();
        frame.resize(65541, b'\n');
        assert!(commands(&frame).is_some());
        frame.push(b'\n');
        assert!(commands(&frame).is_none());
    }
}
