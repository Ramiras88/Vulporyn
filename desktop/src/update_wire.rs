// Keep the admitted tag grammar narrower than SemVer: tags also become path components.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
pub(super) struct Version(u32, u32, u32, u8, u32);

pub(super) fn version(s: &str) -> Option<Version> {
    fn number(s: &str) -> Option<u32> {
        if s.len() > 1 && s.starts_with('0') || !s.bytes().all(|c| c.is_ascii_digit()) {
            return None;
        }
        s.parse().ok()
    }
    let (core, channel, n) = match s.split_once('-') {
        None => (s, 3, 0),
        Some((core, suffix)) => {
            let (stage, n) = suffix.split_once('.')?;
            (
                core,
                match stage {
                    "alpha" => 0,
                    "beta" => 1,
                    "rc" => 2,
                    _ => return None,
                },
                number(n)?,
            )
        }
    };
    let mut parts = core.split('.');
    let v = Version(
        number(parts.next()?)?,
        number(parts.next()?)?,
        number(parts.next()?)?,
        channel,
        n,
    );
    parts.next().is_none().then_some(v)
}

use super::{Error, Result};
use serde::{
    de::{value::MapAccessDeserializer, MapAccess, Visitor},
    Deserialize, Deserializer,
};

// serde also accepts positional arrays for structs; GitHub records and the
// opt-in record must instead have explicit, non-duplicated named fields.
pub(super) struct Object<T>(pub T);
impl<'de, T: Deserialize<'de>> Deserialize<'de> for Object<T> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        struct Named<T>(std::marker::PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for Named<T> {
            type Value = Object<T>;
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("object")
            }
            fn visit_map<A: MapAccess<'de>>(
                self,
                map: A,
            ) -> std::result::Result<Self::Value, A::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(Object)
            }
        }
        d.deserialize_map(Named(std::marker::PhantomData))
    }
}

const MAX_JSON: usize = 2 * 1024 * 1024;
const MAX_FILE: u64 = 256 * 1024 * 1024;

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    prerelease: bool,
    draft: bool,
    body: Option<String>,
    assets: Vec<Object<Asset>>,
}
#[derive(Deserialize)]
struct Asset {
    name: String,
    state: String,
    size: u64,
    digest: Option<String>,
    browser_download_url: String,
}
#[derive(Clone)]
pub(super) struct Offer {
    pub version: String,
    pub filename: String,
    pub size: u64,
    pub digest: [u8; 32],
    pub notes: String,
    pub signed: bool,
}
impl Offer {
    fn path(&self) -> String {
        format!(
            "/Ramiras88/Vulporyn/releases/download/v{}/{}",
            self.version, self.filename
        )
    }
}

fn unhex<const N: usize>(s: &str) -> Option<[u8; N]> {
    if s.len() != 2 * N || !s.is_ascii() {
        return None;
    }
    let mut bytes = [0; N];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).ok()?;
    }
    Some(bytes)
}

pub(super) struct Authority([u8; 32]);
pub(super) fn authority() -> Result<Authority> {
    let hex = include_str!("../../linux/desktop/vp_update_key.py")
        .trim()
        .strip_prefix("PUBLIC_KEY = '")
        .and_then(|s| s.strip_suffix('\''))
        .filter(|s| {
            s.bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        })
        .and_then(unhex)
        .ok_or(Error::Signature)?;
    Ok(Authority(hex))
}
impl Authority {
    #[cfg(test)]
    pub(super) fn fixture(key: [u8; 32]) -> Self {
        Self(key)
    }

    pub(super) fn verify(&self, a: &Offer, sig: &[u8]) -> Result<()> {
        use ring::signature::{UnparsedPublicKey, ED25519};
        use std::fmt::Write;
        let v = version(&a.version).ok_or(Error::Metadata)?;
        if !a.signed
            || a.filename != format!("Vulporyn-{}-win64-Lite.zip", a.version)
            || !(1..=MAX_FILE).contains(&a.size)
            || sig.len() != 64
        {
            return Err(Error::Signature);
        }
        let channel = if v.3 == 3 { "stable" } else { "prerelease" };
        let mut message = format!(
            "Vulporyn-Update-v1\n{channel}\nv{}\n{}\n{}\n",
            a.version, a.filename, a.size
        );
        for byte in a.digest {
            write!(message, "{byte:02x}").map_err(|_| Error::Signature)?;
        }
        message.push('\n');
        UnparsedPublicKey::new(&ED25519, self.0)
            .verify(message.as_bytes(), sig)
            .map_err(|_| Error::Signature)
    }
}

fn notes(body: &str) -> String {
    let mut result = String::new();
    for line in body.lines().map(str::trim).filter(|s| !s.is_empty()) {
        if line.contains(['<', '>', '[', ']', '/', '\\']) || line.starts_with("```") {
            continue;
        }
        let plain: String = line
            .chars()
            .filter(|c| c.is_alphanumeric() || " .,;:!?—–-()«»+%".contains(*c))
            .collect();
        result = plain.split_whitespace().collect::<Vec<_>>().join(" ");
        if !result.is_empty() {
            break;
        }
    }
    result.chars().take(240).collect()
}

pub(super) fn parse(data: &[u8], installed: &str, pre: bool) -> Result<Option<Offer>> {
    use Error::Metadata;
    if data.len() > MAX_JSON {
        return Err(Metadata);
    }
    let current = version(installed).ok_or(Metadata)?;
    let releases: Vec<Object<Release>> = if pre {
        serde_json::from_slice(data).map_err(|_| Metadata)?
    } else {
        vec![serde_json::from_slice(data).map_err(|_| Metadata)?]
    };
    if releases.len() > 30 {
        return Err(Metadata);
    }
    // Duplicate tags could pair an unsigned entry with a signed one.
    let mut tags = std::collections::HashSet::new();
    if releases.iter().any(|Object(r)| !tags.insert(&r.tag_name)) {
        return Err(Metadata);
    }
    let best = releases
        .into_iter()
        .filter_map(|Object(r)| {
            let v = version(r.tag_name.strip_prefix('v')?)?;
            (!r.draft && r.prerelease == (v.3 != 3) && (pre || !r.prerelease)).then_some((v, r))
        })
        .max_by(|a, b| a.0.cmp(&b.0));
    let Some((v, r)) = best else {
        return Err(Metadata);
    };
    if v <= current {
        return Ok(None);
    }
    let version = r.tag_name[1..].to_owned();
    let filename = format!("Vulporyn-{version}-win64-Lite.zip");
    let mut matching = r
        .assets
        .iter()
        .map(|Object(a)| a)
        .filter(|a| a.name == filename);
    let a = matching.next().ok_or(Metadata)?;
    if matching.next().is_some() || a.state != "uploaded" || !(1..=MAX_FILE).contains(&a.size) {
        return Err(Metadata);
    }
    let hex = a
        .digest
        .as_deref()
        .and_then(|d| d.strip_prefix("sha256:"))
        .filter(|s| s.len() == 64 && s.bytes().all(|c| c.is_ascii_hexdigit()))
        .ok_or(Error::Digest)?;
    let digest = unhex(hex).ok_or(Error::Digest)?;
    let sig_name = format!("{filename}.sig");
    let sig_url = format!("{}.sig", a.browser_download_url);
    let mut signatures =
        r.assets.iter().map(|Object(s)| s).filter(|s| {
            s.name.eq_ignore_ascii_case(&sig_name) || s.browser_download_url == sig_url
        });
    let signature = signatures.next();
    if signatures.next().is_some()
        || signature.is_some_and(|s| {
            s.name != sig_name
                || s.size != 64
                || s.state != "uploaded"
                || s.browser_download_url != sig_url
        })
    {
        return Err(Metadata);
    }
    let offer = Offer {
        version,
        filename,
        size: a.size,
        digest,
        notes: notes(r.body.as_deref().unwrap_or_default()),
        signed: signature.is_some(),
    };
    let url = format!("https://github.com{}", offer.path());
    if a.browser_download_url != url {
        return Err(Metadata);
    }
    Ok(Some(offer))
}

// Pass the vetted authority separately to WinHttpConnect. Never reinterpret it as a URL.
fn redirect(url: &str) -> Result<(&str, &str)> {
    let origin = url.strip_prefix("https://").ok_or(Error::Metadata)?;
    let (authority, path) = origin.split_at(origin.find('/').ok_or(Error::Metadata)?);
    let host = authority.strip_suffix(":443").unwrap_or(authority);
    if !matches!(
        host,
        "release-assets.githubusercontent.com" | "objects.githubusercontent.com"
    ) || !path.bytes().all(|b| b.is_ascii_graphic())
        || path.contains(['#', '\\'])
        || path.starts_with("//")
    {
        return Err(Error::Metadata);
    }
    Ok((host, path))
}

use super::{Progress, Sink};
use std::{
    ffi::c_void,
    ptr::{null, null_mut},
    time::{Duration, Instant},
};
use windows_sys::{core::w, Win32::Networking::WinHttp::*};

struct Http(*mut c_void);
impl Http {
    fn new(raw: *mut c_void) -> Result<Self> {
        if raw.is_null() {
            Err(Error::Network)
        } else {
            Ok(Self(raw))
        }
    }
    fn set(&self, key: u32, value: u32) -> Result<()> {
        ok(unsafe { WinHttpSetOption(self.0, key, (&value as *const u32).cast(), 4) })
    }
    fn location(&self) -> Result<String> {
        let mut buf = vec![0u16; 8192];
        let mut len = (buf.len() * 2) as u32;
        ok(unsafe {
            WinHttpQueryHeaders(
                self.0,
                WINHTTP_QUERY_LOCATION,
                null(),
                buf.as_mut_ptr().cast(),
                &mut len,
                null_mut(),
            )
        })?;
        String::from_utf16(&buf[..len as usize / 2]).map_err(|_| Error::Metadata)
    }
}
impl Drop for Http {
    fn drop(&mut self) {
        unsafe {
            WinHttpCloseHandle(self.0);
        }
    }
}
fn ok(v: i32) -> Result<()> {
    if v == 0 {
        Err(Error::Network)
    } else {
        Ok(())
    }
}
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}

// One synchronous WinHTTP session per job. GET only, no ambient proxy credentials,
// cookies, automatic authentication or redirects. Default TLS checks stay enabled.
fn get(asset: bool, mut path: String, job: &Progress, push: &mut Sink<'_>) -> Result<()> {
    let deadline = Instant::now() + Duration::from_secs(if asset { 600 } else { 30 });
    let checkpoint = || {
        job.check()?;
        if Instant::now() >= deadline {
            Err(Error::Network)
        } else {
            Ok(())
        }
    };
    checkpoint()?;
    let session = Http::new(unsafe {
        WinHttpOpen(
            w!("Vulporyn-Updater"),
            WINHTTP_ACCESS_TYPE_NO_PROXY,
            null(),
            null(),
            0,
        )
    })?;
    ok(unsafe { WinHttpSetTimeouts(session.0, 5000, 6000, 6000, 8000) })?;
    session.set(WINHTTP_OPTION_CONNECT_RETRIES, 1)?;
    let mut host = if asset {
        "github.com"
    } else {
        "api.github.com"
    }
    .to_owned();
    for hop in 0..=3 {
        checkpoint()?;
        let conn = Http::new(unsafe { WinHttpConnect(session.0, wide(&host).as_ptr(), 443, 0) })?;
        let req = Http::new(unsafe {
            WinHttpOpenRequest(
                conn.0,
                w!("GET"),
                wide(&path).as_ptr(),
                null(),
                null(),
                null(),
                WINHTTP_FLAG_SECURE | WINHTTP_FLAG_ESCAPE_DISABLE,
            )
        })?;
        req.set(
            WINHTTP_OPTION_DISABLE_FEATURE,
            WINHTTP_DISABLE_AUTHENTICATION | WINHTTP_DISABLE_REDIRECTS | WINHTTP_DISABLE_COOKIES,
        )?;
        ok(unsafe { WinHttpSendRequest(req.0, null(), 0, null(), 0, 0, 0) })?;
        checkpoint()?;
        ok(unsafe { WinHttpReceiveResponse(req.0, null_mut()) })?;
        let mut status = 0u32;
        ok(unsafe {
            WinHttpQueryHeaders(
                req.0,
                WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                null(),
                (&mut status as *mut u32).cast(),
                &mut 4,
                null_mut(),
            )
        })?;
        match status {
            200 => {}
            301 | 302 | 303 | 307 | 308 if asset && hop < 3 => {
                let url = req.location()?;
                let (h, p) = redirect(&url)?;
                host = h.to_owned();
                path = p.to_owned();
                continue;
            }
            _ => return Err(Error::Network),
        }
        let mut buf = vec![0u8; 64 * 1024];
        loop {
            checkpoint()?;
            let mut n = 0;
            ok(unsafe {
                WinHttpReadData(req.0, buf.as_mut_ptr().cast(), buf.len() as u32, &mut n)
            })?;
            checkpoint()?;
            if n == 0 {
                return Ok(());
            }
            push(&buf[..n as usize])?;
        }
    }
    Err(Error::Network)
}

pub(super) fn check(installed: &str, pre: bool, job: &Progress) -> Result<Option<Offer>> {
    let endpoint = if pre {
        "/repos/Ramiras88/Vulporyn/releases?per_page=30"
    } else {
        "/repos/Ramiras88/Vulporyn/releases/latest"
    };
    let mut data = Vec::new();
    get(false, endpoint.into(), job, &mut |chunk| {
        if data.len() + chunk.len() > MAX_JSON {
            return Err(Error::Metadata);
        }
        data.extend_from_slice(chunk);
        Ok(())
    })?;
    parse(&data, installed, pre)
}

pub(super) fn download(
    offer: &Offer,
    job: &Progress,
    signature: bool,
    push: &mut Sink<'_>,
) -> Result<()> {
    let mut path = offer.path();
    if signature {
        path.push_str(".sig");
    }
    get(true, path, job, push)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    fn release(v: &str) -> Value {
        let name = format!("Vulporyn-{v}-win64-Lite.zip");
        json!({"tag_name":format!("v{v}"),"draft":false,"prerelease":v.contains('-'),"body":"## **Новое**\u{202e}  окно\n\n[link](https://example.org)","assets":[{"state":"uploaded","name":name,"size":3,"digest":format!("sha256:{}","a".repeat(64)),"browser_download_url":format!("https://github.com/Ramiras88/Vulporyn/releases/download/v{v}/{name}")}]})
    }

    #[test]
    fn advertised_signature_is_not_optional() {
        let mut r = release("1.0.0");
        let a = r["assets"][0].clone();
        let sig = json!({"name":format!("{}.sig",a["name"].as_str().unwrap()),"state":"uploaded","size":64,
            "browser_download_url":format!("{}.sig", a["browser_download_url"].as_str().unwrap())});
        let valid = |r: &Value| parse(r.to_string().as_bytes(), "0.1.0", false).is_ok();
        assert!(valid(&r));
        r["assets"].as_array_mut().unwrap().push(sig.clone());
        assert!(valid(&r));
        for (field, bad) in [
            ("name", json!("other.sig")),
            ("size", json!(65)),
            ("state", json!("new")),
            ("browser_download_url", json!("https://example.org/a.sig")),
        ] {
            let mut changed = r.clone();
            changed["assets"][1][field] = bad;
            assert!(!valid(&changed), "{field}");
        }
        assert!(parse(
            json!([r, release("1.0.0")]).to_string().as_bytes(),
            "0.1.0",
            true
        )
        .is_err());
        r["assets"].as_array_mut().unwrap().push(sig);
        assert!(!valid(&r));
    }

    #[test]
    fn public_interop_vectors_and_wrong_key() {
        // Independent, ephemeral non-release Ed25519 key. No private material.
        let ephemeral = Authority(
            unhex("51017174299e61f136df04974dca57ca35ca20c12d45ddc09a1b5f19ee99491d").unwrap(),
        );
        let cases = [
            ("0.1.0",1209077,"810dc23fafacd70b24741f5b6f2d3d864e12f6fbea9c230b4df7342634f0f4eb","d2c48bcb7f3749b2487e924f6e3cba434304801d502538442cc4a1213ff797cd24c49233af7400c71366a9dad11f45d5b0e4334d6e19e2357ecdaf70aaf9980e"),
            ("0.2.0-rc.3",28,"663e43a0cbe1fa9cb3db071896ef92c525a4d381aa97db0b0a6d4e4cf2ca0e14","cffa675aa4f53ce7792c202493a78d410ef27d290928f70d0fc1236b5ea968b595811e7bdb8139f7383589f3850876b16122cb308a7cfa7701fe8271e00ce00b"),

        ];
        for (ver, size, hash, signature) in cases {
            let mut a = Offer {
                version: ver.into(),
                filename: format!("Vulporyn-{ver}-win64-Lite.zip"),
                size,
                digest: unhex(hash).unwrap(),
                notes: String::new(),
                signed: true,
            };
            let sig = unhex::<64>(signature).unwrap();
            assert!(ephemeral.verify(&a, &sig).is_ok(), "{ver}");
            assert!(authority().unwrap().verify(&a, &sig).is_err());
            assert!(ephemeral.verify(&a, &sig[..63]).is_err());
            a.size += 1;
            assert!(ephemeral.verify(&a, &sig).is_err());
            a.size -= 1;
            a.digest[0] ^= 1;
            assert!(ephemeral.verify(&a, &sig).is_err());
            a.digest[0] ^= 1;
            a.filename.push('x');
            assert!(ephemeral.verify(&a, &sig).is_err());
        }
    }

    #[test]
    fn highest_eligible_newer_release_only() {
        let select = |data: Value, pre| parse(data.to_string().as_bytes(), "0.1.0", pre);
        assert!(select(release("0.1.0"), false).unwrap().is_none());
        assert!(select(release("0.0.10"), false).unwrap().is_none());
        assert!(select(release("0.2.0-rc.2"), false).is_err());
        let mut draft = release("0.3.0");
        draft["draft"] = json!(true);
        let list = json!([
            draft,
            release("0.1.2"),
            release("0.2.0-rc.10"),
            release("0.2.0-rc.2")
        ]);
        let offered = select(list, true).unwrap().unwrap();
        assert_eq!(offered.version, "0.2.0-rc.10");
        assert_eq!(offered.notes, "Новое окно");
    }

    #[test]
    fn rejects_bad_asset_and_metadata() {
        for (k, v) in [
            ("name", json!("../a")),
            ("browser_download_url", json!("https://***@other/")),
            ("state", json!("new")),
            ("digest", Value::Null),
            ("digest", json!("sha256:abc")),
            ("digest", json!(format!("sha256:{}", "z".repeat(64)))),
            ("size", json!(0)),
            ("size", json!(268435457)),
            ("size", json!(2.5)),
        ] {
            let mut r = release("1.0.0");
            r["assets"][0][k] = v;
            assert!(
                parse(r.to_string().as_bytes(), "0.1.0", false).is_err(),
                "{k}"
            );
        }
        assert!(parse(&vec![b' '; 2 * 1024 * 1024 + 1], "0.1.0", false).is_err());
        assert!(parse(b"{bad", "0.1.0", false).is_err());
    }

    #[test]
    fn accepts_only_https_asset_redirects() {
        for bad in [
            "http://objects.githubusercontent.com/x",
            "https://objects.githubusercontent.com:8443/x",
            "https://objects.githubusercontent.com.evil/x",
            "https://a@objects.githubusercontent.com/x",
            "https://github.com/x",
            "https://objects.githubusercontent.com/x\r\nY",
            "https://objects.githubusercontent.com/x#fragment",
        ] {
            assert!(redirect(bad).is_err());
        }
        assert!(redirect("https://release-assets.githubusercontent.com/path?token=A%2Fb").is_ok());
        assert!(redirect("https://objects.githubusercontent.com:443/x").is_ok());
    }

    #[test]
    fn rejects_positional_data_instead_of_github_objects() {
        let mut r = release("1.0.0");
        let a = r["assets"][0].clone();
        r["assets"][0] = json!([
            a["name"],
            a["state"],
            a["size"],
            a["digest"],
            a["browser_download_url"]
        ]);
        assert!(parse(r.to_string().as_bytes(), "0.1.0", false).is_err());
    }

    #[test]
    fn numeric_versions_and_channels() {
        let tags = [
            "0.1.9",
            "0.1.10-alpha.1",
            "0.1.10-beta.1",
            "0.1.10-rc.2",
            "0.1.10-rc.10",
            "0.1.10",
            "1.0.0",
        ];
        for pair in tags.windows(2) {
            assert!(version(pair[0]).unwrap() < version(pair[1]).unwrap());
        }
        for bad in [
            "1.2",
            "v1.2.3",
            "1.2.03",
            "+1.2.3",
            "1.2.3-rc",
            "1.2.3-dev.1",
            "1.2.3-rc.1/..",
            "1.2.3+4",
            "1.2.3.4",
        ] {
            assert!(version(bad).is_none(), "{bad}");
        }
    }
}
