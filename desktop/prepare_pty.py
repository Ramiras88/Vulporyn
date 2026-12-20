"""Prepare a project-local Cargo path override, never edit the shared registry.

Only locked release archives are accepted. No network, package installation or
runtime Python. Keep local changes limited to the Win32 terminal hot path.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile

CRATE = 'alacritty_terminal-0.26.0'
SHA = 'bda177466b9524d59f1b12f0dd30b68696788e9992a7e959021c4a0ed96fcf59'
VTE = 'vte-0.15.0'
VTE_SHA = 'a5924018406ce0063cd67f8e008104968b74b563ee1b85dde3ed1f7cb87d3dbd'


def change(path, edits):
    text = path.read_text(encoding='utf-8')
    for old, new in edits:
        if text.count(old) != 1:
            raise ValueError(f'Unexpected upstream code in {path.name}: {old}')
        text = text.replace(old, new)
    path.write_text(text, encoding='utf-8', newline='\n')


def prepare(root):
    # Do not silently ship the original leak if the Cargo override is missing.
    with (root.parent / 'mod.rs').open('a', encoding='utf-8', newline='\n') as module:
        module.write('\n#[cfg(windows)]\npub const VULPORYN_PTY_V2: () = vte::ansi::VULPORYN_LAZY_SYNC;\n')
    # On Windows piper arms the next read wake only when polled empty. If
    # parsing yields at the lock budget, continue on a fresh IOCP turn. This
    # releases the terminal lock and lets queued input/shutdown run first.
    change(root.parents[1] / 'event_loop.rs', [
        # Also sizes both ConPTY staging pipes. This is a per-read chunk,
        # not a limit on the stream, scrollback or synchronized updates.
        ('pub(crate) const READ_BUFFER_SIZE: usize = 0x10_0000;', '''pub(crate) const READ_BUFFER_SIZE: usize = if cfg!(windows) { 256 * 1024 } else { 0x10_0000 };'''),
        ('            if processed >= MAX_LOCKED_READ {\n                break;', '''            if processed >= MAX_LOCKED_READ {
                #[cfg(windows)]
                {
                    use polling::os::iocp::{CompletionPacket, PollerIocpExt};
                    let read = PollingEvent::readable(tty::PTY_READ_WRITE_TOKEN);
                    self.poll.post(CompletionPacket::new(read))?;
                }
                break;'''),
    ])
    # Hold the child-side pipe ends until startup completes, then drop them.
    # The process handle outlives the registered wait, not just CreateProcess.
    change(root / 'conpty.rs', [
        ('io::IntoRawHandle;', 'io::AsRawHandle;'),
        ('conin_pty_handle.into_raw_handle()', 'conin_pty_handle.as_raw_handle()'),
        ('conout_pty_handle.into_raw_handle()', 'conout_pty_handle.as_raw_handle()'),
        ('    let conpty = Conpty { handle: pty_handle as HPCON, api };', ''),
        ('    assert_eq!(result, S_OK);\n\n    let mut success;', '''    if result != S_OK { return Err(Error::from_raw_os_error(result)); }
    let conpty = Conpty { handle: pty_handle, api };
    let mut success;'''),
        ('    // Set thread attribute list\'s Pseudo Console', '''    struct Attributes(windows_sys::Win32::System::Threading::LPPROC_THREAD_ATTRIBUTE_LIST);
    impl Drop for Attributes {
        fn drop(&mut self) {
            unsafe { windows_sys::Win32::System::Threading::DeleteProcThreadAttributeList(self.0) }
        }
    }
    let _attributes = Attributes(startup_info_ex.lpAttributeList);
    // Set thread attribute list's Pseudo Console'''),
        ('    let conin = UnblockedWriter', '''    unsafe { windows_sys::Win32::Foundation::CloseHandle(proc_info.hThread); }
    let conin = UnblockedWriter'''),
    ])
    # The callback borrows a stable allocation. Reclaim it after synchronous
    # unregister even if the child never signalled. Never free a live callback.
    change(root / 'child.rs', [
        ('UnregisterWait,', 'UnregisterWaitEx,'),
        ('let event_tx: Box<_> = unsafe { Box::from_raw(ctx as *mut ChildExitSender) };',
         'let event_tx = unsafe { &*ctx.cast::<ChildExitSender>() };'),
        ('pub struct ChildExitWatcher {', '''pub struct ChildExitWatcher {
    context: AtomicPtr<ChildExitSender>,'''),
        ('        let success = unsafe {', '''        let context = Box::into_raw(sender_ref);
        let success = unsafe {'''),
        ('Box::into_raw(sender_ref).cast(),', 'context.cast(),'),
        ('            Err(Error::last_os_error())', '''            let error = Error::last_os_error();
            unsafe {
                drop(Box::from_raw(context));
                windows_sys::Win32::Foundation::CloseHandle(child_handle);
            }
            Err(error)'''),
        ('            Ok(ChildExitWatcher {', '''            Ok(ChildExitWatcher {
                context: AtomicPtr::from(context),'''),
        ('            UnregisterWait(self.wait_handle.load(Ordering::Relaxed) as HANDLE);', '''            use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
            if UnregisterWaitEx(self.wait_handle.load(Ordering::Relaxed), INVALID_HANDLE_VALUE) != 0 {
                drop(Box::from_raw(self.context.load(Ordering::Relaxed)));
                CloseHandle(self.raw_handle());
            }'''),
    ])


def unpack(cache, staging, crate, digest):
    archive = next((data for p in cache.glob(f'*/{crate}.crate')
                    if hashlib.sha256(data := p.read_bytes()).hexdigest() == digest), None)
    if archive is None:
        raise SystemExit(f'Missing verified {crate}; run cargo fetch --locked first.')
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as package:
        for f in package:
            if not f.isfile() and not f.isdir():
                raise ValueError('unexpected archive member')
            package.extract(f, staging, filter='data')


def main():
    cargo = Path(os.environ.get('CARGO_HOME', Path.home() / '.cargo'))
    cache = cargo / 'registry' / 'cache'
    out = Path('target') / 'pty'
    out.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
    local = out / key
    with tempfile.TemporaryDirectory(dir=out) as name:
        staging = Path(name)
        unpack(cache, staging, CRATE, SHA)
        unpack(cache, staging, VTE, VTE_SHA)
        # Reserve the original 2 MiB only on the first synchronized update.
        # Do not change protocol limits, parser state or timeout handling.
        change(staging / VTE / 'src/ansi.rs', [
            ('buffer: Vec::with_capacity(SYNC_BUFFER_SIZE)', 'buffer: Vec::new()'),
            ('            self.state.sync_state.buffer.extend(bytes);', '''            if self.state.sync_state.buffer.capacity() == 0 {
                self.state.sync_state.buffer.reserve_exact(SYNC_BUFFER_SIZE);
            }
            self.state.sync_state.buffer.extend(bytes);'''),
        ])
        with (staging / VTE / 'src/ansi.rs').open('a', encoding='utf-8', newline='\n') as module:
            module.write('\n#[doc(hidden)]\npub const VULPORYN_LAZY_SYNC: () = ();\n')
        prepare(staging / CRATE / 'src/tty/windows')
        if not local.exists():
            staging.rename(local)
        else:
            def manifest(d):
                return {p.relative_to(d): hashlib.sha256(p.read_bytes()).digest()
                        for p in d.rglob('*') if p.is_file()}
            if manifest(local) != manifest(staging):
                raise ValueError('Modified local override; rebuild in a clean target directory')
    config = out / 'override.toml'
    paths = [(local / crate).resolve().as_posix() for crate in (CRATE, VTE)]
    config.write_text('paths = ' + json.dumps(paths) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
