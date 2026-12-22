#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Error {
    Metadata,
    Digest,
    Signature,
    Network,
    Disk,
    Exists,
    Cancelled,
    Integrity,
    Settings,
    Busy,
    Worker,
}
type Result<T> = std::result::Result<T, Error>;

#[path = "update_install.rs"]
mod install;
#[path = "update_wire.rs"]
mod wire;

use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    os::windows::{
        ffi::OsStrExt,
        fs::{MetadataExt, OpenOptionsExt},
        io::AsRawHandle,
    },
    path::{Path, PathBuf},
    ptr,
    sync::{
        atomic::{AtomicU64, AtomicU8, Ordering::SeqCst},
        mpsc, Arc,
    },
    time::{SystemTime, UNIX_EPOCH},
};
use windows_sys::Win32::{Security::Cryptography::*, Storage::FileSystem::*};
use wire::Offer;
const INSTALLED: &str = env!("CARGO_PKG_VERSION");
type Sink<'a> = dyn FnMut(&[u8]) -> Result<()> + 'a;

// Cancellation and final publication compete for one transition. No lock is held
// across network or file I/O, and the worker never retains a controller pointer.
#[derive(Default)]
struct Progress {
    phase: AtomicU8,
    percent: AtomicU8,
}
impl Progress {
    fn cancel(&self) {
        let _ = self.phase.compare_exchange(0, 1, SeqCst, SeqCst);
    }
    fn check(&self) -> Result<()> {
        if self.phase.load(SeqCst) == 1 {
            Err(Error::Cancelled)
        } else {
            Ok(())
        }
    }
    fn commit(&self) -> Result<()> {
        self.phase
            .compare_exchange(0, 2, SeqCst, SeqCst)
            .map(|_| ())
            .map_err(|_| Error::Cancelled)
    }
}
struct Sha256(BCRYPT_HASH_HANDLE);
impl Sha256 {
    fn new() -> Result<Self> {
        let mut h = ptr::null_mut();
        if unsafe {
            BCryptCreateHash(
                BCRYPT_SHA256_ALG_HANDLE,
                &mut h,
                ptr::null_mut(),
                0,
                ptr::null(),
                0,
                0,
            )
        } < 0
        {
            return Err(Error::Digest);
        }
        Ok(Self(h))
    }
    fn update(&self, b: &[u8]) -> Result<()> {
        if unsafe { BCryptHashData(self.0, b.as_ptr(), b.len() as u32, 0) } < 0 {
            return Err(Error::Digest);
        }
        Ok(())
    }
    fn finish(self) -> Result<[u8; 32]> {
        let mut hash = [0; 32];
        if unsafe { BCryptFinishHash(self.0, hash.as_mut_ptr(), 32, 0) } < 0 {
            return Err(Error::Digest);
        }
        Ok(hash)
    }
}
impl Drop for Sha256 {
    fn drop(&mut self) {
        unsafe {
            BCryptDestroyHash(self.0);
        }
    }
}

// Keep the verified file exclusively open through rename. A delete disposition
// also cleans up if the process exits while a network read is outstanding.
struct Pending(File);
impl Pending {
    fn new(dir: &Path) -> Result<Self> {
        static SERIAL: AtomicU64 = AtomicU64::new(0);
        let tmp = dir.join(format!(
            ".vp-{}-{}.part",
            std::process::id(),
            SERIAL.fetch_add(1, SeqCst)
        ));
        let file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .share_mode(0)
            .access_mode(FILE_GENERIC_READ | FILE_GENERIC_WRITE | DELETE)
            .open(&tmp)
            .map_err(|_| Error::Disk)?;
        let pending = Self(file);
        if !pending.delete(true) {
            // Never reopen an unlocked pathname for cleanup.
            return Err(Error::Disk);
        }
        Ok(pending)
    }
    fn delete(&self, value: bool) -> bool {
        let info = FILE_DISPOSITION_INFO { DeleteFile: value };
        unsafe {
            SetFileInformationByHandle(
                self.0.as_raw_handle(),
                FileDispositionInfo,
                ptr::from_ref(&info).cast(),
                size_of::<FILE_DISPOSITION_INFO>() as u32,
            ) != 0
        }
    }
    fn publish(self, path: &Path, replace: bool) -> Result<()> {
        if !self.delete(false) {
            return Err(Error::Disk);
        }
        let result = rename_handle(&self.0, path, replace);
        if result.is_err() {
            self.delete(true);
        }
        result
    }
}
fn rename_handle(file: &File, path: &Path, replace: bool) -> Result<()> {
    // SetFileInformationByHandle, unlike Rust's OpenOptions, needs the
    // extended DOS path explicitly for destinations longer than MAX_PATH.
    let name: Vec<u16> = r"\\?\"
        .encode_utf16()
        .chain(path.as_os_str().encode_wide())
        .collect();
    if name.len() > 32766 {
        return Err(Error::Disk);
    }
    // FILE_RENAME_INFO has a variable-length trailing UTF-16 array.
    let bytes = size_of::<FILE_RENAME_INFO>() + 2 * name.len();
    let mut storage = vec![0u64; bytes.div_ceil(8)];
    let info = storage.as_mut_ptr().cast::<FILE_RENAME_INFO>();
    unsafe {
        (*info).Anonymous.ReplaceIfExists = replace;
        (*info).FileNameLength = (name.len() * 2) as u32;
        ptr::copy_nonoverlapping(
            name.as_ptr(),
            ptr::addr_of_mut!((*info).FileName).cast(),
            name.len(),
        );
        if SetFileInformationByHandle(
            file.as_raw_handle(),
            FileRenameInfo,
            info.cast(),
            bytes as u32,
        ) == 0
        {
            let error = std::io::Error::last_os_error();
            return Err(if error.kind() == std::io::ErrorKind::AlreadyExists {
                Error::Exists
            } else {
                Error::Disk
            });
        }
    }
    Ok(())
}
fn local(path: &Path) -> Result<PathBuf> {
    path.to_str()
        .and_then(crate::session::local_dir)
        .ok_or(Error::Disk)
}
// The folder picker can return removable drives and long paths, unlike the
// terminal's working-directory validator. Reject UNC, devices and reparse
// points, and keep each directory open without delete sharing until commit.
fn pin_folder(folder: &Path) -> Result<Vec<File>> {
    let s = folder.to_str().ok_or(Error::Disk)?;
    if !s.as_bytes().first().is_some_and(u8::is_ascii_alphabetic)
        || s.as_bytes().get(1..3) != Some(b":\\")
        || s[3..].contains([':', '/', '*', '?', '"', '<', '>', '|'])
        || s.chars().any(char::is_control)
    {
        return Err(Error::Disk);
    }
    let root: Vec<_> = s[..3].encode_utf16().chain([0]).collect();
    // DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_RAMDISK
    if !matches!(unsafe { GetDriveTypeW(root.as_ptr()) }, 2 | 3 | 6) {
        return Err(Error::Disk);
    }
    let mut pins = Vec::new();
    let mut dir = PathBuf::from(&s[..3]);
    for component in s[3..].split('\\').filter(|part| !part.is_empty()) {
        if component.ends_with(['.', ' ']) || pins.len() >= 256 {
            return Err(Error::Disk);
        }
        dir.push(component);
        let pin = OpenOptions::new()
            .access_mode(FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES)
            .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(&dir)
            .map_err(|_| Error::Disk)?;
        let meta = pin.metadata().map_err(|_| Error::Disk)?;
        if !meta.is_dir() || meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return Err(Error::Disk);
        }
        pins.push(pin);
    }
    Ok(pins)
}
fn save(
    folder: &Path,
    offer: &Offer,
    job: &Progress,
    fetch: impl FnOnce(&mut Sink<'_>) -> Result<()>,
) -> Result<PathBuf> {
    job.check()?;
    let _pins = pin_folder(folder)?;
    let path = folder.join(&offer.filename);
    match path.symlink_metadata() {
        Ok(_) => return Err(Error::Exists),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(_) => return Err(Error::Disk),
    }
    let mut pending = Pending::new(folder)?;
    let hash = Sha256::new()?;
    let mut total = 0;
    fetch(&mut |bytes| {
        job.check()?;
        total += bytes.len() as u64;
        if total > offer.size {
            return Err(Error::Integrity);
        }
        hash.update(bytes)?;
        pending.0.write_all(bytes).map_err(|_| Error::Disk)?;
        job.percent
            .store((total * 100 / offer.size).min(99) as u8, SeqCst);
        Ok(())
    })?;
    job.check()?;
    if total != offer.size || hash.finish()? != offer.digest {
        return Err(Error::Integrity);
    }
    pending.0.sync_all().map_err(|_| Error::Disk)?;
    job.commit()?;
    pending.publish(&path, false)?;
    Ok(path)
}

#[derive(Default, serde::Serialize, serde::Deserialize)]
struct Prefs {
    flags: i32,
    last: u64,
    skip: String,
}
const PREFS: &str = "updates.v1";
fn prefs_dir() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os("VULPORYN_TEST_DIR") {
        return local(Path::new(&dir)).ok();
    }
    let base = local(Path::new(&std::env::var_os("LOCALAPPDATA")?)).ok()?;
    Some(base.join("Vulporyn"))
}
fn read_prefs(dir: &Path) -> Result<Prefs> {
    let file = match OpenOptions::new()
        .read(true)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(dir.join(PREFS))
    {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Prefs::default()),
        _ => return Err(Error::Settings),
    };
    let meta = file.metadata().map_err(|_| Error::Settings)?;
    if meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 || meta.len() > 512 {
        return Err(Error::Settings);
    }
    let wire::Object(p): wire::Object<Prefs> =
        serde_json::from_reader(file.take(513)).map_err(|_| Error::Settings)?;
    if !(0..=3).contains(&p.flags) || !p.skip.is_empty() && wire::version(&p.skip).is_none() {
        return Err(Error::Settings);
    }
    Ok(p)
}
// All writers re-read under the same cross-process lock. A busy or corrupt
// record never authorizes a request, and toggling a flag preserves the timestamp.
fn edit(dir: &Path, change: impl FnOnce(&mut Prefs) -> bool) -> Result<(Prefs, bool)> {
    if !dir.exists() {
        fs::create_dir(dir).map_err(|_| Error::Settings)?;
    }
    local(dir)?;
    let _lock = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .share_mode(0)
        .open(dir.join("updates.lock"))
        .map_err(|e| {
            if e.raw_os_error()
                == Some(windows_sys::Win32::Foundation::ERROR_SHARING_VIOLATION as i32)
            {
                Error::Busy
            } else {
                Error::Settings
            }
        })?;
    let mut p = read_prefs(dir)?;
    let changed = change(&mut p);
    if changed {
        let mut pending = Pending::new(dir)?;
        serde_json::to_writer(&mut pending.0, &p).map_err(|_| Error::Settings)?;
        pending.0.sync_all().map_err(|_| Error::Settings)?;
        pending.publish(&dir.join(PREFS), true)?;
    }
    Ok((p, changed))
}
fn reserve(dir: &Path, now: u64) -> Result<(Prefs, bool)> {
    edit(dir, |p| {
        if p.flags & 1 == 0 || now.saturating_sub(p.last) < 86400 {
            return false;
        }
        p.last = now;
        true
    })
}

impl Error {
    fn text(self) -> &'static str {
        match self {
            Self::Network => "Нет ответа от GitHub. Проверьте подключение и повторите попытку.",
            Self::Metadata => "Нет подходящего выпуска или неверные данные GitHub.",
            Self::Digest => "Не удалось проверить SHA-256. Файл не сохранён.",
            Self::Integrity => "Размер или SHA-256 не совпадает. Файл не сохранён.",
            Self::Signature => "Не удалось подтвердить подпись. Файл не сохранён.",
            Self::Exists => "Файл уже существует. Выберите другую папку.",
            Self::Disk => "Не удалось сохранить файл. Выберите доступную локальную папку.",
            Self::Settings | Self::Busy => "Не удалось сохранить настройки обновлений.",
            Self::Worker => "Не удалось выполнить операцию. Повторите попытку.",
            Self::Cancelled => "Операция отменена.",
        }
    }
}
const IDLE: i32 = 0;
const CHECKING: i32 = 1;
const LATEST: i32 = 2;
const AVAILABLE: i32 = 3;
const DOWNLOADING: i32 = 4;
const DOWNLOADED: i32 = 5;
const FAILED: i32 = 6;

struct Download {
    path: PathBuf,
    signed: bool,
    plan: Option<install::Plan>,
}
// Only the explicit download worker comes here. Authorize the pinned digest
// before saving anything; a missing advertised signature is never unsigned.
fn receive(
    folder: &Path,
    offer: &Offer,
    job: &Progress,
    target: Option<&install::Target>,
    key: &wire::Authority,
    mut fetch: impl FnMut(bool, &mut Sink<'_>) -> Result<()>,
) -> Result<Download> {
    job.check()?;
    let mut sig = [0; 64];
    if offer.signed {
        let mut used = 0;
        fetch(true, &mut |chunk| {
            job.check()?;
            if chunk.len() > sig.len() - used {
                return Err(Error::Signature);
            }
            sig[used..used + chunk.len()].copy_from_slice(chunk);
            used += chunk.len();
            Ok(())
        })?;
        key.verify(offer, &sig[..used])?;
    }
    let path = save(folder, offer, job, |push| fetch(false, push))?;
    let plan = target
        .filter(|_| offer.signed)
        .and_then(|t| install::Plan::prepare(t, &path, offer, sig, key).ok());
    Ok(Download {
        path,
        signed: offer.signed,
        plan,
    })
}

enum Done {
    Check(Option<Offer>),
    Download(Download),
}
struct Job {
    progress: Arc<Progress>,
    rx: mpsc::Receiver<Result<Done>>,
    automatic: bool,
}
#[derive(Default)]
struct Controller {
    portable: bool,
    dir: Option<PathBuf>,
    prefs: Prefs,
    job: Option<Job>,
    state: i32,
    offer: Option<Offer>,
    download: Option<Download>,
    armed: bool,
    error: Option<Error>,
}
impl Drop for Job {
    fn drop(&mut self) {
        self.progress.cancel();
    }
}
impl Controller {
    fn reset(&mut self) {
        self.state = IDLE;
        self.offer = None;
        self.error = None;
        self.download = None;
        self.armed = false;
    }
    fn fail(&mut self, error: Error) -> i32 {
        self.error = Some(error);
        self.state = FAILED;
        -1
    }
    fn checked(&mut self, auto: bool, result: Result<Option<Offer>>) {
        self.reset();
        match result {
            Ok(Some(a)) if !auto || self.prefs.skip != a.version => {
                self.offer = Some(a);
                self.state = AVAILABLE;
            }
            _ if auto => {}
            Ok(_) => self.state = LATEST,
            Err(e) => {
                self.fail(e);
            }
        }
    }
    fn start(
        &mut self,
        state: i32,
        automatic: bool,
        task: impl FnOnce(&Progress) -> Result<Done> + Send + 'static,
    ) -> i32 {
        let (tx, rx) = mpsc::channel();
        let progress = Arc::new(Progress::default());
        let worker = progress.clone();
        if std::thread::Builder::new()
            .name("updates".into())
            .spawn(move || {
                let _ = tx.send(task(&worker));
            })
            .is_err()
        {
            if automatic {
                self.reset();
                return -1;
            }
            return self.fail(Error::Worker);
        }
        self.error = None;
        self.state = state;
        self.job = Some(Job {
            progress,
            rx,
            automatic,
        });
        1
    }
    fn poll(&mut self) {
        let Some(job) = &self.job else { return };
        let result = match job.rx.try_recv() {
            Ok(r) => r,
            Err(mpsc::TryRecvError::Empty) => return,
            Err(_) => Err(Error::Worker),
        };
        let automatic = job.automatic;
        let cancelled = job.progress.check().is_err();
        self.job = None;
        if cancelled {
            if self.state == DOWNLOADING {
                self.state = AVAILABLE
            } else {
                self.reset()
            }
            return;
        }
        match result {
            Ok(Done::Check(offer)) => self.checked(automatic, Ok(offer)),
            Ok(Done::Download(download)) => {
                self.state = DOWNLOADED;
                self.download = Some(download);
            }
            Err(e) if self.state == CHECKING => self.checked(automatic, Err(e)),
            Err(e) => {
                self.fail(e);
            }
        }
    }
    fn text(&self, field: i32) -> String {
        let a = self.offer.as_ref();
        match field {
            0 => INSTALLED.to_owned(),
            1 => a.map(|a| a.version.clone()).unwrap_or_default(),
            2 => a
                .map(|a| match a.size {
                    n if n >= 1048576 => format!("{:.1} МБ", n as f64 / 1048576.).replace('.', ","),
                    n if n >= 1024 => format!("{} КБ", n.div_ceil(1024)),
                    n => format!("{n} Б"),
                })
                .unwrap_or_default(),
            3 => a.map(|a| a.notes.clone()).unwrap_or_default(),
            4 => self.error.map(Error::text).unwrap_or_default().into(),
            5 => self
                .download
                .as_ref()
                .map(|d| d.path.to_string_lossy().into_owned())
                .unwrap_or_default(),
            6 => a.map(|a| a.filename.clone()).unwrap_or_default(),
            _ => String::new(),
        }
    }
}

// Opaque pointer owned exclusively by the UI thread. Only state() consumes
// worker messages; all text fields belong to the same snapshot between polls.
#[no_mangle]
extern "C" fn vp_update_new(portable: i32) -> *mut Controller {
    let dir = if portable != 0 { None } else { prefs_dir() };
    let prefs = dir
        .as_deref()
        .and_then(|d| local(d).ok())
        .and_then(|d| read_prefs(&d).ok())
        .unwrap_or_default();
    Box::into_raw(Box::new(Controller {
        portable: portable != 0,
        dir,
        prefs,
        ..Default::default()
    }))
}
pub(crate) use install::initialize;
static EXIT_PLAN: std::sync::Mutex<Option<install::Plan>> = std::sync::Mutex::new(None);
fn take_plan() -> Option<install::Plan> {
    EXIT_PLAN.lock().ok()?.take()
}
// A normal WM_DESTROY signal and success from the outer native loop are both
// required. The UI thread never opens an archive or waits for a worker.
pub(crate) fn finish(normal: bool) -> bool {
    let Some(plan) = take_plan() else { return true };
    if !normal {
        return false;
    }
    let Some(target) = install::RUNNING.get() else {
        return false;
    };
    wire::authority()
        .and_then(|key| plan.apply(target, &key))
        .is_ok()
}
#[no_mangle]
unsafe extern "C" fn vp_update_install_state(p: *mut Controller) -> i32 {
    let Some(c) = p.as_ref() else { return 0 };
    let Some(download) = c.download.as_ref() else {
        return 0;
    };
    if c.state != DOWNLOADED || c.job.is_some() || !download.signed {
        0
    } else if download.plan.is_none()
        || c.portable
        || c.prefs.flags & 2 == 0 && c.offer.as_ref().is_some_and(|a| a.version.contains('-'))
    {
        3
    } else if c.armed {
        2
    } else {
        1
    }
}
#[no_mangle]
unsafe extern "C" fn vp_update_arm(p: *mut Controller, enable: i32) -> i32 {
    if !matches!(enable, 0 | 1) || !matches!(vp_update_install_state(p), 1 | 2) {
        return 0;
    }
    (*p).armed = enable != 0;
    1
}
#[no_mangle]
unsafe extern "C" fn vp_update_exit(p: *mut Controller) {
    if vp_update_install_state(p) != 2 {
        return;
    }
    let c = &mut *p;
    c.armed = false;
    if let Ok(mut slot) = EXIT_PLAN.lock() {
        if slot.is_none() {
            *slot = c.download.as_mut().and_then(|d| d.plan.take());
        }
    }
}
#[no_mangle]
unsafe extern "C" fn vp_update_drop(p: *mut Controller) {
    if !p.is_null() {
        drop(Box::from_raw(p))
    }
}
#[no_mangle]
unsafe extern "C" fn vp_update_prefs(p: *mut Controller) -> i32 {
    p.as_ref().map_or(0, |c| c.prefs.flags)
}
#[no_mangle]
unsafe extern "C" fn vp_update_config(p: *mut Controller, flags: i32) -> i32 {
    let Some(c) = p.as_mut() else { return 0 };
    if !(0..=3).contains(&flags) || c.job.is_some() || c.armed || c.portable && flags & 1 != 0 {
        return 0;
    }
    let old = c.prefs.flags;
    if c.portable {
        c.prefs.flags = flags;
    } else if let Some((prefs, true)) = c.dir.as_deref().and_then(|d| {
        edit(d, |p| {
            // Never undo a concurrent opt-out by saving stale checkbox bits.
            if p.flags != old && p.flags != flags {
                return false;
            }
            p.flags = flags;
            true
        })
        .ok()
    }) {
        c.prefs = prefs;
    } else {
        c.error = Some(Error::Settings);
        return 0;
    }
    if old & 2 != flags & 2 && c.state != DOWNLOADED {
        c.reset();
    }
    1
}
#[no_mangle]
unsafe extern "C" fn vp_update_check(p: *mut Controller, automatic: i32) -> i32 {
    let Some(c) = p.as_mut() else { return -1 };
    if c.job.is_some() || c.armed {
        return 0;
    }
    let auto = automatic != 0;
    if auto {
        if c.portable || c.prefs.flags & 1 == 0 || c.state == DOWNLOADED {
            return 0;
        }
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let (prefs, due) = match c
            .dir
            .as_deref()
            .ok_or(Error::Settings)
            .and_then(|d| reserve(d, now))
        {
            Ok(pair) => pair,
            Err(Error::Busy) => return 0,
            Err(_) => {
                c.reset();
                return -1;
            }
        };
        if c.state != DOWNLOADED && (c.prefs.flags ^ prefs.flags) & 2 != 0 {
            c.reset();
        }
        c.prefs = prefs;
        if !due {
            return 0;
        }
    }
    let pre = c.prefs.flags & 2 != 0;
    c.reset();
    c.start(CHECKING, auto, move |progress| {
        wire::check(INSTALLED, pre, progress).map(Done::Check)
    })
}
#[no_mangle]
unsafe extern "C" fn vp_update_download(p: *mut Controller, folder: *const u16) -> i32 {
    let Some(c) = p.as_mut() else { return -1 };
    if c.job.is_some() || c.armed {
        return 0;
    }
    let Some(a) = c.offer.clone() else {
        return c.fail(Error::Metadata);
    };
    if folder.is_null() {
        return c.fail(Error::Disk);
    }
    let Some(n) = (0..32768).find(|i| *folder.add(*i) == 0) else {
        return c.fail(Error::Disk);
    };
    let Ok(dir) = String::from_utf16(std::slice::from_raw_parts(folder, n)) else {
        return c.fail(Error::Disk);
    };
    c.download = None;
    let portable = c.portable;
    c.start(DOWNLOADING, false, move |progress| {
        let target = install::RUNNING.get().filter(|_| !portable);
        receive(
            Path::new(&dir),
            &a,
            progress,
            target,
            &wire::authority()?,
            |signature, push| wire::download(&a, progress, signature, push),
        )
        .map(Done::Download)
    })
}
#[no_mangle]
unsafe extern "C" fn vp_update_cancel(p: *mut Controller) {
    if let Some(job) = p.as_ref().and_then(|c| c.job.as_ref()) {
        job.progress.cancel();
    }
}
#[no_mangle]
unsafe extern "C" fn vp_update_skip(p: *mut Controller) -> i32 {
    let Some(c) = p.as_mut() else { return 0 };
    if c.state != AVAILABLE {
        return 0;
    }
    let (Some(a), Some(dir)) = (&c.offer, &c.dir) else {
        return 0;
    };
    match edit(dir, |p| {
        p.skip = a.version.clone();
        true
    }) {
        Ok((prefs, _)) => {
            c.prefs = prefs;
            c.reset();
            1
        }
        Err(_) => {
            c.error = Some(Error::Settings);
            0
        }
    }
}
#[no_mangle]
unsafe extern "C" fn vp_update_state(p: *mut Controller) -> i32 {
    let Some(c) = p.as_mut() else { return IDLE };
    c.poll();
    c.state
}
#[no_mangle]
unsafe extern "C" fn vp_update_percent(p: *mut Controller) -> i32 {
    let Some(c) = p.as_ref() else { return 0 };
    if c.state == DOWNLOADED {
        return 100;
    }
    c.job
        .as_ref()
        .map_or(0, |j| j.progress.percent.load(SeqCst) as i32)
}
#[no_mangle]
unsafe extern "C" fn vp_update_text(
    p: *mut Controller,
    field: i32,
    out: *mut u16,
    cap: i32,
) -> i32 {
    if out.is_null() || cap <= 0 {
        return 0;
    }
    let mut n = 0;
    if let Some(c) = p.as_ref() {
        for ch in c.text(field).chars() {
            if n + ch.len_utf16() >= cap as usize {
                break;
            }
            for unit in ch.encode_utf16(&mut [0u16; 2]) {
                *out.add(n) = *unit;
                n += 1;
            }
        }
    }
    *out.add(n) = 0;
    n as i32
}

#[cfg(test)]
mod tests {
    use super::*;
    pub(super) fn temp(label: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("vp-{}-{label}", std::process::id()));
        fs::create_dir(&root).unwrap();
        root
    }
    pub(super) fn offer() -> Offer {
        Offer {
            version: "1.2.3".into(),
            filename: "Vulporyn-1.2.3-win64-Lite.zip".into(),
            size: 3,
            digest: [
                0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea, 0x41, 0x41, 0x40, 0xde, 0x5d, 0xae,
                0x22, 0x23, 0xb0, 0x03, 0x61, 0xa3, 0x96, 0x17, 0x7a, 0x9c, 0xb4, 0x10, 0xff, 0x61,
                0xf2, 0x00, 0x15, 0xad,
            ],
            notes: "Тест".into(),
            signed: false,
        }
    }
    #[test]
    fn long_local_folder_and_nonlocal_rejection() {
        let root = temp("long");
        let nested = root.join("ф".repeat(130)).join("я".repeat(120));
        fs::create_dir_all(&nested).unwrap();
        for path in [
            Path::new(r"\\host\share"),
            Path::new(r"D:\..\x"),
            Path::new("."),
        ] {
            assert_eq!(
                save(path, &offer(), &Progress::default(), |_| panic!()),
                Err(Error::Disk)
            );
        }
        let output = save(&nested, &offer(), &Progress::default(), |push| push(b"abc")).unwrap();
        assert_eq!(fs::read(output).unwrap(), b"abc");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn verified_download_no_replace_cleanup() {
        let root = temp("save");
        let a = offer();
        let path = root.join(&a.filename);
        for bytes in [b"ab".as_slice(), b"xyz", b"abcd"] {
            assert_eq!(
                save(&root, &a, &Progress::default(), |push| push(bytes)),
                Err(Error::Integrity)
            );
            assert_eq!(root.read_dir().unwrap().count(), 0);
        }
        let job = Progress::default();
        assert_eq!(
            save(&root, &a, &job, |push| {
                push(b"abc")?;
                job.cancel();
                Ok(())
            }),
            Err(Error::Cancelled)
        );
        assert_eq!(
            save(&root, &a, &Progress::default(), |push| {
                push(b"a")?;
                Err(Error::Network)
            }),
            Err(Error::Network)
        );
        assert_eq!(root.read_dir().unwrap().count(), 0);
        assert_eq!(
            save(&root, &a, &Progress::default(), |push| {
                fs::write(&path, b"old").unwrap();
                push(b"abc")
            }),
            Err(Error::Exists)
        );
        assert_eq!(
            save(&root, &a, &Progress::default(), |_| panic!()),
            Err(Error::Exists)
        );
        assert_eq!(fs::read(&path).unwrap(), b"old");
        fs::remove_file(&path).unwrap();
        assert_eq!(
            save(&root, &a, &Progress::default(), |push| {
                push(b"ab")?;
                push(b"c")
            })
            .unwrap(),
            path
        );
        assert_eq!(fs::read(&path).unwrap(), b"abc");
        assert_eq!(root.read_dir().unwrap().count(), 1);
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn locked_opt_in_day_and_skip() {
        let dir = temp("prefs");
        assert!(!reserve(&dir, 100000).unwrap().1);
        edit(&dir, |p| {
            p.flags = 3;
            true
        })
        .unwrap();
        assert!(reserve(&dir, 100000).unwrap().1);
        edit(&dir, |p| {
            p.skip = "1.2.3".into();
            true
        })
        .unwrap();
        assert!(!reserve(&dir, 99999).unwrap().1);
        assert!(!reserve(&dir, 186399).unwrap().1);
        let (p, ok) = reserve(&dir, 186400).unwrap();
        assert!(ok);
        assert_eq!((p.flags, p.skip.as_str()), (3, "1.2.3"));
        edit(&dir, |_| {
            assert!(reserve(&dir, 300000).is_err());
            false
        })
        .unwrap();
        fs::remove_dir_all(dir).unwrap();
    }
    #[test]
    fn portable_no_auto_and_silent_results() {
        unsafe {
            let p = vp_update_new(1);
            assert_eq!(vp_update_prefs(p), 0);
            assert_eq!(vp_update_config(p, 3), 0);
            assert_eq!(vp_update_config(p, 2), 1);
            assert_eq!(vp_update_check(p, 1), 0);
            assert!((*p).dir.is_none());
            let mut buf = [1u16; 2];
            assert_eq!(vp_update_text(p, 0, buf.as_mut_ptr(), 2), 1);
            assert_eq!(buf[1], 0);
            for r in [Ok(None), Err(Error::Network), Ok(Some(offer()))] {
                (*p).prefs.skip = "1.2.3".into();
                (*p).checked(true, r);
                assert_eq!(vp_update_state(p), 0);
            }
            (*p).checked(false, Ok(Some(offer())));
            assert_eq!(vp_update_state(p), 3);
            (*p).checked(false, Err(Error::Network));
            assert_eq!(vp_update_state(p), 6);
            assert!(vp_update_text(p, 4, buf.as_mut_ptr(), 2) > 0);
            vp_update_drop(p);
        }
    }

    #[test]
    fn detached_worker_cancellation_and_busy() {
        use std::time::Duration;
        let p = vp_update_new(1);
        let (tx, rx) = mpsc::channel();
        let (done, wait) = mpsc::channel();
        unsafe {
            assert_eq!(
                (*p).start(CHECKING, false, move |progress| {
                    let signaled = rx.recv_timeout(Duration::from_secs(3)).is_ok();
                    done.send((signaled, progress.check())).unwrap();
                    Ok(Done::Check(Some(offer())))
                }),
                1
            );
            assert_eq!(vp_update_check(p, 0), 0);
            assert_eq!(vp_update_download(p, ptr::null()), 0);
            assert_eq!(vp_update_state(p), CHECKING);
            vp_update_drop(p);
        }
        tx.send(()).unwrap();
        assert_eq!(
            wait.recv_timeout(Duration::from_secs(3)).unwrap(),
            (true, Err(Error::Cancelled))
        );
    }

    #[test]
    fn cancelled_check_discards_offer() {
        let p = vp_update_new(1);
        unsafe {
            assert_eq!(
                (*p).start(CHECKING, false, |_| Ok(Done::Check(Some(offer())))),
                1
            );
            vp_update_cancel(p);
            assert_eq!(wait(p), IDLE);
            assert!((*p).offer.is_none());
            vp_update_drop(p);
        }
    }
    unsafe fn wait(p: *mut Controller) -> i32 {
        let start = std::time::Instant::now();
        loop {
            let state = vp_update_state(p);
            if !matches!(state, CHECKING | DOWNLOADING) {
                return state;
            }
            assert!(start.elapsed().as_secs() < 90);
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }

    #[test]
    fn stale_window_cannot_reenable_auto_or_announce_old_offer() {
        let dir = temp("stale");
        let mut c = Controller {
            dir: Some(dir.clone()),
            ..Controller::default()
        };
        unsafe {
            assert_eq!(vp_update_config(&mut c, 1), 1);
            edit(&dir, |p| {
                p.flags = 0;
                true
            })
            .unwrap();
            // This window only toggled prereleases; automatic access was revoked elsewhere.
            assert_eq!(vp_update_config(&mut c, 3), 0);
            assert_eq!(read_prefs(&dir).unwrap().flags, 0);
            c.checked(false, Ok(Some(offer())));
            edit(&dir, |_| {
                assert_eq!(vp_update_check(&mut c, 1), 0);
                false
            })
            .unwrap();
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    #[ignore = "requires explicit anonymous GitHub access and isolated D: scratch"]
    fn public_github() {
        let dir = temp("public");
        assert!(dir.starts_with(r"D:\"));
        let a = wire::check("0.0.0", false, &Progress::default())
            .unwrap()
            .unwrap();
        let mut c = Controller {
            portable: true,
            ..Default::default()
        };
        c.checked(false, Ok(Some(a.clone())));
        let folder: Vec<_> = dir.as_os_str().encode_wide().chain([0]).collect();
        unsafe {
            assert_eq!(vp_update_download(&mut c, folder.as_ptr()), 1);
            assert_eq!(wait(&mut c), DOWNLOADED, "{:?}", c.error);
            assert_eq!(vp_update_percent(&mut c), 100);
        }
        assert_eq!(c.text(6), a.filename);
        assert_eq!(Path::new(&c.text(5)), dir.join(&a.filename));
        assert_eq!(fs::metadata(dir.join(&a.filename)).unwrap().len(), a.size);
        println!("{} {} bytes verified", a.filename, a.size);
        fs::remove_dir_all(dir).unwrap();
    }
}
