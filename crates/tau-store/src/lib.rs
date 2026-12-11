//! τ store (D12): one session per directory, holding an append-only record
//! log (`log`) and the scratchpad file (`scratchpad`). The only crate that
//! touches the filesystem.
//!
//! Images (D30) are kept once each in `images/<sha256>`, written before the
//! first record (or scratchpad, D31) that names them; the log holds only their reference.
//!
//! Both files start with an 8-byte magic and a little-endian `u32` version: the oldest that
//! reads every record the file holds (`BASE`; `USER_IMAGES` once a user image is held, D31;
//! `REFERENCE` once a cursor's reference is set, D39 §1; `VERSION` once a `Config` is unset,
//! D39 §2). Old files stay as they are until a newer record is appended.
//! A record on disk is its payload's length (`u32` LE), a CRC-32 of the
//! length and the payload (`u32` LE), then the payload: the `Record` (or, in
//! the scratchpad file, the `Scratchpad`) as JSON.

pub mod calibration;

use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use serde::Serialize;
use serde::de::DeserializeOwned;
use tau_core::tree::{Body, Image, Record, Scratchpad, Session, is_sha256_hex, sha256_hex};

mod lease;

const LOG: &str = "log";
const PAD: &str = "scratchpad";
const IMAGES: &str = "images";
const LOG_MAGIC: [u8; 8] = *b"tau-log\0";
const PAD_MAGIC: [u8; 8] = *b"tau-pad\0";
/// The newest file version this build writes. 5 (D39 §2): a `Config` node may be unset (its
/// `data` is `null`), as every new session's root is. A file is written as the oldest version
/// that reads every record it holds: `BASE` until it holds a record only a newer version reads,
/// then that version, so an older build still opens a session that never held what it cannot
/// read, and refuses one that did by name.
pub const VERSION: u32 = 5;
/// 4 (D39 §1): the log may hold a `Reference` record (a cursor's reference).
pub const REFERENCE: u32 = 4;
/// 3 (D31): a `User` node, or a scratchpad's input, may carry images. A scratchpad file is never
/// newer than this: it holds no record.
pub const USER_IMAGES: u32 = 3;
/// The version of a file that holds no record newer: 2 (D30), where a `Results` outcome may
/// carry images.
pub const BASE: u32 = 2;
/// The oldest version this build reads. A v1 file is a v2 file without images.
pub const OLDEST: u32 = 1;
/// Magic plus version.
pub const HEADER: usize = 12;

/// What `Store::take` found through the last `Sync`: its end in `pending`, the newest pad, and
/// the file version the records need.
type Taken = (usize, Option<Scratchpad>, u32);

#[derive(Debug)]
pub enum Error {
    Io(io::Error),
    /// Another store holds the session's lease.
    Leased,
    /// `create` where a session already is.
    Exists,
    /// Not a τ log or scratchpad file (bad magic), or a log with no `Sync`.
    NotASession(PathBuf),
    /// A file of a version this build does not read.
    Version(u32),
    /// A scratchpad file that fails its checksum or decode. The file is
    /// replaced by rename, so this is damage, never a crash.
    Corrupt(PathBuf),
    /// A log record whose bytes are intact (length and checksum agree) but
    /// do not decode: a format change, a bug, or damage that kept the
    /// checksum. Never a crash, so never cut. `record` counts from 0.
    Undecodable {
        path: PathBuf,
        record: usize,
        offset: usize,
        /// The decoder's reason.
        reason: String,
    },
    /// The log's records do not replay (`tree::Error::BadRecord`).
    Core(tau_core::tree::Error),
    /// A record whose encoding is 4 GiB or more, which the format's `u32`
    /// length cannot hold. Nothing of the failing `save` reached the log.
    TooLarge(usize),
    /// An image a record names without its bytes, or that a read asks for,
    /// that the session's image directory does not hold (or holds damaged:
    /// its hash is not its name). The `sha256`.
    MissingImage(String),
}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Self::Io(e)
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(e) => write!(f, "{e}"),
            Self::Leased => f.write_str("another store holds this session's lease"),
            Self::Exists => f.write_str("a session already exists here"),
            Self::NotASession(p) => write!(f, "not a τ session file: {}", p.display()),
            Self::Version(v) => write!(
                f,
                "session file version {v}; this build reads {OLDEST} to {VERSION}"
            ),
            Self::Corrupt(p) => write!(f, "damaged scratchpad file: {}", p.display()),
            Self::Undecodable {
                path,
                record,
                offset,
                reason,
            } => write!(
                f,
                "record {record} (byte {offset}) of {} is intact but does not decode: {reason}",
                path.display()
            ),
            Self::Core(e) => write!(f, "the log does not replay: {e:?}"),
            Self::TooLarge(n) => {
                write!(f, "a record of {n} bytes does not fit the log's u32 length")
            }
            Self::MissingImage(sha) => {
                write!(
                    f,
                    "the session has no image {sha} (in its images directory)"
                )
            }
        }
    }
}

impl std::error::Error for Error {}

/// One open session on disk. Holds the lease (an exclusive `flock` on the
/// log) while it lives; only the holder writes. A failed `save` consumes it:
/// what reached the log is unknown, so the session is reopened from disk, as
/// after a crash.
#[derive(Debug)]
pub struct Store {
    dir: PathBuf,
    log: File,
    /// Encoded records since the last `Sync`, not yet written.
    pending: Vec<u8>,
    /// Bytes cut from the log's tail by `open`: a torn or unsynced tail. Kept
    /// in the session directory as `dropped-<offset>`.
    pub dropped: u64,
    /// The log header's version. An older one is rewritten just before this store first appends
    /// to the log (to `BASE`, D30), or first appends a record only a newer version holds (to
    /// `USER_IMAGES`, D31, `REFERENCE` or `VERSION`, D39); never on open alone.
    version: u32,
}

#[cfg(windows)]
impl Drop for Store {
    fn drop(&mut self) {
        lease::release(&self.log);
    }
}

impl Store {
    /// A new session in `dir` (created if missing), holding `session`'s
    /// records so far, synced.
    ///
    /// # Errors
    ///
    /// `Exists` if `dir` already holds a log; `Leased` if another store holds
    /// the new log's lease; `Io`; whatever `save` returns.
    pub fn create(dir: &Path, session: &mut Session) -> Result<Self, Error> {
        fs::create_dir_all(dir)?;
        // Written whole under a private name, then linked into place: a crash
        // never leaves a log without its first `Sync`, and the link refuses
        // to replace one. The lease is on the file, so it holds through the link.
        let tmp = dir.join(format!("{LOG}.new-{}", std::process::id()));
        let log = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(&tmp)?;
        lease(&log)?;
        let version = session.outbox.iter().map(needs).max().unwrap_or(BASE);
        let store = Self {
            dir: dir.into(),
            log,
            pending: header(LOG_MAGIC, version),
            dropped: 0,
            version,
        };
        session.sync();
        let store = store.save(session)?;
        let linked = fs::hard_link(&tmp, dir.join(LOG));
        fs::remove_file(&tmp)?;
        match linked {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => return Err(Error::Exists),
            r => r?,
        }
        sync_dir(dir)?;
        Ok(store)
    }

    /// Takes the lease and loads the session (I7): the log's records up to
    /// its last `Sync`, and the scratchpad file. Anything after that `Sync`
    /// (a torn tail, records never synced, damage) is cut and kept aside.
    ///
    /// # Errors
    ///
    /// `Leased` if another store holds the lease; `NotASession` for bad magic
    /// or a log with no `Sync`; `Version`; `Corrupt` for a damaged scratchpad
    /// file; `Undecodable` for an intact log record that does not decode; `Core` for records that do not replay; `Io`.
    pub fn open(dir: &Path) -> Result<(Self, Session), Error> {
        let path = dir.join(LOG);
        let mut log = open_log(&path)?;
        lease(&log)?;
        let mut bytes = vec![];
        log.read_to_end(&mut bytes)?;
        let version = check_header(&bytes, LOG_MAGIC, &path)?;
        let (records, kept) = scan(&bytes[HEADER..], &path)?;
        if records.is_empty() {
            return Err(Error::NotASession(path));
        }
        let end = HEADER + kept;
        cut_tail(dir, &log, &bytes, end)?;
        let pad = read_pad(&dir.join(PAD))?;
        let session = tau_core::tree::load(records, pad).map_err(Error::Core)?;
        let store = Self {
            dir: dir.into(),
            log,
            pending: vec![],
            dropped: (bytes.len() - end) as u64,
            version,
        };
        Ok((store, session))
    }

    /// The session in `dir` as a copy in memory, as of the last `Sync` written, without its
    /// lease: nothing is cut, kept aside or written, so a session another store holds can be
    /// read. The scratchpad file is read first and then the log; the holder syncs the log
    /// before it replaces the scratchpad (D12), so the log read is at least as new as the pad
    /// and replay drops whatever the newer log delivered, as `open` does. A record being
    /// appended ends the scan, as a torn tail does on open.
    ///
    /// # Errors
    ///
    /// As `open`, except `Leased`, and nothing is cut.
    pub fn read(dir: &Path) -> Result<Session, Error> {
        let path = dir.join(LOG);
        let pad = read_pad(&dir.join(PAD))?;
        let bytes = fs::read(&path)?;
        check_header(&bytes, LOG_MAGIC, &path)?;
        let (records, _) = scan(&bytes[HEADER..], &path)?;
        if records.is_empty() {
            return Err(Error::NotASession(path));
        }
        tau_core::tree::load(records, pad).map_err(Error::Core)
    }

    /// The text of the first `User` node in the session in `dir`, reading the log from its
    /// start only as far as that node, without the lease. `None` if the log, up to its first
    /// torn record, has none. Nothing is cut or written.
    ///
    /// # Errors
    ///
    /// `NotASession` for bad magic; `Version`; `Undecodable` for an intact record that does
    /// not decode; `Io`.
    pub fn first_user(dir: &Path) -> Result<Option<String>, Error> {
        let path = dir.join(LOG);
        let file = File::open(&path)?;
        let size = usize::try_from(file.metadata()?.len()).unwrap_or(usize::MAX);
        let mut log = io::BufReader::new(file);
        let mut magic = [0; HEADER];
        if log.read_exact(&mut magic).is_err() {
            return Err(Error::NotASession(path));
        }
        check_header(&magic, LOG_MAGIC, &path)?;
        let mut at = HEADER;
        for record in 0.. {
            let mut head = [0; 8];
            if log.read_exact(&mut head).is_err() {
                break;
            }
            let [a, b, c, d, ..] = head;
            let len = u32::from_le_bytes([a, b, c, d]) as usize;
            if at.saturating_add(8).saturating_add(len) > size {
                break; // a record longer than the file is torn
            }
            let mut whole = head.to_vec();
            whole.resize(8 + len, 0);
            if log.read_exact(&mut whole[8..]).is_err() {
                break;
            }
            match decode::<Record>(&whole, 0) {
                Decoded::Record(Record::Write { node, .. }, _) => {
                    if let Body::User { text, .. } = node.body {
                        return Ok(Some(node.typed.unwrap_or(text)));
                    }
                }
                Decoded::Record(..) => {}
                Decoded::Torn => break,
                Decoded::Undecodable(reason) => {
                    return Err(Error::Undecodable {
                        path,
                        record,
                        offset: at,
                        reason,
                    });
                }
            }
            at += whole.len();
        }
        Ok(None)
    }

    /// Takes `session`'s queued records. Everything up to the last queued
    /// `Sync` is written with one log sync, then the scratchpad file is
    /// rewritten from the newest pad those `Sync`s carry, if any (D12): one
    /// sync per call, however many `Sync`s it covers. Records after the last
    /// `Sync` stay buffered. Returns the store to save with next.
    ///
    /// # Errors
    ///
    /// `Io`. The store is gone (its lease released): open the session again,
    /// which cuts anything after the log's last good `Sync`.
    pub fn save(mut self, session: &mut Session) -> Result<Self, Error> {
        let _span = tracing::info_span!("store.save").entered();
        let Some((end, pad, version)) = self.take(session)? else {
            return Ok(self);
        };
        self.mark_version(version)?;
        {
            let _span = tracing::info_span!("store.append", bytes = end).entered();
            // Windows: the log is open for writing, not appending (see `open_log`).
            #[cfg(windows)]
            io::Seek::seek(&mut self.log, io::SeekFrom::End(0))?;
            self.log.write_all(&self.pending[..end])?;
        }
        {
            let _span = tracing::info_span!("store.fsync_log").entered();
            self.log.sync_data()?;
        }
        self.pending.drain(..end);
        if let Some(pad) = pad {
            self.write_pad(&pad)?;
        }
        Ok(self)
    }

    /// Encode `session`'s queued records into `pending`, writing the images they name (and the
    /// images of the newest pad, D31) first. Through the last `Sync`: its end in `pending`, the
    /// newest pad, and the file version the records up to it need; `None` with no `Sync`.
    fn take(&mut self, session: &mut Session) -> Result<Option<Taken>, Error> {
        let mut through: Option<Taken> = None;
        let mut wrote_images = false;
        let mut version = BASE;
        for r in session.outbox.drain(..) {
            let Record::Sync { pad } = r else {
                if let Record::Write { node, .. } = &r {
                    wrote_images |= self.keep_images(node.body.images())?;
                }
                version = version.max(needs(&r));
                encode(&r, &mut self.pending)?;
                continue;
            };
            encode(&Record::Sync { pad: None }, &mut self.pending)?;
            let newest = pad.or(through.and_then(|(_, p, _)| p));
            through = Some((self.pending.len(), newest, version));
        }
        // A pad's images are on disk before the pad that names them (D31).
        if let Some((_, Some(pad), _)) = &through {
            wrote_images |= self.keep_images(pad.items.iter().flat_map(|i| i.data.images()))?;
        }
        if wrote_images {
            sync_dir(&self.dir.join(IMAGES))?;
            sync_dir(&self.dir)?;
        }
        Ok(through)
    }

    /// Before an append that needs `version` (at least `BASE`): from there the log may hold what
    /// an older build cannot decode, so its header says so first and that build refuses it by
    /// name (D30, D31, D39).
    fn mark_version(&mut self, version: u32) -> Result<(), Error> {
        if self.version < version {
            upgrade_header(&self.log, &self.dir.join(LOG), version)?;
            self.version = version;
        }
        Ok(())
    }

    /// The session's directory.
    #[must_use]
    pub fn dir(&self) -> &Path {
        &self.dir
    }

    /// Write each of `images` that carries bytes and is not yet kept, or is kept damaged (a
    /// file whose bytes do not hash to its name is replaced); refuse one that carries none and
    /// is not kept, and bytes that do not hash to their name. Whether a file was written (its
    /// directory then needs a sync).
    fn keep_images<'a>(&self, images: impl Iterator<Item = &'a Image>) -> Result<bool, Error> {
        let mut wrote = false;
        for image in images {
            let missing = || Error::MissingImage(image.sha256.clone());
            let path = image_path(&self.dir, &image.sha256).ok_or_else(missing)?;
            let Some(data) = &image.data else {
                if path.is_file() {
                    continue;
                }
                return Err(missing());
            };
            if sha256_hex(data) != image.sha256 {
                return Err(missing());
            }
            if fs::read(&path).is_ok_and(|kept| sha256_hex(&kept) == image.sha256) {
                continue;
            }
            let _span = tracing::info_span!("store.write_image", bytes = data.len()).entered();
            let dir = self.dir.join(IMAGES);
            fs::create_dir_all(&dir)?;
            let tmp = dir.join(format!("{}.new", image.sha256));
            let mut f = File::create(&tmp)?;
            f.write_all(data)?;
            f.sync_data()?;
            fs::rename(&tmp, &path)?;
            wrote = true;
        }
        Ok(wrote)
    }

    fn write_pad(&self, pad: &Scratchpad) -> Result<(), Error> {
        let _span = tracing::info_span!("store.write_pad").entered();
        let tmp = self.dir.join(format!("{PAD}.new"));
        let newer = pad.items.iter().any(|i| !i.data.images().is_empty());
        let mut bytes = header(PAD_MAGIC, if newer { USER_IMAGES } else { BASE });
        encode(pad, &mut bytes)?;
        let mut f = File::create(&tmp)?;
        f.write_all(&bytes)?;
        {
            let _span = tracing::info_span!("store.fsync_pad").entered();
            f.sync_data()?;
        }
        fs::rename(&tmp, self.dir.join(PAD))?;
        let _span = tracing::info_span!("store.fsync_dir").entered();
        sync_dir(&self.dir)
    }
}

/// Keeps `bytes[end..]` aside as `dropped-<end>`, then cuts the log to `end`.
fn cut_tail(dir: &Path, log: &File, bytes: &[u8], end: usize) -> Result<(), Error> {
    if end < bytes.len() {
        let aside = dir.join(format!("dropped-{end}"));
        let mut kept = File::create(&aside)?;
        kept.write_all(&bytes[end..])?;
        // Through the handle that wrote it: Windows syncs only a handle open for writing.
        kept.sync_all()?;
        log.set_len(end as u64)?;
        log.sync_all()?;
    }
    Ok(())
}

/// Where the session in `dir` keeps the image named `sha256`; `None` for a name that is not 64
/// lowercase hex digits, which names no file (a decode refuses one already; this holds anyway).
fn image_path(dir: &Path, sha256: &str) -> Option<PathBuf> {
    is_sha256_hex(sha256).then(|| dir.join(IMAGES).join(sha256))
}

/// Whether the session in `dir` keeps the image named `sha256`.
#[must_use]
pub fn has_image(dir: &Path, sha256: &str) -> bool {
    image_path(dir, sha256).is_some_and(|p| p.is_file())
}

/// The bytes of `image` from the session in `dir`, checked against its hash.
///
/// # Errors
///
/// `MissingImage` when the file is absent or its bytes do not hash to its name; `Io`.
pub fn read_image(dir: &Path, image: &Image) -> Result<Arc<[u8]>, Error> {
    let missing = || Error::MissingImage(image.sha256.clone());
    let data = match fs::read(image_path(dir, &image.sha256).ok_or_else(missing)?) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            return Err(Error::MissingImage(image.sha256.clone()));
        }
        r => r?,
    };
    if sha256_hex(&data) != image.sha256 {
        return Err(Error::MissingImage(image.sha256.clone()));
    }
    Ok(data.into())
}

/// Give every image of the `Write` records in `records` that carries no bytes the bytes the
/// session in `from` keeps for it (a fork's copy of a walk, before it is stored elsewhere).
///
/// # Errors
///
/// As `read_image`.
pub fn fill_images(records: &mut [Record], from: &Path) -> Result<(), Error> {
    for r in records {
        if let Record::Write { node, .. } = r {
            for image in node.body.images_mut() {
                if image.data.is_none() {
                    image.data = Some(read_image(from, image)?);
                }
            }
        }
    }
    Ok(())
}

/// Rewrite a log's header to `version`, before the first append that needs it, so an older
/// build refuses it by name instead of failing on a record it cannot decode.
/// Unix: through a handle of its own, since the log's is open for appending and a positioned
/// write to it would append.
#[cfg(unix)]
fn upgrade_header(_log: &File, path: &Path, version: u32) -> Result<(), Error> {
    use std::os::unix::fs::FileExt;
    let f = OpenOptions::new().write(true).open(path)?;
    f.write_all_at(&version.to_le_bytes(), 8)?;
    f.sync_all()?;
    Ok(())
}

/// Windows: through the log's own handle, which holds the lease and is open for writing.
#[cfg(windows)]
fn upgrade_header(log: &File, _path: &Path, version: u32) -> Result<(), Error> {
    use std::os::windows::fs::FileExt;
    let mut at = 0;
    let bytes = version.to_le_bytes();
    while at < bytes.len() {
        at += log.seek_write(&bytes[at..], 8 + at as u64)?;
    }
    log.sync_all()?;
    Ok(())
}

fn lease(f: &File) -> Result<(), Error> {
    match lease::try_lease(f)? {
        lease::Taken::Yes => Ok(()),
        lease::Taken::Held => Err(Error::Leased),
    }
}

/// Whether a store holds the lease of the session in `dir`, this process's included. The
/// lease is taken and let go at once, so a session that is free stays free. A directory
/// with no log is not leased.
///
/// # Errors
///
/// `Io`, other than the log being absent.
pub fn is_leased(dir: &Path) -> Result<bool, Error> {
    let log = match File::open(dir.join(LOG)) {
        Ok(log) => log,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e.into()),
    };
    Ok(match lease::try_lease(&log)? {
        lease::Taken::Held => true,
        lease::Taken::Yes => {
            lease::release(&log);
            false
        }
    })
}

/// The log of an existing session, to read, cut a torn tail from, and append to. Windows
/// opens an appending file without the right to change its length, so there the log is
/// open for writing and every append seeks to the end first.
fn open_log(path: &Path) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    options.append(true);
    #[cfg(windows)]
    options.write(true);
    options.open(path)
}

/// Make a rename or a new name in `dir` durable. Windows cannot open a directory as a
/// file to sync it; NTFS journals the change itself.
#[cfg(unix)]
fn sync_dir(dir: &Path) -> Result<(), Error> {
    File::open(dir)?.sync_all()?;
    Ok(())
}

#[cfg(windows)]
#[allow(clippy::unnecessary_wraps)] // the Unix one fails
fn sync_dir(_dir: &Path) -> Result<(), Error> {
    Ok(())
}

fn header(magic: [u8; 8], version: u32) -> Vec<u8> {
    let mut h = magic.to_vec();
    h.extend_from_slice(&version.to_le_bytes());
    h
}

/// The file version a record needs: `VERSION` for an unset `Config` node (D39 §2), `REFERENCE`
/// for a `Reference` (D39 §1), `USER_IMAGES` for a `User` node with images (D31), else `BASE`.
fn needs(record: &Record) -> u32 {
    match record {
        Record::Write { node, .. } if matches!(&node.body, Body::Config(c) if c.is_unset()) => {
            VERSION
        }
        Record::Reference { .. } => REFERENCE,
        Record::Write { node, .. } if matches!(&node.body, Body::User { images, .. } if !images.is_empty()) => {
            USER_IMAGES
        }
        _ => BASE,
    }
}

/// The file's version, if it is one this build reads.
fn check_header(bytes: &[u8], magic: [u8; 8], path: &Path) -> Result<u32, Error> {
    if bytes.len() < HEADER || bytes[..8] != magic {
        return Err(Error::NotASession(path.into()));
    }
    let version = u32::from_le_bytes(bytes[8..HEADER].try_into().unwrap());
    if !(OLDEST..=VERSION).contains(&version) {
        return Err(Error::Version(version));
    }
    Ok(version)
}

fn checksum(len: &[u8], payload: &[u8]) -> u32 {
    let mut h = crc32fast::Hasher::new();
    h.update(len);
    h.update(payload);
    h.finalize()
}

/// A payload length as the log stores it, or `TooLarge`.
fn record_len(len: usize) -> Result<u32, Error> {
    u32::try_from(len).map_err(|_| Error::TooLarge(len))
}

fn encode(value: &impl Serialize, out: &mut Vec<u8>) -> Result<(), Error> {
    let payload = serde_json::to_vec(value).expect("core types serialize");
    let len = record_len(payload.len())?.to_le_bytes();
    out.extend_from_slice(&len);
    out.extend_from_slice(&checksum(&len, &payload).to_le_bytes());
    out.extend_from_slice(&payload);
    Ok(())
}

/// What `decode` found at a position.
enum Decoded<T> {
    /// A whole record and where the next one starts.
    Record(T, usize),
    /// Cut short or failing its checksum: a torn tail, or damage.
    Torn,
    /// Length and checksum agree, so the bytes are as written, but they do
    /// not decode.
    Undecodable(String),
}

fn decode<T: DeserializeOwned>(bytes: &[u8], at: usize) -> Decoded<T> {
    let Some(head) = at.checked_add(8).and_then(|e| bytes.get(at..e)) else {
        return Decoded::Torn;
    };
    let len = u32::from_le_bytes(head[..4].try_into().unwrap()) as usize;
    let crc = u32::from_le_bytes(head[4..].try_into().unwrap());
    let Some(end) = (at + 8).checked_add(len) else {
        return Decoded::Torn;
    };
    let Some(payload) = bytes.get(at + 8..end) else {
        return Decoded::Torn;
    };
    if checksum(&head[..4], payload) != crc {
        return Decoded::Torn;
    }
    match serde_json::from_slice(payload) {
        Ok(v) => Decoded::Record(v, end),
        Err(e) => Decoded::Undecodable(e.to_string()),
    }
}

/// The records up to the last `Sync` before the first torn record, and the
/// bytes they span. A record that is whole but does not decode is an error,
/// wherever it is: only a short or checksum-failing record ends the scan.
fn scan(bytes: &[u8], path: &Path) -> Result<(Vec<Record>, usize), Error> {
    let (mut records, mut batch) = (vec![], vec![]);
    let (mut at, mut kept) = (0, 0);
    for n in 0.. {
        match decode::<Record>(bytes, at) {
            Decoded::Record(r, next) => {
                let sync = matches!(r, Record::Sync { .. });
                batch.push(r);
                at = next;
                if sync {
                    records.append(&mut batch);
                    kept = at;
                }
            }
            Decoded::Torn => break,
            Decoded::Undecodable(reason) => {
                return Err(Error::Undecodable {
                    path: path.into(),
                    record: n,
                    offset: HEADER + at,
                    reason,
                });
            }
        }
    }
    Ok((records, kept))
}

fn read_pad(path: &Path) -> Result<Scratchpad, Error> {
    let bytes = match fs::read(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Scratchpad::default()),
        r => r?,
    };
    check_header(&bytes, PAD_MAGIC, path)?;
    let body = &bytes[HEADER..];
    match decode(body, 0) {
        Decoded::Record(pad, end) if end == body.len() => Ok(pad),
        _ => Err(Error::Corrupt(path.into())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_record_of_4_gib_is_refused() {
        assert_eq!(record_len(u32::MAX as usize).unwrap(), u32::MAX);
        let too_big = u32::MAX as usize + 1;
        assert!(matches!(record_len(too_big), Err(Error::TooLarge(n)) if n == too_big));
    }
}
