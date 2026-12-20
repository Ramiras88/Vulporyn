use std::{
    env,
    net::{Ipv4Addr, Ipv6Addr},
    path::PathBuf,
};
#[path = "monitor.rs"]
mod monitor;
#[path = "mux.rs"]
mod mux;
#[cfg(test)]
#[path = "ssh_tests.rs"]
mod tests;
extern "C" {
    fn ssh_program(force_bundle: bool) -> *const u16;
}
pub fn client() -> &'static std::path::Path {
    use std::{ffi::OsString, os::windows::ffi::OsStringExt, sync::OnceLock};
    static PATH: OnceLock<PathBuf> = OnceLock::new();
    PATH.get_or_init(|| {
        let force = env::args_os().skip(1).any(|s| s == "--bundled-ssh");
        // The C++ singleton owns this zero-terminated string for the process lifetime.
        unsafe {
            let p = ssh_program(force);
            let mut n = 0;
            while n < 32768 && *p.add(n) != 0 {
                n += 1;
            }
            PathBuf::from(OsString::from_wide(std::slice::from_raw_parts(p, n)))
        }
    })
}

// Set only the child's PATH. Never expand environment variables, add the
// working directory or search arbitrary PATH entries for managed SSH.
pub fn shell_path() -> Option<String> {
    let dir = client().parent()?.to_str()?;
    if dir.is_empty() || dir.contains([';', '"', '\n', '\r']) {
        return None;
    }
    let old = env::var_os("PATH").unwrap_or_default().into_string().ok()?;
    if old
        .split(';')
        .next()
        .is_some_and(|p| p.eq_ignore_ascii_case(dir))
    {
        return None;
    }
    Some(if old.is_empty() {
        dir.into()
    } else {
        format!("{dir};{old}")
    })
}
// Some Win32-OpenSSH builds lose non-ASCII characters in SSH_ASKPASS.
// Use Windows' own alternate name for this executable, never a PATH lookup.
fn askpass_path() -> Option<String> {
    extern "system" {
        fn GetShortPathNameW(path: *const u16, short: *mut u16, size: u32) -> u32;
    }
    let exe = env::current_exe().ok()?;
    let name = exe.to_str()?;
    if !name.is_ascii() {
        let wide: Vec<_> = name.encode_utf16().chain([0]).collect();
        let mut buf = vec![0u16; 32768];
        let n = unsafe {
            GetShortPathNameW(wide.as_ptr(), buf.as_mut_ptr(), buf.len() as u32) as usize
        };
        if n > 0 && n < buf.len() {
            let short = String::from_utf16(&buf[..n]).ok()?;
            if short.is_ascii() && std::fs::canonicalize(&short).ok()? == exe.canonicalize().ok()? {
                return Some(short);
            }
        }
    }
    Some(name.to_owned())
}
// Managed portable routes share trust only within this window. Never use
// LOCALAPPDATA, files from the removable volume, or the user's SSH identities.
struct WindowTrust {
    dir: PathBuf,
    _pin: std::fs::File,
}
static TRUST: std::sync::Mutex<Option<WindowTrust>> = std::sync::Mutex::new(None);

fn portable_root() -> Result<PathBuf, String> {
    use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
    #[link(name = "bcrypt")]
    extern "system" {
        fn BCryptGenRandom(alg: *mut std::ffi::c_void, buf: *mut u8, len: u32, flags: u32) -> i32;
    }
    let mut slot = TRUST.lock().map_err(|_| "trust lock")?;
    if let Some(active) = &*slot {
        return Ok(active.dir.clone());
    }
    let mut id = [0u8; 16];
    if unsafe { BCryptGenRandom(std::ptr::null_mut(), id.as_mut_ptr(), 16, 2) } < 0 {
        return Err("trust nonce".into());
    }
    let dir = env::temp_dir().join(format!("vp-{:032x}", u128::from_le_bytes(id)));
    if !matches!(dir.components().next(), Some(std::path::Component::Prefix(p)) if matches!(p.kind(), std::path::Prefix::Disk(_)))
        || !dir.is_absolute()
        || dir
            .to_str()
            .ok_or("trust path")?
            .contains(['%', '$', '\r', '\n', '"'])
    {
        return Err("trust path".into());
    }
    std::fs::create_dir(&dir).map_err(|_| "trust directory")?;
    // FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES, shared read/write but not delete.
    let pin = std::fs::OpenOptions::new()
        .read(true)
        .access_mode(0x81)
        .share_mode(3)
        .custom_flags(0x02200000)
        .open(&dir)
        .map_err(|_| "trust pin")?;
    let info = pin.metadata().map_err(|_| "trust metadata")?;
    if !info.is_dir() || info.file_attributes() & 0x400 != 0 {
        return Err("trust link".into());
    }
    *slot = Some(WindowTrust {
        dir: dir.clone(),
        _pin: pin,
    });
    Ok(dir)
}

pub fn clear_portable_trust() {
    if let Ok(mut slot) = TRUST.lock() {
        if let Some(active) = slot.take() {
            let _ = std::fs::remove_file(active.dir.join("known_hosts"));
            drop(active._pin);
            let _ = std::fs::remove_dir(active.dir);
        }
    }
}

#[derive(Clone)]
pub struct Target {
    user: String,
    host: String,
    port: u16,
    auth: i32,
    key: String,
    // Frozen, validated -i/-o overrides for a manually opened SSH client.
    manual_options: Vec<String>,
    attach_once: Option<String>,
}
impl Target {
    pub fn parse(addr: &str, auth: i32, key: &str) -> Option<Self> {
        let (user, dest) = addr.split_once('@')?;
        if !(0..=3).contains(&auth)
            || user.is_empty()
            || user.len() > 128
            || user.starts_with('-')
            || !user
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
        {
            return None;
        }
        let (host, tail) = if let Some(v) = dest.strip_prefix('[') {
            let (h, t) = v.split_once(']')?;
            h.parse::<Ipv6Addr>().ok()?;
            (h, t)
        } else {
            let (h, t) = dest.split_at(dest.find(':').unwrap_or(dest.len()));
            if h.len() > 253
                || h.split('.').any(|s| {
                    s.is_empty()
                        || s.len() > 63
                        || s.starts_with('-')
                        || s.ends_with('-')
                        || !s
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
                })
            {
                return None;
            }
            if h.bytes().all(|b| b.is_ascii_digit() || b == b'.') {
                h.parse::<Ipv4Addr>().ok()?;
            }
            (h, t)
        };
        let port = if tail.is_empty() {
            22
        } else {
            let v = tail.strip_prefix(':')?;
            if !v.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            v.parse::<u16>().ok()?
        };
        if port == 0 {
            return None;
        }
        if auth == 2 {
            let p = PathBuf::from(key);
            if !matches!(
                key.as_bytes(),
                [b'a'..=b'z' | b'A'..=b'Z', b':', b'\\' | b'/', ..]
            ) || key.contains(['\n', '\r', '"', '%', '$'])
                || !p.is_file()
            {
                return None;
            }
        }
        Some(Self {
            user: user.to_owned(),
            host: host.to_ascii_lowercase(),
            manual_options: Vec::new(),
            attach_once: None,
            port,
            auth,
            key: if auth == 2 {
                key.to_string()
            } else {
                String::new()
            },
        })
    }
    pub fn arguments(&self) -> Vec<String> {
        let mut args = vec!["-F".to_owned(), "none".into(), "-tt".into()];
        let mut opts = vec![
            "StrictHostKeyChecking=ask",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
            "ForwardX11=no",
            "UpdateHostKeys=no",
            "PermitLocalCommand=no",
            "ConnectTimeout=12",
            "ConnectionAttempts=1",
            "ServerAliveInterval=20",
            "ServerAliveCountMax=3",
            "NumberOfPasswordPrompts=2",
        ];
        match self.auth {
            1 => opts.extend([
                "PreferredAuthentications=password",
                "IdentityAgent=none",
                "PubkeyAuthentication=no",
            ]),
            2 => opts.extend([
                "PreferredAuthentications=publickey",
                "IdentityAgent=none",
                "IdentitiesOnly=yes",
            ]),
            3 => opts.extend(["PreferredAuthentications=publickey", "IdentityFile=none"]),
            _ => {}
        }
        for v in opts {
            args.push("-o".into());
            args.push(v.to_string());
        }
        if self.auth == 2 {
            args.extend(["-i".into(), self.key.clone()]);
        }
        args.extend([
            "-p".into(),
            self.port.to_string(),
            "-l".into(),
            self.user.clone(),
            "--".into(),
            self.host.clone(),
        ]);
        args
    }
    pub(crate) fn retry_allowed(&self) -> bool {
        self.auth == 2
            && self.manual_options.is_empty()
            && self.attach_once.is_none()
            && std::path::Path::new(&self.key).is_file()
    }
    // Only the fresh PTY launch receives these flags. Do not silently change
    // the profile, an explicit subsequent login, or an SFTP subprocess.
    pub(crate) fn restrict_retry(&self, args: &mut Vec<String>) -> Result<(), String> {
        if !self.retry_allowed() {
            return Err("Manual login required".into());
        }
        let host_check = args
            .iter_mut()
            .find(|arg| arg.as_str() == "StrictHostKeyChecking=ask")
            .ok_or("Missing host verification policy")?;
        *host_check = "StrictHostKeyChecking=yes".into();
        args.splice(
            0..0,
            [
                "BatchMode=yes",
                "PasswordAuthentication=no",
                "KbdInteractiveAuthentication=no",
                "GlobalKnownHostsFile=none",
                "NumberOfPasswordPrompts=0",
            ]
            .into_iter()
            .flat_map(|opt| ["-o".to_owned(), opt.to_owned()]),
        );
        Ok(())
    }
    pub fn endpoint(&self) -> String {
        let h = if self.host.contains(':') {
            format!("[{}]", self.host)
        } else {
            self.host.clone()
        };
        format!("{}@{}:{}", self.user, h, self.port)
    }
    pub fn program() -> PathBuf {
        client().to_path_buf()
    }
    pub fn take_attach(&mut self) -> Option<String> {
        self.attach_once.take()
    }
    pub fn config(
        &self,
    ) -> Result<(Vec<String>, std::collections::HashMap<String, String>), String> {
        self.config_mode(env::args_os().skip(1).any(|s| s == "--portable-open"))
    }
    fn config_mode(
        &self,
        portable: bool,
    ) -> Result<(Vec<String>, std::collections::HashMap<String, String>), String> {
        let mut args = self.arguments();
        let mut vars = std::collections::HashMap::new();
        if !self.manual_options.is_empty() {
            args.splice(0..0, self.manual_options.iter().cloned());
            vars.insert("SSH_ASKPASS_REQUIRE".into(), "never".into());
            return Ok((args, vars));
        }
        let root = if portable {
            if self.auth != 0
                || (env::var_os("VULPORYN_TEST_DIR").is_some() && self.host != "127.0.0.1")
            {
                return Err("portable interactive login only".into());
            }
            let options = [
                "IdentityAgent=none",
                "IdentityFile=none",
                "PubkeyAuthentication=no",
                "GSSAPIAuthentication=no",
                "HostbasedAuthentication=no",
                "GlobalKnownHostsFile=none",
                "HashKnownHosts=yes",
                "VerifyHostKeyDNS=no",
            ];
            args.splice(
                0..0,
                options
                    .into_iter()
                    .flat_map(|o| ["-o".into(), o.to_owned()]),
            );
            portable_root()?
        } else if let Some(tmp) = env::var_os("VULPORYN_TEST_DIR") {
            if self.host != "127.0.0.1" || self.auth == 0 || self.auth == 3 {
                return Err("loopback fixture only".into());
            }
            PathBuf::from(tmp)
        } else {
            PathBuf::from(env::var_os("LOCALAPPDATA").ok_or("LOCALAPPDATA")?).join("Vulporyn")
        };
        if !root.is_absolute() || root.to_string_lossy().contains(['%', '$', '\r', '\n', '"']) {
            return Err("Invalid storage path".into());
        }
        if !portable {
            std::fs::create_dir_all(&root).map_err(|_| "storage")?;
        }

        let path = root
            .join("known_hosts")
            .to_string_lossy()
            .replace('\\', "/");
        args.splice(
            0..0,
            ["-o".into(), format!("UserKnownHostsFile=\"{path}\"")],
        );
        if self.auth == 1 {
            vars.insert("SSH_ASKPASS_REQUIRE".into(), "force".into());
            vars.insert(
                "SSH_ASKPASS".into(),
                askpass_path().ok_or("executable path")?,
            );
            vars.insert("VULPORYN_ASK".into(), self.endpoint());
        } else {
            vars.insert("SSH_ASKPASS_REQUIRE".into(), "never".into());
        }
        Ok((args, vars))
    }
}
#[path = "manual.rs"]
mod manual;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};
extern "system" {
    fn CommandLineToArgvW(line: *const u16, n: *mut i32) -> *mut *mut u16;
    fn LocalFree(p: RawHandle) -> RawHandle;
}
extern "C" {
    fn find_interactive_ssh(pid: u32, out: *mut u16, capacity: i32) -> RawHandle;
}
unsafe fn ssh_child(tab: *const super::Tab, line: &mut [u16]) -> Option<OwnedHandle> {
    let pid = tab.as_ref()?.pty.local_pid()?;
    let h = find_interactive_ssh(
        pid,
        if line.is_empty() {
            std::ptr::null_mut()
        } else {
            line.as_mut_ptr()
        },
        line.len() as i32,
    );
    if h.is_null() {
        None
    } else {
        Some(OwnedHandle::from_raw_handle(h))
    }
}
#[no_mangle]
unsafe extern "C" fn manual_available(tab: *const super::Tab) -> bool {
    ssh_child(tab, &mut []).is_some()
}
unsafe fn interactive(
    tab: *const super::Tab,
) -> Option<(Target, Vec<String>, String, OwnedHandle)> {
    let mut line = vec![0u16; 32768];
    let guard = ssh_child(tab, &mut line)?;
    let mut n = 0;
    let a = CommandLineToArgvW(line.as_ptr(), &mut n);
    if a.is_null() {
        return None;
    }
    let args = if (2..=128).contains(&n) {
        (1..n)
            .map(|i| wide(*a.add(i as usize)))
            .collect::<Option<Vec<_>>>()
    } else {
        None
    };
    LocalFree(a.cast());
    let (t, extra, alias) = manual::resolve(&args?)?;
    Some((t, extra, alias, guard))
}
// Freeze the connection identity, never terminal text. upload_show copies all
// data synchronously. Do not retain references into a tab across the UI call.
extern "C" {
    fn files_collect(
        out: *mut std::ffi::c_void,
        endpoint: *const u16,
        argv: *const *const u16,
        argc: i32,
        vars: *const *const u16,
        envc: i32,
        guard: RawHandle,
    ) -> bool;
    fn upload_show(
        tab: *const std::ffi::c_void, // opaque UI identity, never dereferenced by the dialog
        owner: isize,
        endpoint: *const u16,
        argv: *const *const u16,
        argc: i32,
        vars: *const *const u16,
        envc: i32,
        paths: *const *const u16,
        count: i32,
        guard: RawHandle,
        hint: *const u16,
    );
}
#[no_mangle]
unsafe extern "C" fn prepare_upload(
    tab: *const super::Tab,
    owner: isize,
    paths: *const *const u16,
    count: i32,
) -> bool {
    if paths.is_null() || !(1..=65536).contains(&count) {
        return false;
    }
    prepare_transfer(tab, owner, paths, count, std::ptr::null_mut())
}
#[no_mangle]
unsafe extern "C" fn files_target(tab: *const super::Tab, out: *mut std::ffi::c_void) -> bool {
    if out.is_null() {
        return false;
    }
    prepare_transfer(tab, 0, std::ptr::null(), 0, out)
}
unsafe fn prepare_transfer(
    tab: *const super::Tab,
    owner: isize,
    paths: *const *const u16,
    count: i32,
    out: *mut std::ffi::c_void,
) -> bool {
    if tab.is_null() {
        return false;
    }
    let (t, mut args, mut vars, label, guard) = if let Some(t) = (*tab).pty.transfer_target() {
        let Ok((args, vars)) = t.config() else {
            return false;
        };
        let label = t.endpoint();
        let guard = {
            extern "system" {
                fn OpenProcess(access: u32, inherit: i32, pid: u32) -> RawHandle;
            }
            let Some(pid) = (*tab).pty.live_pid() else {
                return false;
            };
            let h = OpenProcess(0x00101000, 0, pid);
            if h.is_null() {
                return false;
            }
            Some(OwnedHandle::from_raw_handle(h))
        };
        (t, args, vars, label, guard)
    } else if let Some((t, extra, alias, handle)) = interactive(tab) {
        let mut args = t.arguments();
        args.splice(0..0, extra);
        let label = format!("{}  ·  ssh {}", t.endpoint(), alias);
        (
            t,
            args,
            std::collections::HashMap::new(),
            label,
            Some(handle),
        )
    } else {
        return false;
    };
    // The binary SFTP stream cannot be used for interactive prompts. For
    // automatic login and encrypted keys request a separate Windows dialog.
    if matches!(t.auth, 0 | 2) {
        let Some(helper) = askpass_path() else {
            return false;
        };
        vars.insert("SSH_ASKPASS_REQUIRE".into(), "force".into());
        vars.insert("SSH_ASKPASS".into(), helper);
        vars.insert("VULPORYN_ASK".into(), t.endpoint());
        if t.auth == 0 {
            args.splice(
                0..0,
                [
                    "-o".into(),
                    "PreferredAuthentications=publickey,password".into(),
                ],
            );
        }
    }
    let program = Target::program();
    if !program.is_absolute() || !program.is_file() {
        return false;
    }
    args.insert(0, program.to_string_lossy().into_owned());
    let wide = |s: String| s.encode_utf16().chain([0]).collect::<Vec<_>>();
    let endpoint = wide(label);
    let args: Vec<_> = args.into_iter().map(wide).collect();
    let vars: Vec<_> = vars
        .into_iter()
        .map(|(k, v)| wide(format!("{k}={v}")))
        .collect();
    let av: Vec<_> = args.iter().map(|s| s.as_ptr()).collect();
    let ev: Vec<_> = vars.iter().map(|s| s.as_ptr()).collect();
    if !out.is_null() {
        let Some(g) = guard.as_ref() else {
            return false;
        };
        return files_collect(
            out,
            endpoint.as_ptr(),
            av.as_ptr(),
            av.len() as i32,
            ev.as_ptr(),
            ev.len() as i32,
            g.as_raw_handle(),
        );
    }
    let hint = wide((*tab).pty.directory_hint(true).unwrap_or_default());
    upload_show(
        tab.cast(),
        owner,
        endpoint.as_ptr(),
        av.as_ptr(),
        av.len() as i32,
        ev.as_ptr(),
        ev.len() as i32,
        paths,
        count,
        guard
            .as_ref()
            .map_or(std::ptr::null_mut(), |g| g.as_raw_handle()),
        hint.as_ptr(),
    );
    true
}
unsafe fn wide(p: *const u16) -> Option<String> {
    if p.is_null() {
        return None;
    }
    for n in 0..=4096 {
        if *p.add(n) == 0 {
            return String::from_utf16(std::slice::from_raw_parts(p, n)).ok();
        }
    }
    None
}
unsafe fn parse(addr: *const u16, auth: i32, key: *const u16) -> Option<Target> {
    Target::parse(&wide(addr)?, auth, &wide(key).unwrap_or_default())
}
#[no_mangle]
unsafe extern "C" fn ssh_valid(addr: *const u16, auth: i32, key: *const u16) -> bool {
    parse(addr, auth, key).is_some()
}
#[no_mangle]
unsafe extern "C" fn ssh_new(
    addr: *const u16,
    auth: i32,
    key: *const u16,
    x: i32,
    y: i32,
) -> *mut super::Tab {
    let Some(t) = parse(addr, auth, key) else {
        return std::ptr::null_mut();
    };
    super::make_tab(super::Session::remote(
        t,
        x as usize,
        y as usize,
        super::notify,
    ))
}
extern "C" {
    fn credential_dialog(endpoint: *const u16, prompt: *const u16) -> i32;
}
pub fn askpass() {
    if let Ok(endpoint) = env::var("VULPORYN_ASK") {
        let Some(t) = Target::parse(&endpoint, 1, "") else {
            std::process::exit(1)
        };
        let prompt = env::args_os()
            .skip(1)
            .map(|p| p.to_string_lossy().to_string())
            .collect::<Vec<_>>()
            .join(" ");
        if prompt.is_empty() || prompt.len() > 4096 {
            std::process::exit(1)
        }
        let w = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<_>>();
        let name = w(&t.endpoint());
        let message = w(&prompt);
        std::process::exit(unsafe { credential_dialog(name.as_ptr(), message.as_ptr()) })
    }
}
