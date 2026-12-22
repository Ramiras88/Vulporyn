//! Signed Windows Lite archive and normal-exit replacement. No installer process,
//! persistent requests, shell, or destination names supplied by an archive.
use super::*;
use Error::{Disk, Integrity};

const EXE: &str = "vulporyn.exe";
const MAX_EXE: usize = 64 * 1024 * 1024;
const MAX_ZIP: u64 = 64 * 1024 * 1024;
fn require(condition: bool) -> Result<()> {
    if condition {
        Ok(())
    } else {
        Err(Integrity)
    }
}
fn word(b: &[u8], i: usize) -> Result<u16> {
    Ok(u16::from_le_bytes(
        b.get(i..i + 2)
            .ok_or(Integrity)?
            .try_into()
            .map_err(|_| Integrity)?,
    ))
}
fn dword(b: &[u8], i: usize) -> Result<u32> {
    Ok(u32::from_le_bytes(
        b.get(i..i + 4)
            .ok_or(Integrity)?
            .try_into()
            .map_err(|_| Integrity)?,
    ))
}

// Only the two contiguous ZIP32 records emitted by package_lite.py. No flags,
// extras, descriptors, aliases, links, comments, prepended or trailing data.
fn member(
    local: &mut &[u8],
    central: &mut &[u8],
    offset: usize,
    name: &str,
    limit: usize,
) -> Result<Vec<u8>> {
    let (h, rest) = local.split_at_checked(30 + name.len()).ok_or(Integrity)?;
    let (c, next) = central.split_at_checked(46 + name.len()).ok_or(Integrity)?;
    require(
        &h[..4] == b"PK\x03\x04"
            && &c[..4] == b"PK\x01\x02"
            && h[4..30] == c[6..32]
            && word(h, 4)? == 20
            && word(h, 6)? == 0
            && word(h, 8)? == 8
            && word(h, 26)? as usize == name.len()
            && word(h, 28)? == 0
            && &h[30..] == name.as_bytes()
            && &c[46..] == name.as_bytes()
            && c[32..38] == [0; 6]
            && matches!(dword(c, 38)?, 0 | 0x01800000)
            && dword(c, 42)? as usize == offset,
    )?;
    let size = dword(h, 22)? as usize;
    require((1..=limit).contains(&size))?;
    let (compressed, next_local) = rest
        .split_at_checked(dword(h, 18)? as usize)
        .ok_or(Integrity)?;
    let mut out = Vec::new();
    out.try_reserve_exact(size + 1).map_err(|_| Disk)?;
    out.resize(size + 1, 0);
    let mut deflate = flate2::Decompress::new(false);
    let status = deflate
        .decompress(compressed, &mut out, flate2::FlushDecompress::Finish)
        .map_err(|_| Integrity)?;
    require(
        status == flate2::Status::StreamEnd
            && deflate.total_in() == compressed.len() as u64
            && deflate.total_out() == size as u64,
    )?;
    out.truncate(size);
    require(crc32fast::hash(&out) == dword(h, 14)?)?;
    *local = next_local;
    *central = next;
    Ok(out)
}
fn unpack(data: &[u8], version: &str) -> Result<Vec<u8>> {
    let (zip, end) = data
        .split_at_checked(data.len().checked_sub(22).ok_or(Integrity)?)
        .ok_or(Integrity)?;
    require(&end[..12] == b"PK\x05\x06\0\0\0\0\x02\0\x02\0" && word(end, 20)? == 0)?;
    let offset = dword(end, 16)? as usize;
    let (mut local, mut central) = zip.split_at_checked(offset).ok_or(Integrity)?;
    require(dword(end, 12)? as usize == central.len())?;
    let exe = member(&mut local, &mut central, 0, EXE, MAX_EXE)?;
    let second = offset - local.len();
    let readme = member(&mut local, &mut central, second, "README.md", 1024 * 1024)?;
    // The Lite packager binds the version via README, not a PE version resource.
    require(
        local.is_empty()
            && central.is_empty()
            && readme.starts_with(format!("# Vulporyn Lite {version} ").as_bytes()),
    )?;
    let pe = dword(&exe, 60)? as usize;
    require(
        exe.starts_with(b"MZ")
            && pe >= 64
            && dword(&exe, pe)? == 0x4550
            && word(&exe, pe + 4)? == 0x8664
            && word(&exe, pe + 22)? & 0x2002 == 2
            && word(&exe, pe + 24)? == 0x20b
            && dword(&exe, pe + 40)? != 0
            && word(&exe, pe + 92)? == 2,
    )?;
    Ok(exe)
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Identity {
    volume: u32,
    index: (u32, u32),
    write: (u32, u32),
    size: u64,
}
fn identity(file: &File) -> Result<Identity> {
    let mut i = BY_HANDLE_FILE_INFORMATION::default();
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut i) } == 0 {
        return Err(Disk);
    }
    require(
        i.nNumberOfLinks == 1
            && i.dwFileAttributes
                & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DEVICE)
                == 0,
    )?;
    Ok(Identity {
        volume: i.dwVolumeSerialNumber,
        index: (i.nFileIndexHigh, i.nFileIndexLow),
        write: (
            i.ftLastWriteTime.dwHighDateTime,
            i.ftLastWriteTime.dwLowDateTime,
        ),
        size: (u64::from(i.nFileSizeHigh) << 32) | u64::from(i.nFileSizeLow),
    })
}
fn open_regular(path: &Path, access: u32) -> Result<File> {
    OpenOptions::new()
        .access_mode(FILE_GENERIC_READ | access)
        .share_mode(FILE_SHARE_READ)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(|_| Disk)
}
fn backup(path: &Path) -> PathBuf {
    path.with_file_name(format!("vulporyn.exe.{INSTALLED}.bak"))
}
fn ensure_absent(path: &Path) -> Result<()> {
    match path.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Ok(_) => Err(Error::Exists),
        _ => Err(Disk),
    }
}
pub(super) struct Target {
    path: PathBuf,
    id: Identity,
}
impl Target {
    fn capture(path: PathBuf) -> Result<Self> {
        require(path.file_name() == Some(std::ffi::OsStr::new(EXE)))?;
        let parent = path.parent().ok_or(Disk)?;
        let _pins = pin_folder(parent)?;
        require(local(parent)? == parent)?;
        let file = open_regular(&path, 0)?;
        let id = identity(&file)?;
        let mut fs = [0u16; 32];
        let ok = unsafe {
            GetVolumeInformationByHandleW(
                file.as_raw_handle(),
                ptr::null_mut(),
                0,
                ptr::null_mut(),
                ptr::null_mut(),
                ptr::null_mut(),
                fs.as_mut_ptr(),
                fs.len() as u32,
            )
        };
        require(
            ok != 0 && fs[..5] == [78, 84, 70, 83, 0] && (1..=MAX_EXE as u64).contains(&id.size),
        )?;
        Ok(Self { path, id })
    }
    fn pin(&self) -> Result<Vec<File>> {
        let parent = self.path.parent().ok_or(Disk)?;
        let mut pins = pin_folder(parent)?;
        pins.push(
            OpenOptions::new()
                .access_mode(FILE_ADD_FILE | FILE_LIST_DIRECTORY)
                .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
                .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
                .open(parent)
                .map_err(|_| Disk)?,
        );
        Ok(pins)
    }
    fn open(&self) -> Result<File> {
        let file = open_regular(&self.path, DELETE)?;
        require(identity(&file)? == self.id)?;
        ensure_absent(&backup(&self.path))?;
        Ok(file)
    }
}
fn stage(dir: &Path, exe: &[u8]) -> Result<Pending> {
    use std::io::Seek;
    let mut tmp = Pending::new(dir)?;
    tmp.0
        .write_all(exe)
        .and_then(|_| tmp.0.sync_all())
        .and_then(|_| tmp.0.rewind())
        .map_err(|_| Disk)?;
    // Delete-pending temp handles report zero NTFS links until publication.
    require(tmp.0.metadata().map_err(|_| Disk)?.len() == exe.len() as u64)?;
    let mut buf = [0; 32768];
    for chunk in exe.chunks(buf.len()) {
        tmp.0
            .read_exact(&mut buf[..chunk.len()])
            .map_err(|_| Disk)?;
        require(&buf[..chunk.len()] == chunk)?;
    }
    Ok(tmp)
}
// ReplaceFileW accepts pre-existing backups and reopens the replacement by
// name. Use two no-clobber renames instead, holding both exclusive identities.
// A crash or competing create in the gap leaves the original at the backup
// name. Never overwrite a third file, even when recovering from a failed swap.
fn swap(old: &File, path: &Path, publish: impl FnOnce() -> Result<()>) -> Result<()> {
    rename_handle(old, &backup(path), false)?;
    if let Err(e) = publish() {
        rename_handle(old, path, false)?;
        return Err(e);
    }
    Ok(())
}

fn fingerprint(file: &File) -> Result<[u8; 32]> {
    let mut reader = file.take(MAX_EXE as u64 + 1);
    let mut buf = [0; 32768];
    let hash = Sha256::new()?;
    loop {
        let count = reader.read(&mut buf).map_err(|_| Disk)?;
        if count == 0 {
            break;
        }
        hash.update(&buf[..count])?;
    }
    require(reader.limit() > 0)?;
    hash.finish()
}

pub(super) struct Plan {
    offer: Offer,
    signature: [u8; 64],
    archive: PathBuf,
    source: Identity,
    original: [u8; 32],
}
impl Plan {
    fn payload(&self, key: &wire::Authority) -> Result<Vec<u8>> {
        let a = &self.offer;
        require(
            wire::version(&a.version).ok_or(Integrity)?
                > wire::version(INSTALLED).ok_or(Integrity)?
                && a.size <= MAX_ZIP
                && self.archive.file_name() == Some(std::ffi::OsStr::new(&a.filename)),
        )?;
        key.verify(a, &self.signature)?;
        let _pins = pin_folder(self.archive.parent().ok_or(Disk)?)?;
        let file = open_regular(&self.archive, 0)?;
        require(identity(&file)? == self.source && self.source.size == a.size)?;
        let mut bytes = Vec::new();
        bytes.try_reserve_exact(a.size as usize).map_err(|_| Disk)?;
        bytes.resize(a.size as usize, 0);
        (&file).read_exact(&mut bytes).map_err(|_| Disk)?;
        let hash = Sha256::new()?;
        hash.update(&bytes)?;
        require(hash.finish()? == a.digest)?;
        unpack(&bytes, &a.version)
    }
    pub(super) fn prepare(
        target: &Target,
        archive: &Path,
        a: &Offer,
        signature: [u8; 64],
        key: &wire::Authority,
    ) -> Result<Self> {
        let _pins = pin_folder(archive.parent().ok_or(Disk)?)?;
        let source = identity(&open_regular(archive, 0)?)?;
        let _target = target.pin()?;
        let original = fingerprint(&target.open()?)?;
        let plan = Self {
            offer: a.clone(),
            signature,
            archive: archive.to_owned(),
            source,
            original,
        };
        plan.payload(key)?;
        Ok(plan)
    }
    pub(super) fn apply(&self, target: &Target, key: &wire::Authority) -> Result<()> {
        let exe = self.payload(key)?;
        let _target = target.pin()?;
        let old = target.open()?;
        require(fingerprint(&old)? == self.original)?;
        let stage = stage(target.path.parent().ok_or(Disk)?, &exe)?;
        require(identity(&old)? == target.id)?;
        swap(&old, &target.path, || stage.publish(&target.path, false))
    }
}

// Snapshot the running file identity before displaying a window. A concurrent
// updater must never make this process act on a different file at that name.
pub(super) static RUNNING: std::sync::OnceLock<Target> = std::sync::OnceLock::new();
pub(crate) fn initialize() {
    if let Some(target) = std::env::current_exe()
        .ok()
        .and_then(|path| Target::capture(path).ok())
    {
        let _ = RUNNING.set(target);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn archive(exe: &[u8], ver: &str) -> Vec<u8> {
        use flate2::{write::DeflateEncoder, Compression};
        let mut buf = Vec::new();
        let mut cd = Vec::new();
        let readme = format!("# Vulporyn Lite {ver} • Windows 11 x64\n");
        for (name, data) in [(EXE, exe), ("README.md", readme.as_bytes())] {
            let mut def = DeflateEncoder::new(Vec::new(), Compression::fast());
            def.write_all(data).unwrap();
            let bytes = def.finish().unwrap();
            let mut meta = vec![20, 0, 0, 0, 8, 0, 0, 0, 0, 0];
            for n in [crc32fast::hash(data), bytes.len() as u32, data.len() as u32] {
                meta.extend(n.to_le_bytes());
            }
            meta.extend([name.len() as u8, 0, 0, 0]);
            cd.extend(b"PK\x01\x02\x14\x00");
            cd.extend(&meta);
            cd.extend([0; 10]);
            cd.extend((buf.len() as u32).to_le_bytes());
            cd.extend(name.as_bytes());
            buf.extend(b"PK\x03\x04");
            buf.extend(meta);
            buf.extend(name.as_bytes());
            buf.extend(bytes);
        }
        let offset = buf.len() as u32;
        buf.extend(&cd);
        buf.extend(b"PK\x05\x06\0\0\0\0\x02\0\x02\0");
        buf.extend((cd.len() as u32).to_le_bytes());
        buf.extend(offset.to_le_bytes());
        buf.extend([0, 0]);
        buf
    }

    #[test]
    fn zip_only_exact_lite_layout() {
        let mut exe = fs::read(std::env::current_exe().unwrap()).unwrap();
        let pe = dword(&exe, 60).unwrap() as usize;
        exe[pe + 92] = 2;
        let zip = archive(&exe, "1.2.3");
        assert_eq!(unpack(&zip, "1.2.3").unwrap().len(), exe.len());
        assert!(unpack(&zip, "1.2.4").is_err());
        assert!(unpack(&archive(b"MZ", "1.2.3"), "1.2.3").is_err());
        let cd = zip.len() - 22 - 92 - EXE.len() - 9;
        for i in [
            0,
            6,
            8,
            14,
            18,
            22,
            28,
            30,
            cd + 8,
            cd + 16,
            cd + 30,
            cd + 32,
            cd + 38,
            cd + 42,
            cd + 46,
            zip.len() - 12,
            zip.len() - 1,
        ] {
            let mut changed = zip.clone();
            changed[i] ^= 0x40;
            assert!(unpack(&changed, "1.2.3").is_err(), "{i}");
        }
        for len in [0, 4, 22, 100, zip.len() - 1] {
            assert!(unpack(&zip[..len], "1.2.3").is_err());
        }
    }

    #[test]
    #[ignore = "requires explicit local VP_ZIP 0.1.0 fixture"]
    fn released_zip_layout() {
        let data = fs::read(std::env::var_os("VP_ZIP").unwrap()).unwrap();
        let exe = unpack(&data, "0.1.0").unwrap();
        assert_eq!(exe.len(), 2397696);
    }

    #[test]
    #[ignore = "child of mapped_copy_replacement; reads only the parent's pipe"]
    fn held_child() {
        println!("READY");
        std::io::stdout().flush().unwrap();
        let mut line = String::new();
        std::io::stdin().read_line(&mut line).unwrap();
    }

    #[test]
    fn mapped_copy_replacement_and_manual_restore() {
        use std::{
            io::{BufRead, BufReader},
            os::windows::process::CommandExt,
            process::{Command, Stdio},
        };
        let root = super::super::tests::temp("mapped");
        let path = root.join(EXE);
        let original = fs::read(std::env::current_exe().unwrap()).unwrap();
        fs::write(&path, &original).unwrap();
        let mut child = Command::new(&path)
            .args([
                "--ignored",
                "--exact",
                "updates::install::tests::held_child",
                "--nocapture",
            ])
            .creation_flags(0x08000000)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut stdout = BufReader::new(child.stdout.take().unwrap());
        let mut line = String::new();
        while !line.contains("READY") {
            assert_ne!(stdout.read_line(&mut line).unwrap(), 0);
        }
        let target = Target::capture(path.clone()).unwrap();
        let previous = backup(&path);
        let old = target.open().unwrap();
        assert!(fs::rename(&path, root.join("other")).is_err());
        // Force failure between the two renames. No path substitution or overwrite.
        assert!(swap(&old, &path, || Err(Disk)).is_err());
        drop(old);
        assert!(!previous.exists());
        assert_eq!(fs::read(&path).unwrap().len(), original.len());
        let old = target.open().unwrap();
        let new = b"test data, never executed";
        let stage = stage(&root, new).unwrap();
        swap(&old, &path, || stage.publish(&path, false)).unwrap();
        drop(old);
        assert!(child.try_wait().unwrap().is_none());
        assert_eq!(fs::read(&path).unwrap(), new);
        assert!(fs::read(&previous).unwrap() == original);
        drop(child.stdin.take());
        assert!(child.wait().unwrap().success());
        fs::rename(&path, root.join("failed.new")).unwrap();
        fs::rename(&previous, &path).unwrap();
        assert!(fs::read(&path).unwrap() == original);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn signed_lifecycle_no_unverified_or_implicit_install() {
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let root = super::super::tests::temp("signed");
        let path = root.join(EXE);
        let old = b"disposable previous";
        fs::write(&path, old).unwrap();
        let target = Target::capture(path.clone()).unwrap();
        let mut exe = fs::read(std::env::current_exe().unwrap()).unwrap();
        let pe = dword(&exe, 60).unwrap() as usize;
        exe[pe + 92] = 2;
        let zip = archive(&exe, "1.2.3");
        let mut offer = super::super::tests::offer();
        offer.signed = true;
        offer.size = zip.len() as u64;
        let hash = Sha256::new().unwrap();
        hash.update(&zip).unwrap();
        offer.digest = hash.finish().unwrap();
        let pair = Ed25519KeyPair::generate_pkcs8(&ring::rand::SystemRandom::new()).unwrap();
        let pair = Ed25519KeyPair::from_pkcs8(pair.as_ref()).unwrap();
        let key = wire::Authority::fixture(pair.public_key().as_ref().try_into().unwrap());
        let hex = offer
            .digest
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        let sig = pair.sign(
            format!(
                "Vulporyn-Update-v1\nstable\nv1.2.3\n{}\n{}\n{hex}\n",
                offer.filename,
                zip.len()
            )
            .as_bytes(),
        );
        let download = |signature: &[u8]| {
            receive(
                &root,
                &offer,
                &Progress::default(),
                Some(&target),
                &key,
                |is_sig, push| push(if is_sig { signature } else { &zip }),
            )
        };
        let saved = root.join(&offer.filename);
        for bad in [&[][..], &[0; 64], &[0; 65], &sig.as_ref()[..63]] {
            assert!(download(bad).is_err());
            assert!(!saved.exists());
        }
        let mut controller = Controller {
            state: DOWNLOADED,
            offer: Some(offer.clone()),
            ..Controller::default()
        };
        let p = &mut controller as *mut Controller;
        unsafe {
            assert_eq!(vp_update_install_state(p), 0);
            assert_eq!(vp_update_arm(p, 1), 0);
            let mut manual = offer.clone();
            manual.signed = false;
            (*p).download = Some(
                receive(
                    &root,
                    &manual,
                    &Progress::default(),
                    Some(&target),
                    &key,
                    |sig, push| {
                        assert!(!sig);
                        push(&zip)
                    },
                )
                .unwrap(),
            );
            assert_eq!(vp_update_install_state(p), 0);
            assert_eq!(vp_update_arm(p, 1), 0);
            fs::remove_file(&saved).unwrap();
            fs::write(backup(&path), b"collision").unwrap();
            (*p).download = Some(download(sig.as_ref()).unwrap());
            assert_eq!(vp_update_install_state(p), 3);
            assert_eq!(vp_update_arm(p, 1), 0);
            assert_eq!(fs::read(backup(&path)).unwrap(), b"collision");
            fs::remove_file(backup(&path)).unwrap();
            fs::remove_file(&saved).unwrap();
            (*p).download = Some(download(sig.as_ref()).unwrap());
            assert_eq!(vp_update_install_state(p), 1);
            assert_eq!(vp_update_arm(p, 1), 1);
            assert_eq!(vp_update_install_state(p), 2);
            assert_eq!(vp_update_config(p, 2), 0);
            assert_eq!(vp_update_check(p, 0), 0);
            assert_eq!(vp_update_check(p, 1), 0);
            assert_eq!(vp_update_download(p, ptr::null()), 0);
            assert_eq!(vp_update_arm(p, 0), 1);
            assert_eq!(vp_update_install_state(p), 1);
            vp_update_exit(p);
            assert!(take_plan().is_none());
            assert_eq!(vp_update_arm(p, 1), 1);
            vp_update_exit(p);
            assert!(!finish(false));
            assert!(take_plan().is_none());
            fs::remove_file(&saved).unwrap();
            (*p).download = Some(download(sig.as_ref()).unwrap());
            assert_eq!(vp_update_arm(p, 1), 1);
            vp_update_exit(p);
        }
        let plan = take_plan().unwrap();
        assert!(take_plan().is_none());
        assert_eq!(fs::read(&path).unwrap(), old);
        assert!(plan.apply(&target, &wire::authority().unwrap()).is_err());
        fs::write(backup(&path), b"collision").unwrap();
        assert!(plan.apply(&target, &key).is_err());
        fs::remove_file(backup(&path)).unwrap();
        let link = root.join("link");
        fs::hard_link(&saved, &link).unwrap();
        assert!(plan.apply(&target, &key).is_err());
        fs::remove_file(link).unwrap();
        assert_eq!(fs::read(&path).unwrap(), old);
        plan.apply(&target, &key).unwrap();
        assert!(fs::read(&path).unwrap() == exe);
        assert_eq!(fs::read(backup(&path)).unwrap(), old);
        fs::remove_file(&path).unwrap();
        fs::rename(backup(&path), &path).unwrap();
        fs::write(&saved, b"tampered").unwrap();
        assert!(plan.apply(&target, &key).is_err());
        assert_eq!(fs::read(&path).unwrap(), old);
        assert!(!backup(&path).exists());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn refuse_replaced_target_and_backup_race() {
        let root = super::super::tests::temp("ident");
        let path = root.join(EXE);
        fs::write(&path, b"original").unwrap();
        let target = Target::capture(path.clone()).unwrap();
        fs::rename(&path, root.join("prior")).unwrap();
        fs::write(&path, b"original").unwrap();
        assert!(target.open().is_err());
        let target = Target::capture(path.clone()).unwrap();
        let held = target.open().unwrap();
        fs::write(backup(&path), b"competitor").unwrap();
        assert!(swap(&held, &path, || panic!()).is_err());
        drop(held);
        assert_eq!(fs::read(&path).unwrap(), b"original");
        assert_eq!(fs::read(backup(&path)).unwrap(), b"competitor");
        assert!(Target::capture(root.join("prior")).is_err());
        fs::remove_dir_all(root).unwrap();
    }
}
