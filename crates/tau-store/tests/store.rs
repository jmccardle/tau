//! The store (D12): a session on disk reloads as the state at its last
//! `Sync` (I7), through torn tails, garbage, and a held lease.

use std::fs;
use std::path::Path;

use proptest::prelude::*;
use tau_core::machine::Machine;
use tau_core::step::{Answer, Draft, Hook, Job, SampleEnd};
use tau_core::tree::{Author, Body, Config, Error as CoreError, ItemData, Part, Session, Stop};
use tau_store::{BASE, Error, HEADER, REFERENCE, Store, USER_IMAGES, VERSION};

/// Input, then auto-step on: what a frontend does to send.
fn send(m: &mut Machine, cursor: u64, by: Author, text: &str) -> u64 {
    let item = m.input(cursor, by, text, vec![]).unwrap();
    m.set_auto(cursor, true).unwrap();
    item
}

/// `s` as a load gives it back: nothing queued, every cursor at rest with
/// auto-step off, no in-memory counts or notices.
fn as_loaded(s: &Session) -> Session {
    let mut s = s.clone();
    tau_core::tree::reconcile(&mut s);
    s.outbox.clear();
    s.changes.clear();
    s.notices.clear();
    s
}

fn dir() -> tempfile::TempDir {
    tempfile::tempdir().unwrap()
}

#[derive(Clone, Debug)]
enum Op {
    Open(usize),
    User(usize),
    Reply(usize, bool),
    Go(usize, usize),
    Label(usize, usize),
    /// Set a cursor's reference to a node, or clear it with `None`.
    Refer(usize, Option<usize>),
    Input(usize, usize),
    Deliver(usize),
    Close(usize),
    Sync,
}

/// Who wrote an input: a frontend, an extension, or any other author (core records them all).
fn author(k: usize) -> Author {
    match k % 4 {
        0 => Author::Frontend("t".into()),
        1 => Author::Extension("ext".into()),
        2 => Author::Tools,
        _ => Author::Core,
    }
}

fn op() -> impl Strategy<Value = Op> {
    let n = 0..64usize;
    prop_oneof![
        n.clone().prop_map(Op::Open),
        n.clone().prop_map(Op::User),
        (n.clone(), any::<bool>()).prop_map(|(c, m)| Op::Reply(c, m)),
        (n.clone(), n.clone()).prop_map(|(c, t)| Op::Go(c, t)),
        (0..3usize, n.clone()).prop_map(|(l, c)| Op::Label(l, c)),
        (n.clone(), prop::option::of(n.clone())).prop_map(|(c, t)| Op::Refer(c, t)),
        (n.clone(), 0..4usize).prop_map(|(c, a)| Op::Input(c, a)),
        n.clone().prop_map(Op::Deliver),
        n.clone().prop_map(Op::Close),
        Just(Op::Sync),
    ]
}

fn count(f: impl Fn(u64) -> bool) -> u64 {
    (0..u64::MAX).take_while(|i| f(*i)).count() as u64
}

fn apply(s: &mut Session, op: &Op) {
    // Ids are dense, so a closed cursor still counts; only open ones are named.
    let open: Vec<u64> = (0..count(|c| s.at(c) != Err(CoreError::NoSuchCursor(c))))
        .filter(|c| s.at(*c).is_ok())
        .collect();
    let nn = count(|n| s.tree.node(n).is_ok());
    if open.is_empty() && !matches!(*op, Op::Open(_) | Op::Sync) {
        return; // every cursor is closed
    }
    let cursor = move |i: usize| open[i % open.len()];
    let node = move |i: usize| i as u64 % nn;
    let by = Author::Core;
    match *op {
        Op::Open(t) => drop(s.open(node(t), by, 0).unwrap()),
        Op::User(i) => drop(s.write(cursor(i), Body::user("u"), vec![], by, 0).unwrap()),
        Op::Reply(i, with_meta) => {
            let body = Body::Assistant {
                parts: vec![Part::text("r")],
                stop: Stop::End,
                finish_reason: Some("stop".into()),
                meta: with_meta.then(|| r#"{"id":"r1","usage":{"total_tokens":3}}"#.into()),
            };
            s.write(cursor(i), body, vec![], Author::Provider, 0)
                .unwrap();
        }
        Op::Go(i, t) => s.move_to(cursor(i), node(t), by, 0).unwrap(),
        Op::Label(l, i) => s.set_label(&format!("l{l}"), cursor(i)).unwrap(),
        Op::Refer(i, t) => s.set_reference(cursor(i), t.map(node)).unwrap(),
        Op::Input(i, a) => {
            let data = ItemData::Input {
                images: vec![],
                by: author(a),
                text: "in".into(),
            };
            s.add_item(cursor(i), data);
        }
        Op::Deliver(i) => {
            let first = s.items(cursor(i)).next().map(|it| it.id);
            if let Some(item) = first {
                s.write(cursor(i), Body::user("in"), vec![item], by, 0)
                    .unwrap();
            }
        }
        Op::Close(i) => s.close(cursor(i)).unwrap(),
        Op::Sync => s.sync(),
    }
}

/// What is on disk after each save that wrote: the log's length, the
/// scratchpad file's bytes, and the state then.
type Synced = (u64, Option<Vec<u8>>, Session);

fn disk(path: &Path, s: &Session) -> Synced {
    let log = fs::metadata(path.join("log")).unwrap().len();
    (log, fs::read(path.join("scratchpad")).ok(), as_loaded(s))
}

/// A crash with the log cut at `len` (plus `garbage`) and the scratchpad file
/// as the last save that finished before `len` left it.
fn crash_at(log: &[u8], len: usize, garbage: &[u8], pad: Option<&Vec<u8>>) -> tempfile::TempDir {
    let d = dir();
    let mut bytes = log[..len].to_vec();
    bytes.extend_from_slice(garbage);
    fs::write(d.path().join("log"), bytes).unwrap();
    if let Some(pad) = pad {
        fs::write(d.path().join("scratchpad"), pad).unwrap();
    }
    d
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(64))]

    /// I7 through the store: a log cut anywhere, with anything after the cut,
    /// opens as the state at the last `Sync` wholly before the cut.
    #[test]
    fn a_torn_tail_opens_as_the_last_sync_before_it(
        ops in prop::collection::vec(op(), 0..60),
        cut in any::<prop::sample::Index>(),
        garbage in prop::collection::vec(any::<u8>(), 0..40),
    ) {
        let d = dir();
        let (mut s, _) = Session::create(None, "sys", 0);
        let mut store = Store::create(d.path(), &mut s).unwrap();
        let mut synced = vec![disk(d.path(), &s)];
        for op in &ops {
            apply(&mut s, op);
            store = store.save(&mut s).unwrap();
            let now = disk(d.path(), &s);
            if now.0 != synced.last().unwrap().0 {
                synced.push(now);
            }
        }
        drop(store);
        let log = fs::read(d.path().join("log")).unwrap();
        let first = usize::try_from(synced[0].0).unwrap();
        let len = first + cut.index(log.len() - first + 1);
        // Garbage that starts with the bytes the cut took puts them back: the log is intact
        // up to where the two differ.
        let kept = len + garbage.iter().zip(&log[len..]).take_while(|(g, l)| g == l).count();
        let k = synced.iter().rposition(|(l, ..)| *l <= kept as u64).unwrap();
        let (_, pad, want) = &synced[k];
        let crashed = crash_at(&log, len, &garbage, pad.as_ref());
        let (store, loaded) = Store::open(crashed.path()).unwrap();
        prop_assert_eq!(&loaded, want);
        // Reopening cuts nothing more: the cut was made durable.
        drop(store);
        let (mut store, mut again) = Store::open(crashed.path()).unwrap();
        prop_assert_eq!(store.dropped, 0);
        prop_assert_eq!(&again, want);
        // The session goes on from the cut, and that reloads too.
        again.append(0, Author::Core, Body::user("after"), vec![], 0).unwrap();
        again.sync();
        store = store.save(&mut again).unwrap();
        drop(store);
        let (_, after) = Store::open(crashed.path()).unwrap();
        prop_assert_eq!(after, as_loaded(&again));
    }
}

#[test]
fn a_session_reopens_as_it_was_synced() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    s.set_label("main", c).unwrap();
    let data = ItemData::Input {
        images: vec![],
        by: Author::Frontend("term".into()),
        text: "pending".into(),
    };
    s.add_item(c, data);
    s.sync();
    store = store.save(&mut s).unwrap();
    s.write(c, Body::user("never synced"), vec![], Author::Core, 0)
        .unwrap();
    store = store.save(&mut s).unwrap();
    drop(store);
    let (store, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(store.dropped, 0, "unsynced records were never written");
    assert_eq!(loaded.label("main"), Ok(c));
    assert_eq!(loaded.items(c).count(), 1);
    assert!(matches!(
        loaded.tree.node(loaded.at(c).unwrap()).unwrap().body,
        Body::System(_)
    ));
}

#[test]
fn one_save_over_many_syncs_reopens_as_the_last() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    let input = |text: &str| ItemData::Input {
        images: vec![],
        by: Author::Frontend("term".into()),
        text: text.into(),
    };
    let first = s.add_item(c, input("first"));
    s.sync();
    s.write(c, Body::user("first"), vec![first], Author::Core, 0)
        .unwrap();
    s.sync();
    s.add_item(c, input("second"));
    s.sync();
    // The last `Sync` carries no pad: the newest is the one before it.
    s.write(c, Body::user("plain"), vec![], Author::Core, 0)
        .unwrap();
    s.sync();
    store = store.save(&mut s).unwrap();
    drop(store);
    let (store, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(store.dropped, 0);
    assert_eq!(loaded, as_loaded(&s));
    let texts: Vec<_> = loaded.items(c).map(|i| i.data.clone()).collect();
    assert_eq!(texts, vec![input("second")]);
}

#[test]
fn the_log_never_holds_items() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let store = Store::create(d.path(), &mut s).unwrap();
    let data = ItemData::Input {
        images: vec![],
        by: Author::Frontend("term".into()),
        text: "in the scratchpad only".into(),
    };
    s.add_item(c, data);
    s.sync();
    let _store = store.save(&mut s).unwrap();
    let log = fs::read(d.path().join("log")).unwrap();
    let pad = fs::read(d.path().join("scratchpad")).unwrap();
    let has = |b: &[u8]| b.windows(6).any(|w| w == b"scratc");
    assert!(!has(&log));
    assert!(has(&pad));
}

#[test]
fn the_lease_admits_one_store() {
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    let store = Store::create(d.path(), &mut s).unwrap();
    assert!(matches!(Store::open(d.path()), Err(Error::Leased)));
    drop(store);
    let (_held, _) = Store::open(d.path()).unwrap();
    assert!(matches!(Store::open(d.path()), Err(Error::Leased)));
}

#[test]
fn create_refuses_an_existing_session() {
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    drop(Store::create(d.path(), &mut s).unwrap());
    let (mut other, _) = Session::create(None, "other", 0);
    assert!(matches!(
        Store::create(d.path(), &mut other),
        Err(Error::Exists)
    ));
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, as_loaded(&s), "the first session is untouched");
    let names: Vec<_> = fs::read_dir(d.path())
        .unwrap()
        .map(|f| f.unwrap().file_name())
        .collect();
    assert_eq!(names, ["log"], "no stray files");
}

#[test]
fn a_cut_tail_is_kept_aside() {
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    drop(Store::create(d.path(), &mut s).unwrap());
    let log = d.path().join("log");
    let len = fs::metadata(&log).unwrap().len();
    let mut bytes = fs::read(&log).unwrap();
    bytes.extend_from_slice(b"torn");
    fs::write(&log, bytes).unwrap();
    let (store, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(store.dropped, 4);
    assert_eq!(loaded, as_loaded(&s));
    assert_eq!(
        fs::read(d.path().join(format!("dropped-{len}"))).unwrap(),
        b"torn"
    );
}

/// A session shaped as one written before D39 §2: its root a `Config` with a value, the
/// `System` under it, a cursor there.
fn configured_root(system: &str) -> (Session, u64) {
    let mut s = Session::default();
    let root = s.append_root(Author::Core, Config::from("{}"), 0);
    let sys = s
        .append(root, Author::Core, Body::System(system.into()), vec![], 0)
        .unwrap();
    let c = s.open(sys, Author::Core, 0).unwrap();
    (s, c)
}

fn version_of(dir: &Path) -> u32 {
    let bytes = fs::read(dir.join("log")).unwrap();
    u32::from_le_bytes(bytes[8..HEADER].try_into().unwrap())
}

#[test]
fn a_log_says_version_4_only_once_it_holds_a_reference() {
    const {
        assert!(
            USER_IMAGES < REFERENCE && REFERENCE < VERSION,
            "a reference needs a newer build than a user image, an unset config a newer still"
        );
    }
    let d = dir();
    let (mut s, c) = configured_root("sys");
    let mut store = Store::create(d.path(), &mut s).unwrap();
    s.set_reference(c, None).unwrap(); // none already: nothing is written
    s.sync();
    store = store.save(&mut s).unwrap();
    assert_eq!(version_of(d.path()), BASE, "an older build still reads it");

    s.set_reference(c, Some(0)).unwrap();
    s.sync();
    drop(store.save(&mut s).unwrap());
    assert_eq!(version_of(d.path()), REFERENCE);
    let (store, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded.reference(c), Ok(Some(0)));
    assert_eq!(loaded, as_loaded(&s));

    // Cleared, the log still holds the record, so it stays at version 4.
    let mut s = loaded;
    s.set_reference(c, None).unwrap();
    s.sync();
    drop(store.save(&mut s).unwrap());
    assert_eq!(version_of(d.path()), REFERENCE);
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded.reference(c), Ok(None));
}

#[test]
fn a_new_sessions_log_is_the_newest_version_and_an_old_one_is_not_rewritten() {
    // A new session's root is an unset `Config` (D39 §2): an older build refuses it by name.
    let d = dir();
    let (mut s, c) = Session::create(Some(Config::from("{}")), "sys", 0);
    assert_eq!(s.tree.config_at(0), Ok(&Config::unset()));
    drop(Store::create(d.path(), &mut s).unwrap());
    assert_eq!(version_of(d.path()), VERSION);
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, as_loaded(&s));
    assert_eq!(
        loaded.tree.config_at(loaded.at(c).unwrap()),
        Ok(&Config::from("{}"))
    );

    // A log written before it (its root a `Config` with a value) loads as it was, and appends
    // and moves leave its version alone.
    let old = dir();
    let (mut s, c) = configured_root("sys");
    let mut store = Store::create(old.path(), &mut s).unwrap();
    s.write(c, Body::user("hi"), vec![], Author::Core, 1)
        .unwrap();
    s.sync();
    store = store.save(&mut s).unwrap();
    drop(store);
    assert_eq!(version_of(old.path()), BASE);
    let (store, mut loaded) = Store::open(old.path()).unwrap();
    assert_eq!(loaded.tree.config_at(0), Ok(&Config::from("{}")));
    loaded
        .write(c, Body::user("again"), vec![], Author::Core, 2)
        .unwrap();
    loaded.sync();
    drop(store.save(&mut loaded).unwrap());
    assert_eq!(version_of(old.path()), BASE);

    // An unset `Config` appended to it raises it to the newest.
    let (store, mut loaded) = Store::open(old.path()).unwrap();
    loaded
        .write(c, Body::Config(Config::unset()), vec![], Author::Core, 3)
        .unwrap();
    loaded.sync();
    drop(store.save(&mut loaded).unwrap());
    assert_eq!(version_of(old.path()), VERSION);
    let (_, again) = Store::open(old.path()).unwrap();
    assert_eq!(again, as_loaded(&loaded));
}

#[test]
fn files_that_are_not_sessions_are_refused() {
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    drop(Store::create(d.path(), &mut s).unwrap());
    let log = d.path().join("log");
    let good = fs::read(&log).unwrap();

    let mut v2 = good.clone();
    v2[8..HEADER].copy_from_slice(&(VERSION + 1).to_le_bytes());
    fs::write(&log, v2).unwrap();
    assert!(matches!(Store::open(d.path()), Err(Error::Version(v)) if v == VERSION + 1));

    fs::write(&log, b"not a log at all").unwrap();
    assert!(matches!(Store::open(d.path()), Err(Error::NotASession(_))));

    fs::write(&log, &good[..HEADER]).unwrap();
    assert!(
        matches!(Store::open(d.path()), Err(Error::NotASession(_))),
        "a log with no Sync"
    );

    fs::write(&log, &good).unwrap();
    fs::write(d.path().join("scratchpad"), b"tau-pad\0\x01\0\0\0junk").unwrap();
    assert!(matches!(Store::open(d.path()), Err(Error::Corrupt(_))));
}

#[test]
fn a_turn_saved_after_every_call_reopens_at_its_reply() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    let mut m = Machine::new(s);
    send(&mut m, c, Author::Frontend("term".into()), "hi");
    store = store.save(&mut m.session).unwrap();
    loop {
        let job = m.next_job(c).unwrap();
        store = store.save(&mut m.session).unwrap();
        let answer = match job {
            Job::Rest => break,
            Job::Sample => sampled(Draft {
                body: Body::Assistant {
                    parts: vec![Part::text("hello")],
                    stop: Stop::End,
                    finish_reason: Some("stop".into()),
                    meta: Some(r#"{"model":"m","usage":{"total_tokens":3}}"#.into()),
                },
                delivers: vec![],
                by: Author::Provider,
            }),
            Job::Hooks { draft, .. } => Answer::Hooks {
                stop: None,
                draft,
                halted_by: None,
            },
            other => panic!("a plain turn has no {other:?}"),
        };
        m.answer(c, answer, 0).unwrap();
        store = store.save(&mut m.session).unwrap();
    }
    assert!(m.session.synced());
    drop(store);
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, as_loaded(&m.session));
    assert!(
        loaded
            .tree
            .walk(loaded.at(c).unwrap())
            .iter()
            .any(|n| matches!(
                &n.body,
                Body::Assistant { meta: Some(m), .. } if m.contains("total_tokens")
            )),
        "the reply's meta came back"
    );
    assert_eq!(loaded.items(c).count(), 0, "the input was delivered");
}

#[test]
fn a_damaged_record_is_cut_not_believed() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    let before = as_loaded(&s);
    s.write(c, Body::user("hello"), vec![], Author::Core, 0)
        .unwrap();
    s.sync();
    store = store.save(&mut s).unwrap();
    drop(store);
    let log = d.path().join("log");
    let mut bytes = fs::read(&log).unwrap();
    let at = bytes.windows(5).position(|w| w == b"hello").unwrap();
    bytes[at] = b'j'; // still valid JSON, now wrong
    fs::write(&log, bytes).unwrap();
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, before);
}

#[test]
fn open_and_add_item_outside_a_step_are_durable_on_return() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    let mut m = Machine::new(s);
    let sys = m.session.at(c).unwrap();
    let tick = ItemData::Extension {
        name: "timer".into(),
        data: "tick".into(),
    };
    m.add_item(c, tick, None).unwrap();
    let other = m
        .open(sys, Author::Extension("ext".into()), 0, None)
        .unwrap();
    store = store.save(&mut m.session).unwrap();
    drop(store); // as a crash: nothing is saved after the calls returned
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert!(loaded.at(other).is_ok(), "the opened cursor is there");
    assert_eq!(loaded.items(c).count(), 1, "the item is there");
}

#[test]
fn load_wakes_a_cursor_with_input_pending_for_its_hooks_only() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    let mut m = Machine::new(s);
    send(&mut m, c, Author::Frontend("term".into()), "hi");
    store = store.save(&mut m.session).unwrap();
    drop(m);
    drop(store); // closed before the step ran
    let (_store, loaded) = Store::open(d.path()).unwrap();
    let mut m = Machine::loaded(loaded);
    assert!(m.busy(c));
    let mut jobs = vec![];
    loop {
        let job = m.next_job(c).unwrap();
        if job == Job::Rest {
            break;
        }
        jobs.push(job);
        m.answer(
            c,
            Answer::Hooks {
                stop: None,
                halted_by: None,
                draft: None,
            },
            1,
        )
        .unwrap();
    }
    let points: Vec<_> = jobs
        .iter()
        .map(|j| match j {
            Job::Hooks { point, .. } => *point,
            other => panic!("only hooks run after a load, got {other:?}"),
        })
        .collect();
    assert_eq!(points, [Hook::PreStep, Hook::PostStep]);
    assert_eq!(m.session.items(c).count(), 1, "the input is still pending");
    assert_eq!(m.session.tree.walk(m.session.at(c).unwrap()).len(), 2);
}

#[test]
fn a_failed_save_consumes_the_store_and_the_session_reopens_as_last_synced() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let store = Store::create(d.path(), &mut s).unwrap();
    let synced = as_loaded(&s);
    // The store cannot create its temporary scratchpad file here.
    let block = d.path().join("scratchpad.new");
    fs::create_dir(&block).unwrap();
    let mut m = Machine::new(s);
    m.input(c, Author::Frontend("term".into()), "hi", vec![])
        .unwrap();
    assert!(matches!(store.save(&mut m.session), Err(Error::Io(_))));
    // The store is gone with its lease, as after a crash: the session opens again.
    fs::remove_dir(&block).unwrap();
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, synced);
}

/// A record as written to disk: length, CRC-32 of both, payload.
fn with_checksum(payload: &[u8]) -> Vec<u8> {
    let len = u32::try_from(payload.len()).unwrap().to_le_bytes();
    let mut crc = crc32fast::Hasher::new();
    crc.update(&len);
    crc.update(payload);
    let mut out = len.to_vec();
    out.extend_from_slice(&crc.finalize().to_le_bytes());
    out.extend_from_slice(payload);
    out
}

/// A session with one synced log; returns the directory and the log's bytes.
fn synced_log() -> (tempfile::TempDir, Vec<u8>) {
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    drop(Store::create(d.path(), &mut s).unwrap());
    let bytes = fs::read(d.path().join("log")).unwrap();
    (d, bytes)
}

#[test]
fn a_torn_final_record_is_still_cut() {
    let (d, good) = synced_log();
    let mut bytes = good.clone();
    let whole = with_checksum(br#"{"Sync":{"pad":null}}"#);
    bytes.extend_from_slice(&whole[..whole.len() - 3]);
    fs::write(d.path().join("log"), bytes).unwrap();
    let (store, _) = Store::open(d.path()).unwrap();
    assert_eq!(store.dropped, whole.len() as u64 - 3);
    assert_eq!(fs::read(d.path().join("log")).unwrap(), good);
}

#[test]
fn an_intact_record_that_does_not_decode_mid_log_is_an_error() {
    let (d, mut bytes) = synced_log();
    let at = bytes.len();
    bytes.extend(with_checksum(b"not json"));
    bytes.extend(with_checksum(br#"{"Sync":{"pad":null}}"#));
    let log = d.path().join("log");
    fs::write(&log, &bytes).unwrap();
    let Err(e @ Error::Undecodable { record, offset, .. }) = Store::open(d.path()) else {
        panic!("expected Undecodable");
    };
    assert!(record >= 1, "after the log's own records");
    assert_eq!(offset, at);
    assert!(e.to_string().contains(log.to_str().unwrap()), "{e}");
    assert_eq!(fs::read(&log).unwrap(), bytes, "the log is not cut");
    assert!(!d.path().join(format!("dropped-{at}")).exists());
}

#[test]
fn an_intact_final_record_that_does_not_decode_is_an_error() {
    let (d, mut bytes) = synced_log();
    bytes.extend(with_checksum(br#"{"NoSuchRecord":1}"#));
    let log = d.path().join("log");
    fs::write(&log, &bytes).unwrap();
    assert!(matches!(
        Store::open(d.path()),
        Err(Error::Undecodable { .. })
    ));
    assert_eq!(fs::read(&log).unwrap(), bytes, "the log is not cut");
}

/// A record line as it was written before `meta` existed: no `meta` key.
#[test]
fn a_record_from_before_meta_loads_with_none() {
    fn on_disk(payload: &str) -> Vec<u8> {
        let len = u32::try_from(payload.len()).unwrap().to_le_bytes();
        let mut crc = crc32fast::Hasher::new();
        crc.update(&len);
        crc.update(payload.as_bytes());
        let mut out = len.to_vec();
        out.extend_from_slice(&crc.finalize().to_le_bytes());
        out.extend_from_slice(payload.as_bytes());
        out
    }
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    drop(Store::create(d.path(), &mut s).unwrap());
    let old = r#"{"Write":{"node":{"id":2,"parent":1,"time":0,"by":"Provider","body":{"Assistant":{"parts":[{"Text":"hi"}],"stop":"End","finish_reason":"stop"}},"delivers":[]},"mv":null}}"#;
    let log = d.path().join("log");
    let mut bytes = fs::read(&log).unwrap();
    bytes.extend(on_disk(old));
    bytes.extend(on_disk(r#"{"Sync":{"pad":null}}"#));
    fs::write(&log, bytes).unwrap();
    let (store, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(store.dropped, 0);
    let node = loaded.tree.node(2).unwrap();
    assert_eq!((node.copied_from, node.derived_from), (None, None));
    assert_eq!(
        loaded.tree.node(2).unwrap().body,
        Body::Assistant {
            parts: vec![Part::text("hi")],
            stop: Stop::End,
            finish_reason: Some("stop".into()),
            meta: None,
        }
    );
}

#[test]
fn provenance_survives_a_reload() {
    use tau_core::tree::Provenance;
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let store = Store::create(d.path(), &mut s).unwrap();
    let a = s
        .write(c, Body::user("a"), vec![], Author::Core, 1)
        .unwrap();
    let copy = s
        .append_from(
            1,
            Author::Core,
            Body::user("a"),
            vec![],
            2,
            Provenance {
                copied_from: Some(a),
                derived_from: Some(1),
            },
        )
        .unwrap();
    s.sync();
    drop(store.save(&mut s).unwrap());
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, as_loaded(&s), "I7");
    let node = loaded.tree.node(copy).unwrap();
    assert_eq!((node.copied_from, node.derived_from), (Some(a), Some(1)));
}

#[test]
fn a_fork_written_to_a_store_reloads_as_it_was() {
    let (mut s, c) = Session::create(None, "sys", 0);
    s.write(c, Body::user("a"), vec![], Author::Core, 3)
        .unwrap();
    let (mut copy, _) = s.fork(2, 9).unwrap();
    let d = dir();
    drop(Store::create(d.path(), &mut copy).unwrap());
    let (_, loaded) = Store::open(d.path()).unwrap();
    assert_eq!(loaded, as_loaded(&copy), "I7 for a fork");
    assert_eq!(loaded.tree.node_count(), 3);
}

/// A holder's session on disk with a user message `text` at cursor 0, and the store.
fn held(d: &Path, text: &str) -> (Session, Store) {
    let (mut s, c) = Session::create(None, "sys", 0);
    let store = Store::create(d, &mut s).unwrap();
    s.write(c, Body::user(text), vec![], Author::Core, 0)
        .unwrap();
    s.sync();
    (s, store)
}

#[test]
fn read_takes_no_lease_and_sees_the_last_sync() {
    let d = dir();
    let (mut s, mut store) = held(d.path(), "first");
    store = store.save(&mut s).unwrap();
    s.write(0, Body::user("unsynced"), vec![], Author::Core, 0)
        .unwrap();
    store = store.save(&mut s).unwrap();
    let copy = Store::read(d.path()).unwrap();
    assert_eq!(
        copy.tree.node_count(),
        3,
        "root, system, the synced message"
    );
    assert!(
        matches!(Store::open(d.path()), Err(Error::Leased)),
        "still held"
    );
    drop(store);
}

#[test]
fn read_cuts_nothing_and_writes_nothing() {
    let d = dir();
    let (mut s, store) = held(d.path(), "first");
    drop(store.save(&mut s).unwrap());
    let log = d.path().join("log");
    let mut bytes = fs::read(&log).unwrap();
    bytes.extend_from_slice(b"a record being appended");
    fs::write(&log, &bytes).unwrap();
    let copy = Store::read(d.path()).unwrap();
    assert_eq!(copy.tree.node_count(), 3, "the torn tail ends the scan");
    assert_eq!(fs::read(&log).unwrap(), bytes, "the log is as it was");
    let files = fs::read_dir(d.path()).unwrap().count();
    assert_eq!(files, 1, "no dropped-* and no other file");
}

#[test]
fn read_with_a_scratchpad_older_than_the_log_drops_what_the_log_delivered() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    let item = s.add_item(
        c,
        ItemData::Input {
            images: vec![],
            by: Author::Core,
            text: "hi".into(),
        },
    );
    s.sync();
    store = store.save(&mut s).unwrap();
    // The scratchpad file as it was while the item was pending.
    let older = fs::read(d.path().join("scratchpad")).unwrap();
    s.write(c, Body::user("hi"), vec![item], Author::Core, 0)
        .unwrap();
    s.sync();
    drop(store.save(&mut s).unwrap());
    // A reader that took the pad first, then saw the log the holder wrote after.
    fs::write(d.path().join("scratchpad"), older).unwrap();
    let copy = Store::read(d.path()).unwrap();
    assert_eq!(copy.items(c).count(), 0, "the log delivered it");
    assert_eq!(copy.tree.node_count(), 3);
}

#[test]
fn read_refuses_what_open_refuses() {
    let d = dir();
    assert!(matches!(Store::read(d.path()), Err(Error::Io(_))));
    fs::write(d.path().join("log"), b"not a log at all").unwrap();
    assert!(matches!(Store::read(d.path()), Err(Error::NotASession(_))));
}

#[test]
fn first_user_reads_only_as_far_as_the_first_user_node() {
    let d = dir();
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut store = Store::create(d.path(), &mut s).unwrap();
    assert_eq!(Store::first_user(d.path()).unwrap(), None);
    for text in ["one", "two"] {
        s.write(c, Body::user(text), vec![], Author::Core, 0)
            .unwrap();
        s.sync();
        store = store.save(&mut s).unwrap();
    }
    assert_eq!(Store::first_user(d.path()).unwrap().as_deref(), Some("one"));
    // Whatever follows the first message is not read: damage after it is not seen.
    let log = d.path().join("log");
    let mut bytes = fs::read(&log).unwrap();
    bytes.extend_from_slice(&[0xff; 40]);
    fs::write(&log, bytes).unwrap();
    assert_eq!(Store::first_user(d.path()).unwrap().as_deref(), Some("one"));
    drop(store);
}

#[test]
fn first_user_ends_at_a_torn_record() {
    let d = dir();
    let (mut s, _) = Session::create(None, "sys", 0);
    drop(Store::create(d.path(), &mut s).unwrap());
    let log = d.path().join("log");
    let mut bytes = fs::read(&log).unwrap();
    bytes.extend_from_slice(&[0xff; 40]); // a length far past the end
    fs::write(&log, bytes).unwrap();
    assert_eq!(Store::first_user(d.path()).unwrap(), None);
    fs::write(&log, b"nonsense, long enough to hold a header").unwrap();
    assert!(matches!(
        Store::first_user(d.path()),
        Err(Error::NotASession(_))
    ));
}

/// A sample that finished with `d`'s body.
fn sampled(d: Draft) -> Answer {
    let Body::Assistant {
        parts,
        stop,
        finish_reason,
        meta,
    } = d.body
    else {
        panic!("a reply is an Assistant body")
    };
    Answer::Sampled {
        parts,
        end: SampleEnd::Finished {
            stop,
            reason: finish_reason,
            meta,
        },
    }
}
