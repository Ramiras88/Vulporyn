"""Prepare a project-local Cargo path override, never edit the shared registry.

Only the locked release archive is accepted. No network, package installation or
runtime Python. Keep this patch small until upstream owns these four handles.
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
        module.write('\n#[cfg(windows)]\npub const VULPORYN_OWNED_HANDLES: () = ();\n')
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


def main():
    cargo = Path(os.environ.get('CARGO_HOME', Path.home() / '.cargo'))
    cache = cargo / 'registry' / 'cache'
    archive = next((data for p in cache.glob(f'*/{CRATE}.crate')
                    if hashlib.sha256(data := p.read_bytes()).hexdigest() == SHA), None)
    if archive is None:
        raise SystemExit('Missing verified terminal crate; run cargo fetch --locked first.')
    out = Path('target') / 'pty'
    out.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
    local = out / key
    with tempfile.TemporaryDirectory(dir=out) as name:
        staging = Path(name)
        with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as package:
            for f in package:
                if not f.isfile() and not f.isdir():
                    raise ValueError('unexpected archive member')
                package.extract(f, staging, filter='data')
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
    config.write_text('paths = [' + json.dumps((local / CRATE).resolve().as_posix()) + ']\n', encoding='utf-8')


if __name__ == '__main__':
    main()
