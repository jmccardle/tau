//! `Session`: the machine plus its optional store, behind one lock.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use pyo3::prelude::*;
use tau_core::machine::Machine;
use tau_core::search::Index;
use tau_core::step;
use tau_core::tree::{self, Provenance};
use tau_store::Store;

use crate::error::Failure;
use crate::job::{Answer, Job};
use crate::values::{Author, Body, Config, Image, ItemData};
use crate::view::{CursorState, Tree};

#[derive(Debug)]
pub(crate) struct Inner {
    pub(crate) machine: Machine,
    store: Option<Store>,
    /// The session directory whose `images/` holds this session's image bytes (D30): the
    /// store's, or the one a read copy was read from; `None` in memory, where the nodes hold them.
    pub(crate) images: Option<PathBuf>,
    /// The session's words (D38), read from its nodes when a search asks. Under a lock of its
    /// own, so a search is a call that only reads the session.
    pub(crate) index: Mutex<Index>,
}

impl Inner {
    /// Make sure the session can send `image`: it carries its bytes, or the session keeps them
    /// (in its image directory, or, in memory, in a node that has them, whose bytes it then
    /// takes). `MissingImage` otherwise, before anything is written.
    pub(crate) fn know(&self, image: &mut tree::Image) -> Result<(), Failure> {
        if image.data.is_some() {
            return Ok(());
        }
        if let Some(dir) = &self.images
            && tau_store::has_image(dir, &image.sha256)
        {
            return Ok(());
        }
        let held = self.named(&image.sha256).find(|i| i.data.is_some());
        match held {
            Some(i) => {
                image.data.clone_from(&i.data);
                Ok(())
            }
            None => Err(tau_store::Error::MissingImage(image.sha256.clone()).into()),
        }
    }

    /// Every image the session's nodes and scratchpad name `sha256`, in node order, then pad
    /// order (D31: an input's images are the session's before a node holds them).
    pub(crate) fn named<'a>(&'a self, sha256: &'a str) -> impl Iterator<Item = &'a tree::Image> {
        let session = &self.machine.session;
        let tree = &session.tree;
        (0..tree.node_count() as u64)
            .filter_map(|id| tree.node(id).ok())
            .flat_map(|n| n.body.images())
            .chain(
                session
                    .scratchpad()
                    .items
                    .iter()
                    .flat_map(|i| i.data.images()),
            )
            .filter(move |i| i.sha256 == sha256)
    }

    /// `know` every image of `body`.
    pub(crate) fn know_body(&self, body: &mut tree::Body) -> Result<(), Failure> {
        body.images_mut().try_for_each(|i| self.know(i))
    }

    /// `know` every image of an answer: a call's outcome, or a hook's draft.
    fn know_answer(&self, answer: &mut step::Answer) -> Result<(), Failure> {
        match answer {
            step::Answer::CallDone {
                outcome: tree::Outcome::Ok { images, .. },
                ..
            } => images.iter_mut().try_for_each(|i| self.know(i)),
            step::Answer::Hooks {
                draft: Some(draft), ..
            } => self.know_body(&mut draft.body),
            _ => Ok(()),
        }
    }

    /// Hand the queued records to the store, or drop them when there is none:
    /// an in-memory session has nowhere to make them durable. A failed save
    /// consumes the session (`Store::save`): the caller is left with none.
    fn save(mut self) -> Result<Self, Failure> {
        if let Some(store) = self.store.take() {
            self.store = Some(store.save(&mut self.machine.session)?);
        } else {
            self.machine.session.outbox.clear();
        }
        Ok(self)
    }
}

/// The machine behind its one lock, shared by `Session` and the `Tree` view of it.
///
/// Every call takes the lock with the GIL released, so a thread waiting on the
/// lock never holds the interpreter. `None` is a closed session.
#[derive(Debug)]
pub(crate) struct Shared {
    inner: Mutex<Option<Inner>>,
}

impl Shared {
    fn lock(&self) -> Result<std::sync::MutexGuard<'_, Option<Inner>>, Failure> {
        self.inner.lock().map_err(|_| Failure::Poisoned)
    }

    /// A call that only reads.
    pub(crate) fn read<R: Send>(
        &self,
        py: Python<'_>,
        span: tracing::Span,
        f: impl FnOnce(&Inner) -> Result<R, Failure> + Send,
    ) -> PyResult<R> {
        let _span = span.entered();
        Ok(py.detach(|| {
            let guard = tracing::info_span!("py.lock").in_scope(|| self.lock())?;
            f(guard.as_ref().ok_or(Failure::Closed)?)
        })?)
    }

    /// A call that changes the session: then the store gets what it queued.
    /// A failed save is a crash: the OS error is raised and the session is
    /// closed, as `close` leaves it; reopen it from disk. Otherwise a failure
    /// of the call itself is raised.
    fn write<R: Send>(
        &self,
        py: Python<'_>,
        span: tracing::Span,
        f: impl FnOnce(&mut Machine) -> Result<R, Failure> + Send,
    ) -> PyResult<R> {
        self.write_inner(py, span, |inner| f(&mut inner.machine))
    }

    /// `write`, with the whole of the session (its image directory as well as its machine).
    fn write_inner<R: Send>(
        &self,
        py: Python<'_>,
        span: tracing::Span,
        f: impl FnOnce(&mut Inner) -> Result<R, Failure> + Send,
    ) -> PyResult<R> {
        let _span = span.entered();
        Ok(py.detach(|| {
            let mut guard = tracing::info_span!("py.lock").in_scope(|| self.lock())?;
            let mut inner = guard.take().ok_or(Failure::Closed)?;
            let result = tracing::info_span!("py.machine").in_scope(|| f(&mut inner));
            *guard = Some(tracing::info_span!("py.save").in_scope(|| inner.save())?);
            result
        })?)
    }

    // The writes of `Session`, shared with `HandleWrites`. `hook`: the cursor whose
    // hook makes the call, which then rides that phase's sync while its hook job
    // is out; none for a frontend's or the driver's call, which syncs.

    pub(crate) fn open(
        &self,
        py: Python<'_>,
        at: u64,
        by: Author,
        now: u64,
        hook: Option<u64>,
    ) -> PyResult<u64> {
        self.write(py, tracing::info_span!("py.open"), |m| {
            Ok(m.open(at, by.into(), now, hook)?)
        })
    }

    pub(crate) fn add_item(
        &self,
        py: Python<'_>,
        to: u64,
        data: ItemData,
        hook: Option<u64>,
    ) -> PyResult<u64> {
        self.write(py, tracing::info_span!("py.add_item"), |m| {
            Ok(m.add_item(to, data.into(), hook)?)
        })
    }

    pub(crate) fn remove_item(&self, py: Python<'_>, id: u64, hook: Option<u64>) -> PyResult<()> {
        self.write(py, tracing::info_span!("py.remove_item"), |m| {
            Ok(m.remove_item(id, hook)?)
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn append(
        &self,
        py: Python<'_>,
        parent: u64,
        body: Body,
        by: Author,
        now: u64,
        from: Provenance,
        hook: Option<u64>,
    ) -> PyResult<u64> {
        self.write_inner(py, tracing::info_span!("py.append"), |i| {
            let mut body = body.into();
            i.know_body(&mut body)?;
            Ok(i.machine.append(parent, body, by.into(), now, from, hook)?)
        })
    }

    pub(crate) fn append_root(
        &self,
        py: Python<'_>,
        config: Config,
        by: Author,
        now: u64,
        hook: Option<u64>,
    ) -> PyResult<u64> {
        self.write(py, tracing::info_span!("py.append_root"), |m| {
            Ok(m.append_root(config.into(), by.into(), now, hook))
        })
    }

    pub(crate) fn set_label(
        &self,
        py: Python<'_>,
        label: &str,
        cursor: u64,
        hook: Option<u64>,
    ) -> PyResult<()> {
        self.write(py, tracing::info_span!("py.set_label"), |m| {
            Ok(m.set_label(label, cursor, hook)?)
        })
    }

    pub(crate) fn remove_label(
        &self,
        py: Python<'_>,
        label: &str,
        hook: Option<u64>,
    ) -> PyResult<()> {
        self.write(py, tracing::info_span!("py.remove_label"), |m| {
            Ok(m.remove_label(label, hook)?)
        })
    }

    pub(crate) fn set_reference(
        &self,
        py: Python<'_>,
        cursor: u64,
        node: Option<u64>,
        hook: Option<u64>,
    ) -> PyResult<()> {
        self.write(py, tracing::info_span!("py.set_reference"), |m| {
            Ok(m.set_reference(cursor, node, hook)?)
        })
    }
}

/// One session: its tree, cursors, scratchpad, and every cursor's step. It does no IO of its
/// own: a program asks it for each cursor's next `Job` and gives back an `Answer`.
///
/// A call that changes the session hands its records to the store (when there is one) before
/// it returns, so a program never saves. Every call takes the session's one lock, so a
/// session may be shared across threads. A closed session raises `Closed`.
#[pyclass(frozen, module = "tau._core")]
#[derive(Debug)]
pub struct Session {
    shared: Arc<Shared>,
    /// The session's nodes.
    #[pyo3(get)]
    tree: Py<Tree>,
}

/// A `Session` over `inner`, with the `Tree` that shares its lock.
fn open_session(py: Python<'_>, inner: Inner) -> PyResult<Session> {
    let shared = Arc::new(Shared {
        inner: Mutex::new(Some(inner)),
    });
    let tree = Py::new(
        py,
        Tree {
            shared: Arc::clone(&shared),
        },
    )?;
    Ok(Session { shared, tree })
}

/// A `Session` over `session`, written to a new store in `directory` (created if missing) with
/// one sync when given, else in memory.
#[allow(clippy::needless_pass_by_value)] // only `&Path` is used
fn stored(
    py: Python<'_>,
    mut session: tree::Session,
    directory: Option<PathBuf>,
) -> PyResult<Session> {
    let inner = py
        .detach(|| {
            let store = directory
                .as_deref()
                .map(|dir| Store::create(dir, &mut session))
                .transpose()?;
            Inner {
                machine: Machine::new(session),
                store,
                images: directory.clone(),
                index: Mutex::default(),
            }
            .save()
        })
        .map_err(|f| f.into_py_in(directory.as_deref()))?;
    open_session(py, inner)
}

/// The text of the first `User` node in the session in `directory`, read from the start of its
/// log only as far as that node; no lease. `None` if it has none.
#[pyfunction]
#[allow(clippy::needless_pass_by_value)] // pyo3 extracts `PathBuf`; only `&Path` is used
pub fn first_message(py: Python<'_>, directory: PathBuf) -> PyResult<Option<String>> {
    py.detach(|| Store::first_user(&directory))
        .map_err(|e| Failure::from(e).into_py_in(Some(&directory)))
}

/// Whether a store holds the lease of the session in `directory`, this process's included.
/// The lease is taken and let go at once, so a session that is free stays free. `False` for a
/// directory with no log.
#[pyfunction]
#[allow(clippy::needless_pass_by_value)] // pyo3 extracts `PathBuf`; only `&Path` is used
pub fn is_leased(py: Python<'_>, directory: PathBuf) -> PyResult<bool> {
    py.detach(|| tau_store::is_leased(&directory))
        .map_err(|e| Failure::from(e).into_py_in(Some(&directory)))
}

#[pymethods]
impl Session {
    /// A new session: an unset `Config` root (D39), `config` under it if given, a `System` node,
    /// and cursor 0 on it. In `directory` (created if missing) when given, else in memory.
    #[staticmethod]
    #[pyo3(signature = (config, system, now, directory = None))]
    #[allow(clippy::needless_pass_by_value)] // pyo3 extracts `PathBuf`; only `&Path` is used
    fn create(
        py: Python<'_>,
        config: Option<Config>,
        system: &str,
        now: u64,
        directory: Option<PathBuf>,
    ) -> PyResult<Self> {
        let (session, _) = tree::Session::create(config.map(tree::Config::from), system, now);
        stored(py, session, directory)
    }

    /// A new session holding a copy of `walk(node)` (D18 section 6): node *i* of the copy is
    /// node *i* of the walk, with cursor 0 on its tip. In `directory` (created if missing)
    /// when given, else in memory, written with one sync. `NoSuchNode` if `node` is absent.
    #[pyo3(signature = (node, now, directory = None))]
    fn fork(
        &self,
        py: Python<'_>,
        node: u64,
        now: u64,
        directory: Option<PathBuf>,
    ) -> PyResult<Self> {
        let (copy, _) = self.shared.read(py, tracing::info_span!("py.fork"), |i| {
            let (mut copy, cursor) = i.machine.session.fork(node, now)?;
            // The copy's images go with it: those loaded from disk carry no bytes yet.
            if let Some(dir) = &i.images {
                tau_store::fill_images(&mut copy.outbox, dir)?;
            }
            Ok((copy, cursor))
        })?;
        stored(py, copy, directory)
    }

    /// The session in `directory` as a copy in memory, as of its last sync, taking no lease
    /// and writing nothing (D18 section 7). It accepts changes and never saves them.
    #[staticmethod]
    #[allow(clippy::needless_pass_by_value)] // pyo3 extracts `PathBuf`; only `&Path` is used
    fn read(py: Python<'_>, directory: PathBuf) -> PyResult<Self> {
        let session = py
            .detach(|| Store::read(&directory))
            .map_err(|e| Failure::from(e).into_py_in(Some(&directory)))?;
        open_session(
            py,
            Inner {
                machine: Machine::loaded(session),
                store: None,
                images: Some(directory),
                index: Mutex::default(),
            },
        )
    }

    /// Open the session in `directory`, taking its lease. Every cursor loads
    /// with auto-step off, woken (load is a wake).
    #[staticmethod]
    #[allow(clippy::needless_pass_by_value)] // pyo3 extracts `PathBuf`; only `&Path` is used
    fn load(py: Python<'_>, directory: PathBuf) -> PyResult<Self> {
        let (store, session) = py
            .detach(|| Store::open(&directory))
            .map_err(|e| Failure::from(e).into_py_in(Some(&directory)))?;
        open_session(
            py,
            Inner {
                machine: Machine::loaded(session),
                store: Some(store),
                images: Some(directory),
                index: Mutex::default(),
            },
        )
    }

    /// Drop the store and release the lease without writing what is not yet
    /// synced, as a crash would. Every later call raises `Closed`. A second
    /// close is `Closed` too.
    fn close(&self, py: Python<'_>) -> PyResult<()> {
        Ok(py.detach(|| {
            self.shared.lock()?.take().ok_or(Failure::Closed)?;
            Ok::<(), Failure>(())
        })?)
    }

    // Frontend calls.

    /// Add an `Input` item for `cursor`, written `by` the author, and wake the cursor.
    /// Returns the item's id. `NoSuchCursor` or `CursorClosed` if the cursor is not open.
    /// `images` (D31) follow the text; each carries its bytes, or is one this session keeps
    /// (`MissingImage` otherwise, and nothing is added).
    #[pyo3(signature = (cursor, by, text, images = Vec::new()))]
    fn input(
        &self,
        py: Python<'_>,
        cursor: u64,
        by: Author,
        text: &str,
        images: Vec<Image>,
    ) -> PyResult<u64> {
        let mut images: Vec<tree::Image> = images.into_iter().map(|i| i.inner).collect();
        self.shared
            .write_inner(py, tracing::info_span!("py.input"), |i| {
                images.iter_mut().try_for_each(|image| i.know(image))?;
                Ok(i.machine.input(cursor, by.into(), text, images)?)
            })
    }

    /// Send: add an `Input` item for `cursor`, written `by` the author, and turn auto-step on,
    /// as one call. The cursor takes the item at its next input phase: a cursor at rest wakes
    /// with auto-step on, and a step already past its input phase is followed by one that
    /// offers it. `input` then `set_auto` as two calls can strand the item when a step runs
    /// between them. Returns the item's id. `NoSuchCursor` or `CursorClosed` if the cursor is
    /// not open.
    /// `images` as for `input`.
    #[pyo3(signature = (cursor, by, text, images = Vec::new()))]
    fn send(
        &self,
        py: Python<'_>,
        cursor: u64,
        by: Author,
        text: &str,
        images: Vec<Image>,
    ) -> PyResult<u64> {
        let mut images: Vec<tree::Image> = images.into_iter().map(|i| i.inner).collect();
        self.shared
            .write_inner(py, tracing::info_span!("py.send"), |i| {
                images.iter_mut().try_for_each(|image| i.know(image))?;
                Ok(i.machine.send(cursor, by.into(), text, images)?)
            })
    }

    /// Run one step of `cursor` whether or not auto-step is on, leaving auto-step as it is.
    /// With `command`, it is a command's step instead (D16 §2): auto-step goes off, as for a
    /// go-to, and only `pre_step` (where the driver runs the command) and `post_step` run; it ends
    /// `Done` unless a hook says otherwise, and the next step starts at once if the command
    /// turned auto-step on and there is work, or if an item came. `Busy` if a step is already running.
    #[pyo3(signature = (cursor, command = false))]
    fn step(&self, py: Python<'_>, cursor: u64, command: bool) -> PyResult<()> {
        self.shared.write(py, tracing::info_span!("py.step"), |m| {
            Ok(m.step(cursor, command)?)
        })
    }

    /// Move `cursor` to node `to` for the frontend named `client`, turn auto-step off and wake
    /// the cursor. On a busy cursor the step is aborted and the move applies when it rests.
    /// Returns whether the driver must cancel the effect in flight. `NoSuchNode` if `to`
    /// is absent.
    fn go_to(
        &self,
        py: Python<'_>,
        cursor: u64,
        to: u64,
        client: String,
        now: u64,
    ) -> PyResult<bool> {
        self.shared.write(py, tracing::info_span!("py.go_to"), |m| {
            Ok(m.go_to(cursor, to, client, now)?)
        })
    }

    /// Turn auto-step on or off for `cursor`; on wakes it.
    fn set_auto(&self, py: Python<'_>, cursor: u64, on: bool) -> PyResult<()> {
        self.shared
            .write(py, tracing::info_span!("py.set_auto"), |m| {
                Ok(m.set_auto(cursor, on)?)
            })
    }

    /// Stop `cursor`'s step: auto-step goes off and no later phase runs. A running hook finishes.
    /// Returns whether the driver must cancel the effect in flight.
    fn abort(&self, py: Python<'_>, cursor: u64) -> PyResult<bool> {
        self.shared.write(
            py,
            tracing::info_span!("py.abort"),
            |m| Ok(m.abort(cursor)?),
        )
    }

    /// Close a cursor at rest (`Busy` otherwise): the driver aborts and waits first.
    fn close_cursor(&self, py: Python<'_>, cursor: u64) -> PyResult<()> {
        self.shared
            .write(py, tracing::info_span!("py.close_cursor"), |m| {
                Ok(m.close(cursor)?)
            })
    }

    // Extension and driver calls. These sync before they return. The handles
    // of a running hook write through `HandleWrites` instead.

    /// Open a new cursor at node `at` and wake it. Returns its id. `NoSuchNode` if `at` is absent.
    fn open(&self, py: Python<'_>, at: u64, by: Author, now: u64) -> PyResult<u64> {
        self.shared.open(py, at, by, now, None)
    }

    /// Add an item to cursor `to`'s scratchpad and wake it. Returns the item's id.
    fn add_item(&self, py: Python<'_>, to: u64, data: ItemData) -> PyResult<u64> {
        self.shared.add_item(py, to, data, None)
    }

    /// Remove an item from the scratchpad. `NoSuchItem` if it is not there.
    fn remove_item(&self, py: Python<'_>, id: u64) -> PyResult<()> {
        self.shared.remove_item(py, id, None)
    }

    /// Append a node under `parent` without moving any cursor. `copied_from` names the node it
    /// repeats verbatim, `derived_from` the node whose walk its content was computed from;
    /// `NoSuchNode` if either is not a node.
    #[pyo3(signature = (parent, body, by, now, copied_from=None, derived_from=None))]
    #[allow(clippy::too_many_arguments)]
    fn append(
        &self,
        py: Python<'_>,
        parent: u64,
        body: Body,
        by: Author,
        now: u64,
        copied_from: Option<u64>,
        derived_from: Option<u64>,
    ) -> PyResult<u64> {
        let from = Provenance {
            copied_from,
            derived_from,
        };
        self.shared.append(py, parent, body, by, now, from, None)
    }

    /// Append a root `Config` (a detached tree) without moving any cursor.
    fn append_root(&self, py: Python<'_>, config: Config, by: Author, now: u64) -> PyResult<u64> {
        self.shared.append_root(py, config, by, now, None)
    }

    /// Put `label` on `cursor`; a label already on another cursor moves. `CursorClosed` if the
    /// cursor is closed.
    fn set_label(&self, py: Python<'_>, label: &str, cursor: u64) -> PyResult<()> {
        self.shared.set_label(py, label, cursor, None)
    }

    /// Remove `label`. `NoSuchLabel` if it is not set.
    fn remove_label(&self, py: Python<'_>, label: &str) -> PyResult<()> {
        self.shared.remove_label(py, label, None)
    }

    /// Point `cursor`'s reference at `node`, or clear it with `None` (D39). Where the cursor
    /// stands does not change. Setting the value it has writes nothing. `CursorClosed` if the
    /// cursor is closed, `NoSuchNode` if `node` is not a node.
    fn set_reference(&self, py: Python<'_>, cursor: u64, node: Option<u64>) -> PyResult<()> {
        self.shared.set_reference(py, cursor, node, None)
    }

    // A cursor hook's calls on its own cursor: refused (`NotInHook`) unless a
    // cursor hook job is out for it.

    /// A cursor hook's move of its own cursor to node `to`. `NotInHook` unless a cursor hook
    /// job is out for `cursor`.
    fn hook_move(
        &self,
        py: Python<'_>,
        cursor: u64,
        to: u64,
        by: Author,
        now: u64,
    ) -> PyResult<()> {
        self.shared
            .write(py, tracing::info_span!("py.hook_move"), |m| {
                Ok(m.hook_move(cursor, to, by.into(), now)?)
            })
    }

    /// A cursor hook's write: append a node under the cursor's node, move onto it and consume
    /// the `delivers` items. Returns the new node's id. `NotInHook` unless a cursor hook job is
    /// out for `cursor`; `NotPending` if an item is not pending for it. `copied_from` and
    /// `derived_from` as for `append`.
    #[pyo3(signature = (cursor, body, delivers, by, now, copied_from=None, derived_from=None))]
    #[allow(clippy::too_many_arguments)]
    fn hook_write(
        &self,
        py: Python<'_>,
        cursor: u64,
        body: Body,
        delivers: Vec<u64>,
        by: Author,
        now: u64,
        copied_from: Option<u64>,
        derived_from: Option<u64>,
    ) -> PyResult<u64> {
        let from = Provenance {
            copied_from,
            derived_from,
        };
        self.shared
            .write_inner(py, tracing::info_span!("py.hook_write"), |i| {
                let mut body = body.into();
                i.know_body(&mut body)?;
                Ok(i.machine
                    .hook_write(cursor, body, delivers, by.into(), now, from)?)
            })
    }

    /// A cursor hook's change of its own cursor's auto-step. `NotInHook` unless a cursor hook
    /// job is out for `cursor`.
    fn hook_set_auto(&self, py: Python<'_>, cursor: u64, on: bool) -> PyResult<()> {
        self.shared
            .write(py, tracing::info_span!("py.hook_set_auto"), |m| {
                Ok(m.hook_set_auto(cursor, on)?)
            })
    }

    // Driving.

    /// The cursor's next job; `Job.Rest` when it has no step.
    fn next_job(&self, py: Python<'_>, cursor: u64) -> PyResult<Job> {
        self.shared
            .write(py, tracing::info_span!("py.next_job"), |m| {
                Ok(m.next_job(cursor)?.into())
            })
    }

    /// Answer the job last handed out for `cursor`.
    fn answer(&self, py: Python<'_>, cursor: u64, answer: Answer, now: u64) -> PyResult<()> {
        self.shared
            .write_inner(py, tracing::info_span!("py.answer"), |i| {
                let mut answer = answer.into();
                i.know_answer(&mut answer)?;
                Ok(i.machine.answer(cursor, answer, now)?)
            })
    }

    // Views.

    /// Every open cursor, by id.
    fn cursors(&self, py: Python<'_>) -> PyResult<Vec<u64>> {
        self.shared
            .read(py, tracing::info_span!("py.cursors"), |i| {
                Ok(i.machine.session.auto.keys().copied().collect())
            })
    }

    /// Each closed cursor with its last node, in id order.
    fn closed(&self, py: Python<'_>) -> PyResult<Vec<(u64, u64)>> {
        self.shared.read(py, tracing::info_span!("py.closed"), |i| {
            Ok(i.machine.session.closed().collect())
        })
    }

    /// One cursor as it stands, all read under one lock.
    fn cursor(&self, py: Python<'_>, cursor: u64) -> PyResult<CursorState> {
        self.shared.read(py, tracing::info_span!("py.cursor"), |i| {
            Ok(CursorState::of(&self.shared, &i.machine, cursor)?)
        })
    }

    /// Every label with its cursor, in string order.
    fn labels(&self, py: Python<'_>) -> PyResult<Vec<(String, u64)>> {
        self.shared.read(py, tracing::info_span!("py.labels"), |i| {
            Ok(i.machine
                .session
                .labels()
                .map(|(l, c)| (l.to_owned(), c))
                .collect())
        })
    }

    /// The cursor `label` is on.
    fn label(&self, py: Python<'_>, label: &str) -> PyResult<u64> {
        self.shared.read(py, tracing::info_span!("py.label"), |i| {
            Ok(i.machine.session.label(label)?)
        })
    }

    /// `cursor`'s reference: a node id, or `None` until one is set (D39). A closed cursor
    /// keeps its own. `NoSuchCursor` if the cursor was never opened.
    fn reference(&self, py: Python<'_>, cursor: u64) -> PyResult<Option<u64>> {
        let span = tracing::info_span!("py.reference");
        self.shared
            .read(py, span, |i| Ok(i.machine.session.reference(cursor)?))
    }

    /// Drain the `(client, cursor, extension, text)` messages to clients, oldest first: each a
    /// client's input that a `pre_input` hook of `extension` (`None`: not a hook's) halted on
    /// `cursor`.
    #[allow(clippy::type_complexity)]
    fn take_notices(&self, py: Python<'_>) -> PyResult<Vec<(String, u64, Option<String>, String)>> {
        self.shared
            .write(py, tracing::info_span!("py.take_notices"), |m| {
                Ok(std::mem::take(&mut m.session.notices))
            })
    }
}

/// `Session`'s extension writes made by a hook's handle: with the hook's
/// cursor, they ride its phase's sync while its hook job is out. Only the
/// handles hold one (`HandleWrites(session, hook)`), so a frontend cannot name a
/// cursor and skip a sync.
#[pyclass(frozen, module = "tau._core")]
#[derive(Debug)]
pub struct HandleWrites {
    shared: Arc<Shared>,
    hook: Option<u64>,
}

#[pymethods]
impl HandleWrites {
    /// `hook` is the cursor whose hook the handle belongs to, or `None` for a
    /// tool hook's.
    #[new]
    fn new(session: &Session, hook: Option<u64>) -> Self {
        Self {
            shared: Arc::clone(&session.shared),
            hook,
        }
    }

    fn open(&self, py: Python<'_>, at: u64, by: Author, now: u64) -> PyResult<u64> {
        self.shared.open(py, at, by, now, self.hook)
    }

    fn add_item(&self, py: Python<'_>, to: u64, data: ItemData) -> PyResult<u64> {
        self.shared.add_item(py, to, data, self.hook)
    }

    fn remove_item(&self, py: Python<'_>, id: u64) -> PyResult<()> {
        self.shared.remove_item(py, id, self.hook)
    }

    #[pyo3(signature = (parent, body, by, now, copied_from=None, derived_from=None))]
    #[allow(clippy::too_many_arguments)]
    fn append(
        &self,
        py: Python<'_>,
        parent: u64,
        body: Body,
        by: Author,
        now: u64,
        copied_from: Option<u64>,
        derived_from: Option<u64>,
    ) -> PyResult<u64> {
        let from = Provenance {
            copied_from,
            derived_from,
        };
        self.shared
            .append(py, parent, body, by, now, from, self.hook)
    }

    fn append_root(&self, py: Python<'_>, config: Config, by: Author, now: u64) -> PyResult<u64> {
        self.shared.append_root(py, config, by, now, self.hook)
    }

    fn set_label(&self, py: Python<'_>, label: &str, cursor: u64) -> PyResult<()> {
        self.shared.set_label(py, label, cursor, self.hook)
    }

    fn remove_label(&self, py: Python<'_>, label: &str) -> PyResult<()> {
        self.shared.remove_label(py, label, self.hook)
    }

    fn set_reference(&self, py: Python<'_>, cursor: u64, node: Option<u64>) -> PyResult<()> {
        self.shared.set_reference(py, cursor, node, self.hook)
    }
}
