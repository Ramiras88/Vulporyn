//! tmux protocol. Only validated numeric identities are interpolated into targets.
#[derive(Debug)]
pub(super) struct Row {
    pub name: String,
    pub path: String,
    pub created: u64,
    pub clients: u32,
    pid: u32,
    id: u32,
}
impl Row {
    fn guarded(&self, action: &str) -> String {
        // Evaluate the condition and target the immutable id on the SAME server.
        // The extra backslash is consumed by tmux's second command parser.
        format!(
            r"tmux if-shell -t '${0}:' -F '#{{==:#{{pid}}/#{{session_created}},{1}/{2}}}' '{3} -t \${0}' 'display-message -p STALE43'",
            self.id, self.pid, self.created, action
        )
    }
    pub fn join(&self) -> String {
        self.guarded("attach-session")
    }
}
fn number<T: std::str::FromStr>(s: &str) -> Result<T, i32> {
    if s.is_empty() || (s.len() > 1 && s.starts_with('0')) || !s.bytes().all(|c| c.is_ascii_digit())
    {
        return Err(-2);
    }
    s.parse().map_err(|_| -2)
}
pub(super) fn parse(text: &str) -> Result<Vec<Row>, i32> {
    let body = text
        .strip_prefix("VP43\n")
        .and_then(|s| s.strip_suffix("END43\n"))
        .ok_or(-2)?;
    if !body.is_empty() && !body.ends_with('\n') {
        return Err(-2);
    }
    let mut list = Vec::<Row>::new();
    for line in body.split_terminator('\n') {
        let fields: Vec<_> = line.split('|').collect();
        let [pid, id, created, clients, name, path] = fields.as_slice() else {
            return Err(-2);
        };
        let id = number(id.strip_prefix('$').ok_or(-2)?)?;
        let pid = number(pid)?;
        let created = number(created)?;
        if list.len() >= 256
            || pid == 0
            || created == 0
            || created > 253402300799
            || name.is_empty()
            || name.len() > 256
            || path.len() > 4096
            || name.chars().chain(path.chars()).any(|c| {
                c.is_control() || matches!(c,'\u{2028}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
            })
            || list
                .iter()
                .any(|r| r.pid != pid || r.id == id || r.name == *name)
        {
            return Err(-2);
        }
        list.push(Row {
            pid,
            id,
            created,
            clients: number(clients)?,
            name: name.to_string(),
            path: path.to_string(),
        });
    }
    Ok(list)
}
impl Row {
    pub fn kill(&self) -> String {
        format!(
            "out=$({}) || exit 45\n[ -z \"$out\" ] || exit 45\nprintf 'CHANGED43\\n'\n",
            self.guarded("kill-session")
        )
    }
    pub fn identity(&self) -> String {
        format!("{}:${}:{}", self.pid, self.id, self.created)
    }
}
// Sent only over the separate SSH exec channel's stdin. No profile changes,
// no send-keys and never attach-or-create on a duplicate name.
pub(super) const PREFIX: &str = "command -v tmux >/dev/null 2>&1 || exit 43\n";
// Non-interactive SSH often has a C locale. -u keeps paths and names in
// UTF-8 rather than turning them into underscores. Reject ambiguous rows.
pub(super) const LIST: &str = r#"rows=$(LC_ALL=C tmux -u list-sessions -F '#{pid}|#{session_id}|#{session_created}|#{session_attached}|#{session_name}|#{pane_current_path}' 2>&1) || {
 case "$rows" in 'no server running on '*|'error connecting to '*"(No such file or directory)"|'no sessions') rows=;; *) exit 42;; esac
}
printf 'VP43\n'
if [ -n "$rows" ]; then printf '%s\n' "$rows"; fi
printf 'END43\n'
"#;
fn quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}
pub(super) fn create(name: &str, command: &str) -> Result<String, i32> {
    if name.is_empty()
        || name.len() > 32
        || name.starts_with('-')
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        || command.len() > 4096
        || (!command.is_empty() && command.trim().is_empty())
        || command
            .chars()
            .any(|c| c.is_control() || matches!(c,'\u{2028}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
    {
        return Err(-4);
    }
    // Run the confirmed line in a child shell so even an explicit exit leaves
    // a visible status and an interactive terminal for the returning client.
    let task = if command.is_empty() {
        String::new()
    } else {
        let script = format!(
            r#"sh -c {}; rc=$?; printf '\n[exit %s]\n' "$rc"; exec "${{SHELL:-/bin/sh}}" -i"#,
            quote(command)
        );
        format!(" sh -c {}", quote(&script))
    };
    Ok(format!("cd \"$HOME\" || exit 44\ncreated=$(tmux new-session -d -P -F '#{{pid}}:#{{session_id}}:#{{session_created}}' -s {name}{task}) || exit 44\nprintf 'CHANGED43 %s\\n' \"$created\"\n"))
}
pub(super) type Reply = Result<(Vec<Row>, Option<usize>), i32>;
pub(super) fn decode(action: i32, code: i32, text: &str) -> Reply {
    match (action, code) {
        (_, 43) if text.is_empty() => return Err(-3),
        (1, 44) if text.is_empty() => return Err(-4),
        (2, 45) if text.is_empty() => return Err(-5),
        (0, 0) => return Ok((parse(text)?, None)),
        (1 | 2, _) => (),
        _ => return Err(-2),
    }
    let (receipt, data) = text.split_once('\n').ok_or(-2)?;
    if action == 2 && receipt == "CHANGED43" {
        if code != 0 {
            return Err(-6);
        }
        return Ok((parse(data).map_err(|_| -6)?, None));
    }
    if action != 1 {
        return Err(-2);
    }
    let token = receipt.strip_prefix("CHANGED43 ").ok_or(-2)?;
    let (pid, rest) = token.split_once(":$").ok_or(-2)?;
    let (id, created) = rest.split_once(':').ok_or(-2)?;
    number::<u32>(id)?;
    if number::<u32>(pid)? == 0 || !(1..=253402300799).contains(&number::<u64>(created)?) {
        return Err(-2);
    }
    if code != 0 {
        return Err(-6);
    }
    let list = parse(data).map_err(|_| -6)?;
    let idx = list
        .iter()
        .position(|row| row.identity() == token)
        .ok_or(-6)?;
    Ok((list, Some(idx)))
}
#[cfg(test)]
#[path = "mux_wire_test.rs"]
mod tests;
