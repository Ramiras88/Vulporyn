//! Local PowerShell only. Neither PTY output (including titles) nor input
//! participates in completion detection. Separate private events gate the
//! editor action. Only PSReadLine needs the actual editing buffer.
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};
use std::sync::{mpsc, Arc};
use std::thread::{self, JoinHandle};

// A fixed -Command startup script, not a command wrapper. Keep the existing
// prompt script block and call it in the same shell. History stays in the
// runspace; retain just its monotonically increasing ID across prompt redraws.
const HOOK: &str = r#"
try {
    $global:__vpCompletion = @{
        Prompt = $function:prompt
        Last = 0L
        Editing = [Threading.EventWaitHandle]::OpenExisting($env:VP_COMPLETION + '3')
        Fix = [Threading.EventWaitHandle]::OpenExisting($env:VP_COMPLETION + '4')
        Suggest = [Threading.EventWaitHandle]::OpenExisting($env:VP_COMPLETION + '5')
        Choice = $env:VP_COMPLETION + '6'
        Fresh = [Threading.EventWaitHandle]::OpenExisting($env:VP_COMPLETION + '7')
        Reader = $function:PSConsoleHostReadLine
        Success = [Threading.EventWaitHandle]::OpenExisting($env:VP_COMPLETION + '1')
        Failure = [Threading.EventWaitHandle]::OpenExisting($env:VP_COMPLETION + '2')
    }
    function global:prompt {
        $ok = $?
        try {
            $state = $global:__vpCompletion
            $entry = Microsoft.PowerShell.Core\Get-History -Count 1 -ErrorAction Stop
            if ($null -ne $entry -and $entry.Id -gt $state.Last) {
                $state.Last = $entry.Id
                if (($entry.EndExecutionTime - $entry.StartExecutionTime).TotalSeconds -ge 10) {
                    # A successful cmdlet leaves the previous native exit code intact.
                    # A native 255 makes $? false: keep ambiguous failures silent.
                    if ($entry.ExecutionStatus -eq 'Completed' -and $ok) {
                        [void]$state.Success.Set()
                    } elseif ($entry.ExecutionStatus -in 'Completed','Failed' -and
                              $ExecutionContext.SessionState.PSVariable.GetValue('global:LASTEXITCODE') -ne 255) {
                        [void]$state.Failure.Set()
                    }
                }
            }
        } catch {}
        & $global:__vpCompletion.Prompt
    }
} catch {} finally { $env:VP_COMPLETION = $null }
try {
    if ($global:__vpCompletion.Reader -and (Get-Module PSReadLine) -and
        !((PSReadLine\Get-PSReadLineKeyHandler -Bound).Key -match '^(Shift\+Ctrl|Ctrl\+Shift)\+F12$')) {
        Set-PSReadLineKeyHandler -Chord 'Ctrl+Shift+F12' -BriefDescription VulporynFixLayout -ErrorAction Stop -ScriptBlock {
            $choice = $global:__vpCompletion.Suggest.WaitOne(0)
            if (!$choice -and !$global:__vpCompletion.Fix.WaitOne(0)) { return }
            $line = $null; $pos = $start = $count = 0
            [Microsoft.PowerShell.PSConsoleReadLine]::GetBufferState([ref]$line, [ref]$pos)
            if (!$line -or $line.Length -gt 2048 -or $line -match '[\p{Cc}\p{Zl}\p{Zp}]') { return }
            [Microsoft.PowerShell.PSConsoleReadLine]::GetSelectionState([ref]$start, [ref]$count)
            if ($count -gt 0) { return }
            if ($choice) {
                if ($pos -ne $line.Length -or $pos -lt 2 -or $pos -ge 64) { return }
                try {
                    $ticket = [Threading.Semaphore]::OpenExisting($global:__vpCompletion.Choice)
                    try { $id = $ticket.Release() } finally { $ticket.Dispose() }
                    if (($id -band 63) -ne $pos) { return }
                    $target = '@COMMANDS@'.Split('|')[$id -shr 6]
                    if ($target.Length -gt $pos -and $target.StartsWith($line, [StringComparison]::Ordinal)) {
                        [Microsoft.PowerShell.PSConsoleReadLine]::Insert($target.Substring($pos))
                    }
                } catch {}
                return
            }
            $ru = 'йцукенгшщзхъфывапролджэячсмитьбюёЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮЁ'
            $en = 'qwertyuiop[]asdfghjkl;''zxcvbnm,.`QWERTYUIOP{}ASDFGHJKL:' + [char]34 + 'ZXCVBNM<>~'
            $chars = $line.ToCharArray()
            for ($n = 0; $n -lt $chars.Length; ++$n) {
                $i = $ru.IndexOf($chars[$n])
                if ($i -ge 0) { $chars[$n] = $en[$i] }
            }
            $fixed = [string]::new($chars)
            if (!$line.Equals($fixed)) {
                [Microsoft.PowerShell.PSConsoleReadLine]::Replace(0, $line.Length, $fixed)
                [Microsoft.PowerShell.PSConsoleReadLine]::SetCursorPosition($pos)
            }
        }
        function global:PSConsoleHostReadLine {
            $vp = $global:__vpCompletion
            try {
                # PSReadLine 2.0 has no -Chord lookup. Never forward a key
                # rebound to another function (especially AcceptLine).
                try {
                    foreach ($binding in (PSReadLine\Get-PSReadLineKeyHandler -Bound -ErrorAction Stop)) {
                        if ($binding.Key -match '^(Shift\+Ctrl|Ctrl\+Shift)\+F12$') {
                            if ($binding.Function -eq 'VulporynFixLayout') {
                                [void]$vp.Fresh.Set()
                                [void]$vp.Editing.Set()
                            }
                            break
                        }
                    }
                } catch {}
                & $vp.Reader
            } finally {
                [void]$vp.Editing.Reset()
                [void]$vp.Fresh.Reset()
                [void]$vp.Fix.Reset()
                [void]$vp.Suggest.Reset()
            }
        }
    }
} catch {}
"#;

#[link(name = "bcrypt")]
extern "system" {
    fn BCryptGenRandom(algorithm: RawHandle, bytes: *mut u8, len: u32, flags: u32) -> i32;
}
#[link(name = "kernel32")]
extern "system" {
    fn CreateEventW(attr: RawHandle, manual: i32, initial: i32, name: *const u16) -> RawHandle;
    fn CreateSemaphoreW(attr: RawHandle, initial: i32, max: i32, name: *const u16) -> RawHandle;
    fn SetEvent(handle: RawHandle) -> i32;
    fn ResetEvent(handle: RawHandle) -> i32;
    fn WaitForSingleObject(handle: RawHandle, timeout: u32) -> u32;
    fn WaitForMultipleObjects(count: u32, handles: *const RawHandle, all: i32, ms: u32) -> u32;
}

fn event(name: Option<&str>) -> Option<OwnedHandle> {
    create_event(name, false)
}

fn create_event(name: Option<&str>, manual: bool) -> Option<OwnedHandle> {
    let wide = name.map(|n| n.encode_utf16().chain([0]).collect::<Vec<_>>());
    let ptr = wide.as_ref().map_or(std::ptr::null(), |n| n.as_ptr());
    unsafe {
        let raw = CreateEventW(std::ptr::null_mut(), manual.into(), 0, ptr);
        if raw.is_null() {
            return None;
        }
        let owned = OwnedHandle::from_raw_handle(raw);
        // Never attach to a named object someone else created.
        if name.is_some() && std::io::Error::last_os_error().raw_os_error() == Some(183) {
            return None;
        }
        Some(owned)
    }
}

pub(super) struct Completion {
    stop: Arc<OwnedHandle>,
    worker: Option<JoinHandle<()>>,
    ready: mpsc::Receiver<i32>,
    editing: OwnedHandle,
    fix: OwnedHandle,
    suggest: OwnedHandle,
    fresh: OwnedHandle,
    ticket_name: Vec<u16>,
    ticket: Option<OwnedHandle>,
}

impl Completion {
    pub(super) fn start(wake: fn()) -> Option<(Self, String)> {
        let mut bytes = [0; 16];
        // BCRYPT_USE_SYSTEM_PREFERRED_RNG. Only the initial child environment
        // gets the name, never the command line or subsequent child processes.
        if unsafe { BCryptGenRandom(std::ptr::null_mut(), bytes.as_mut_ptr(), 16, 2) } != 0 {
            return None;
        }
        let name = format!(r"Local\VP-{:032x}-", u128::from_le_bytes(bytes));
        let success = event(Some(&format!("{name}1")))?;
        let failure = event(Some(&format!("{name}2")))?;
        let editing = create_event(Some(&format!("{name}3")), true)?;
        let fix = event(Some(&format!("{name}4")))?;
        let suggest = event(Some(&format!("{name}5")))?;
        let fresh = event(Some(&format!("{name}7")))?;
        let ticket_name = format!("{name}6").encode_utf16().chain([0]).collect();
        let stop = Arc::new(event(None)?);
        let cancel = stop.clone();
        let (tx, ready) = mpsc::channel();
        let worker = thread::Builder::new()
            .spawn(move || {
                let handles = [
                    cancel.as_raw_handle(),
                    success.as_raw_handle(),
                    failure.as_raw_handle(),
                ];
                loop {
                    // Stop has priority, including during tab teardown. The handles
                    // stay owned by this closure for the entire blocking wait.
                    let code = unsafe {
                        WaitForMultipleObjects(handles.len() as u32, handles.as_ptr(), 0, u32::MAX)
                    };
                    if !matches!(code, 1 | 2) || tx.send(code as i32).is_err() {
                        break;
                    }
                    wake();
                }
            })
            .ok()?;
        Some((
            Self {
                stop,
                worker: Some(worker),
                ready,
                editing,
                fix,
                suggest,
                fresh,
                ticket_name,
                ticket: None,
            },
            name,
        ))
    }

    pub(super) fn args() -> Vec<String> {
        #[cfg(test)]
        let script = format!(
            "{HOOK}\nif (Get-Module PSReadLine) {{ \
             Set-PSReadLineOption -HistorySaveStyle SaveNothing -ErrorAction Stop }}; 'VP_READY'"
        );
        #[cfg(not(test))]
        let script = HOOK.to_owned();
        let script = script.replace("@COMMANDS@", &super::suggest::commands());
        vec!["-NoExit".into(), "-Command".into(), script]
    }

    // Close the edit window before the shell sees a queued Return.
    pub(super) fn submitted(&self) {
        unsafe { ResetEvent(self.editing.as_raw_handle()) };
    }

    pub(super) fn editing(&self) -> bool {
        unsafe { WaitForSingleObject(self.editing.as_raw_handle(), 0) == 0 }
    }

    // Auto-reset: only the first input in a new line editor gets this signal.
    pub(super) fn take_fresh(&self) -> bool {
        unsafe { WaitForSingleObject(self.fresh.as_raw_handle(), 0) == 0 }
    }

    // A one-use, process-local-session ticket. Release returns the original
    // count (dictionary index and length), and a second release fails. No
    // input, command, file or environment update traverses this channel.
    pub(super) fn arm_suggestion(&mut self, row: usize, length: usize) -> bool {
        if !self.editing() || row >= 256 || !(2..64).contains(&length) {
            return false;
        }
        self.ticket = None;
        let code = (row * 64 + length) as i32;
        unsafe {
            let raw = CreateSemaphoreW(
                std::ptr::null_mut(),
                code,
                code + 1,
                self.ticket_name.as_ptr(),
            );
            if raw.is_null() {
                return false;
            }
            let existing = std::io::Error::last_os_error().raw_os_error() == Some(183);
            let ticket = OwnedHandle::from_raw_handle(raw);
            if existing || !self.editing() {
                return false;
            }
            self.ticket = Some(ticket);
            SetEvent(self.suggest.as_raw_handle()) != 0
        }
    }

    pub(super) fn arm_fix(&self) -> bool {
        unsafe {
            WaitForSingleObject(self.editing.as_raw_handle(), 0) == 0
                && SetEvent(self.fix.as_raw_handle()) != 0
        }
    }

    pub(super) fn take(&self) -> i32 {
        self.ready.try_recv().unwrap_or_default()
    }
}

impl Drop for Completion {
    fn drop(&mut self) {
        unsafe { SetEvent(self.stop.as_raw_handle()) };
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

#[test]
fn completion_private_wakeup() {
    use std::sync::atomic::{AtomicUsize, Ordering};
    static WAKES: AtomicUsize = AtomicUsize::new(0);
    let (a, name) = Completion::start(|| {
        WAKES.fetch_add(1, Ordering::Release);
    })
    .unwrap();
    let (b, other) = Completion::start(|| {}).unwrap();
    assert_ne!(name, other);
    assert_eq!(a.take(), 0);
    for (count, status) in [(1, 2), (2, 1)] {
        let key = format!("{name}{status}");
        assert!(event(Some(&key)).is_none());
        let wide: Vec<_> = key.encode_utf16().chain([0]).collect();
        unsafe {
            // Same auto-reset event, opened a second time as PowerShell does.
            let raw = CreateEventW(std::ptr::null_mut(), 0, 0, wide.as_ptr());
            assert!(!raw.is_null());
            let _owned = OwnedHandle::from_raw_handle(raw);
            assert_ne!(SetEvent(raw), 0);
        }
        for _ in 0..200 {
            if WAKES.load(Ordering::Acquire) == count {
                break;
            }
            thread::sleep(std::time::Duration::from_millis(10));
        }
        assert_eq!(WAKES.load(Ordering::Acquire), count);
        assert_eq!(a.take(), status);
        assert_eq!(a.take(), 0);
        assert_eq!(b.take(), 0);
    }
}
