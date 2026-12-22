#![windows_subsystem = "windows"]
#[path = "../../shared/palette.rs"]
mod palette;
mod session;
mod ssh;
mod ssh_import;
mod updates;
use session::{Cell, Session};
use std::{path::PathBuf, ptr, slice};
struct Tab {
    pty: Session,
    view: Vec<Cell>,
    copy: Vec<u16>,
}
extern "C" {
    fn window_main(cmd: bool, portable: bool) -> i32;
    fn notify_window();
}
#[cfg(test)]
#[test]
fn real_cmd_selection_and_paste() {
    let cmd = PathBuf::from(std::env::var_os("SystemRoot").unwrap())
        .join("System32")
        .join("cmd.exe");
    let mut tab = Session::new(&cmd.to_string_lossy(), 120, 25, || {}).unwrap();
    for _ in 0..100 {
        if tab.snapshot().iter().any(|c| c.ch == b'>' as u32) {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
    tab.input(b"cls\r");
    tab.paste("echo Тест-Vulporyn");
    tab.input(b"\r");
    for _ in 0..100 {
        std::thread::sleep(std::time::Duration::from_millis(50));
        let cells = tab.snapshot();
        for (i, row) in cells.chunks(120).enumerate() {
            let line: String = row.iter().filter_map(|c| char::from_u32(c.ch)).collect();
            if line.starts_with("Тест-Vulporyn") {
                tab.select(0, i, false);
                tab.select(12, i, true);
                assert_eq!(tab.selected().as_deref(), Some("Тест-Vulporyn"));
                tab.clear_selection();
                assert!(tab.selected().is_none());
                return;
            }
        }
    }

    panic!("No matching CMD output, exited={}", tab.exited());
}
fn notify() {
    unsafe { notify_window() }
}
#[no_mangle]
extern "C" fn create_tab(cmd: bool, x: i32, y: i32) -> *mut Tab {
    local_tab(cmd, x, y, None)
}
// Only a validated local working directory crosses this boundary. Never
// interpret a stored value as a program name, command or shell argument.
#[no_mangle]
unsafe extern "C" fn workspace_local(
    cmd: bool,
    x: i32,
    y: i32,
    path: *const u16,
    length: usize,
) -> *mut Tab {
    if path.is_null() || !(3..260).contains(&length) {
        return ptr::null_mut();
    }
    let Ok(value) = String::from_utf16(slice::from_raw_parts(path, length)) else {
        return ptr::null_mut();
    };
    match session::local_dir(&value) {
        Some(dir) => local_tab(cmd, x, y, Some(dir)),
        None => ptr::null_mut(),
    }
}
fn powershell7() -> Option<PathBuf> {
    let base = PathBuf::from(std::env::var_os("ProgramFiles")?);
    if !base.is_absolute() {
        return None;
    }
    let exe = base.join(r"PowerShell\7\pwsh.exe");
    exe.is_file().then_some(exe)
}
fn local_shell(cmd: bool) -> Option<PathBuf> {
    if !cmd && !std::env::args_os().any(|a| a == "--windows-powershell") {
        if let Some(exe) = powershell7() {
            return Some(exe);
        }
    }
    let sys = PathBuf::from(std::env::var_os("SystemRoot")?).join("System32");
    Some(sys.join(if cmd {
        "cmd.exe"
    } else {
        r"WindowsPowerShell\v1.0\powershell.exe"
    }))
}
fn local_tab(cmd: bool, x: i32, y: i32, cwd: Option<PathBuf>) -> *mut Tab {
    let Some(path) = local_shell(cmd) else {
        return ptr::null_mut();
    };
    make_tab(Session::start(
        &path.to_string_lossy(),
        x as usize,
        y as usize,
        notify,
        cwd,
        None,
    ))
}
#[no_mangle]
extern "C" fn duplicate_tab(source: &Tab, x: i32, y: i32) -> *mut Tab {
    make_tab(source.pty.duplicate(x as usize, y as usize, notify))
}
#[no_mangle]
extern "C" fn vp_take_clean_login(source: &Tab) -> bool {
    source.pty.take_clean_login()
}
#[no_mangle]
extern "C" fn vp_ssh_loss(source: &Tab) -> bool {
    source.pty.retry_candidate()
}
#[no_mangle]
extern "C" fn vp_ssh_retry(source: &Tab, x: i32, y: i32) -> *mut Tab {
    make_tab(source.pty.retry(x as usize, y as usize, notify))
}
#[no_mangle]
extern "C" fn tab_busy(source: &Tab) -> bool {
    source.pty.busy()
}
#[no_mangle]
extern "C" fn take_completion(p: &Tab) -> i32 {
    p.pty.take_completion()
}
fn make_tab(result: Result<Session, String>) -> *mut Tab {
    match result {
        Ok(pty) => Box::into_raw(Box::new(Tab {
            pty,
            view: vec![],
            copy: vec![],
        })),
        Err(_) => ptr::null_mut(),
    }
}
#[no_mangle]
unsafe extern "C" fn close_tab(p: *mut Tab) {
    drop(Box::from_raw(p))
}
#[no_mangle]
extern "C" fn vp_fix_layout(p: &Tab) -> bool {
    p.pty.fix_layout()
}
#[no_mangle]
extern "C" fn vp_command_pid(p: &Tab) -> u32 {
    p.pty.live_pid().unwrap_or_default()
}
#[no_mangle]
extern "C" fn stopped(p: &Tab) -> bool {
    p.pty.exited()
}
#[no_mangle]
extern "C" fn cells(p: &mut Tab, len: &mut usize) -> *const Cell {
    p.view = p.pty.snapshot();
    *len = p.view.len();
    p.view.as_ptr()
}
#[no_mangle]
extern "C" fn resized(p: &mut Tab, x: i32, y: i32) {
    p.pty.resize(x as usize, y as usize)
}
#[no_mangle]
extern "C" fn wheel(p: &mut Tab, n: i32) {
    p.pty.scroll(n)
}
#[no_mangle]
extern "C" fn mark(p: &mut Tab, x: i32, y: i32, extend: bool) {
    if x < 0 {
        p.pty.clear_selection()
    } else {
        p.pty.select(x as usize, y as usize, extend)
    }
}
// Borrowed until the next selection/directory_hint on this tab or tab close.
#[no_mangle]
extern "C" fn directory_hint(p: &mut Tab, remote: bool) -> *const u16 {
    p.copy = p
        .pty
        .directory_hint(remote)
        .unwrap_or_default()
        .encode_utf16()
        .chain([0])
        .collect();
    p.copy.as_ptr()
}
#[no_mangle]
extern "C" fn selection(p: &mut Tab) -> *const u16 {
    p.copy = p
        .pty
        .selected()
        .unwrap_or_default()
        .replace("\r\n", "\n")
        .replace('\n', "\r\n")
        .encode_utf16()
        .chain([0])
        .collect();
    p.copy.as_ptr()
}
#[no_mangle]
unsafe extern "C" fn app_cursor(p: &Tab) -> bool {
    p.pty.app_cursor()
}
#[no_mangle]
unsafe extern "C" fn vp_write_input(p: &mut Tab, s: *const u16, n: usize, paste: bool) {
    let text = String::from_utf16_lossy(slice::from_raw_parts(s, n));
    p.pty.clear_selection();
    if paste {
        p.pty.paste(&text)
    } else {
        p.pty.input(text.as_bytes())
    }
}
fn main() {
    ssh::askpass();
    let _ = ssh::client();
    let cmd = std::env::args_os().any(|a| a == "--cmd");
    if let Some(home) = std::env::var_os("USERPROFILE") {
        let _ = std::env::set_current_dir(home);
    }
    let portable = std::env::args_os().skip(1).any(|a| a == "--portable-open");
    if !portable {
        updates::initialize();
    }
    let result = unsafe { window_main(cmd, portable) };
    if portable {
        ssh::clear_portable_trust();
    }
    if !updates::finish(result == 0) && result == 0 {
        std::process::exit(6);
    }
    std::process::exit(result)
}
