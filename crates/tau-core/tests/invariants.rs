//! I1–I5 (model.md §4) over random frontend calls and random driver answers.
//! The driver answers each job as a provider, a tool, or a hook would, hooks
//! moving the cursor included; the invariants are checked after every call.

use std::collections::BTreeMap;

use proptest::prelude::*;
use tau_core::machine::Machine;
use tau_core::step::{Answer, Draft, Hook, Job, SampleEnd};
use tau_core::tree::{
    Author, Body, Config, CursorId, Error, Next, Node, NodeId, Outcome, Part, Record, Session,
    Stop, calls,
};

#[derive(Clone, Debug)]
enum Op {
    Send(usize, usize),
    Input(usize, usize),
    /// A step, or with `true` a command's step (D16 §2).
    Step(usize, bool),
    Go(usize, usize),
    Auto(usize, bool),
    Abort(usize),
    Open(usize),
    /// Answer the cursor's next job; the number picks the answer.
    Drive(usize, usize),
}

fn op() -> impl Strategy<Value = Op> {
    let n = 0..64usize;
    prop_oneof![
        1 => (n.clone(), 0..4usize).prop_map(|(c, a)| Op::Send(c, a)),
        1 => (n.clone(), 0..4usize).prop_map(|(c, a)| Op::Input(c, a)),
        1 => (n.clone(), any::<bool>()).prop_map(|(c, command)| Op::Step(c, command)),
        1 => (n.clone(), n.clone()).prop_map(|(c, t)| Op::Go(c, t)),
        1 => (n.clone(), any::<bool>()).prop_map(|(c, on)| Op::Auto(c, on)),
        1 => n.clone().prop_map(Op::Abort),
        1 => n.clone().prop_map(Op::Open),
        16 => (n.clone(), 0..256usize).prop_map(|(c, k)| Op::Drive(c, k)),
    ]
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

fn nodes(s: &Session) -> Vec<Node> {
    (0..).map_while(|n| s.tree.node(n).ok().cloned()).collect()
}

fn cursors(s: &Session) -> u64 {
    (0..CursorId::MAX).take_while(|c| s.at(*c).is_ok()).count() as u64
}

fn reply(parts: Vec<Part>, stop: Stop) -> Draft {
    Draft {
        body: Body::Assistant {
            parts,
            stop,
            finish_reason: None,
            meta: None,
        },
        delivers: vec![],
        by: Author::Provider,
    }
}

/// A batch handed out by `RunCalls` and not yet joined.
struct Batch {
    node: NodeId,
    calls: Vec<String>,
    answer: BTreeMap<String, Outcome>,
}

#[derive(Default)]
struct Driver {
    batches: BTreeMap<CursorId, Batch>,
    run: usize,
    joined: usize,
}

impl Driver {
    /// One job of `c`'s step, answered by `k`; checks I1 and I4 at the commits.
    fn drive(&mut self, m: &mut Machine, c: CursorId, k: usize) -> Result<(), TestCaseError> {
        let job = m.next_job(c).unwrap();
        let before = nodes(&m.session).len();
        let answer = match &job {
            Job::Rest => return Ok(()),
            Job::Hooks { point, draft, .. } => hook(m, c, (*point, draft), k, before)?,
            Job::Sample => sample(k),
            Job::RunCalls { calls: run, .. } => {
                let ids = run.iter().map(|r| r.id.clone()).collect();
                return self.run_calls(m, c, ids);
            }
            Job::Pending => self.call_done(c, k),
        };
        let at = m.session.at(c).unwrap();
        m.answer(c, answer, 0).unwrap();
        let after = nodes(&m.session);
        if matches!(
            job,
            Job::Hooks {
                point: Hook::PreReply,
                ..
            }
        ) && after.len() > before
        {
            // I1: the reply lands under `at` as it stands at the commit.
            let n = &after[before];
            prop_assert_eq!(n.parent, Some(at));
            prop_assert!(matches!(n.body, Body::Assistant { .. }), "a reply");
        }
        if job == Job::Pending {
            self.check_join(m, c, &after[before..])?;
        }
        Ok(())
    }

    fn run_calls(
        &mut self,
        m: &Machine,
        c: CursorId,
        ids: Vec<String>,
    ) -> Result<(), TestCaseError> {
        let node = m.session.at(c).unwrap();
        let batch: Vec<String> = calls(&m.session.tree.node(node).unwrap().body)
            .into_iter()
            .map(|(id, ..)| id.to_string())
            .collect();
        prop_assert_eq!(&ids, &batch, "RunCalls hands out the batch at `at`");
        self.batches.insert(
            c,
            Batch {
                node,
                calls: ids,
                answer: BTreeMap::new(),
            },
        );
        self.run += 1;
        Ok(())
    }

    /// One open call of `c`'s batch done, its outcome picked by `k`.
    fn call_done(&mut self, c: CursorId, k: usize) -> Answer {
        let b = self.batches.get_mut(&c).expect("a batch is running");
        let open: Vec<&String> = b
            .calls
            .iter()
            .filter(|id| !b.answer.contains_key(*id))
            .collect();
        let call = open[k % open.len()].clone();
        let outcome = match k / 8 % 3 {
            0 => Outcome::ok(format!("{call} ok")),
            1 => Outcome::Err(format!("{call} failed")),
            _ => Outcome::Interrupted,
        };
        b.answer.insert(call.clone(), outcome.clone());
        Answer::CallDone {
            call,
            outcome,
            by: Author::Tools,
        }
    }

    /// After a `CallDone`: once every call of the batch is answer, `added` is
    /// exactly its `Results` (I4).
    fn check_join(
        &mut self,
        m: &Machine,
        c: CursorId,
        added: &[Node],
    ) -> Result<(), TestCaseError> {
        let Some(b) = self
            .batches
            .get(&c)
            .filter(|b| b.answer.len() == b.calls.len())
        else {
            return Ok(());
        };
        // I4: one `Results` under the batch, one outcome per call, in call order.
        prop_assert_eq!(added.len(), 1);
        let want: Vec<_> = b
            .calls
            .iter()
            .map(|id| (id.clone(), b.answer[id].clone(), Author::Tools))
            .collect();
        prop_assert_eq!(added[0].parent, Some(b.node));
        prop_assert_eq!(&added[0].body, &Body::Results(want));
        prop_assert_eq!(m.session.at(c), Ok(added[0].id));
        self.batches.remove(&c);
        self.joined += 1;
        Ok(())
    }
}

/// A hook point's answer, picked by `k`: halt, fail, a hook's move, a
/// `pre_sample` hook answering the sample itself, or nothing.
fn hook(
    m: &mut Machine,
    c: CursorId,
    (point, draft): (Hook, &Option<Draft>),
    k: usize,
    nn: usize,
) -> Result<Answer, TestCaseError> {
    let echo = || Answer::Hooks {
        stop: None,
        halted_by: None,
        draft: draft.clone(),
    };
    if point == Hook::PreSample {
        // I1: the sample phase applies only where `next` says so.
        prop_assert_eq!(m.session.next(c), Next::Sample);
    }
    Ok(match k % 16 {
        0 => Answer::Hooks {
            stop: Some("halt".into()),
            halted_by: None,
            draft: None,
        },
        1 => Answer::HookFailed("boom".into()),
        2 => {
            // A hook's `cursor.move`, to a node that may not exist.
            let to = (k / 16) as NodeId % (nn as NodeId + 2);
            let at = m.session.at(c).unwrap();
            let moved = m.session.move_to(c, to, Author::Extension("x".into()), 0);
            if to >= nn as NodeId {
                prop_assert_eq!(moved, Err(Error::NoSuchNode(to))); // I3
                prop_assert_eq!(m.session.at(c), Ok(at));
            }
            echo()
        }
        3 if point == Hook::PreSample => Answer::Hooks {
            stop: None,
            halted_by: None,
            draft: Some(reply(vec![Part::text("answered")], Stop::End)),
        },
        _ => echo(),
    })
}

/// A provider's answer, picked by `k`: text, a batch of one to three calls,
/// an error, or a cancel.
fn sample(k: usize) -> Answer {
    match k % 4 {
        0 => sampled(reply(vec![Part::text("hi")], Stop::End)),
        1 => {
            let parts = (0..=k / 4 % 3)
                .map(|j| Part::Call {
                    id: format!("c{j}"),
                    tool: "t".into(),
                    args_raw: "{}".into(),
                    replay: None,
                })
                .collect();
            sampled(reply(parts, Stop::Tools))
        }
        2 => Answer::Sampled {
            parts: vec![],
            end: SampleEnd::Failed {
                error: "overloaded".into(),
                meta: None,
            },
        },
        _ => Answer::Sampled {
            parts: vec![],
            end: SampleEnd::Cancelled,
        },
    }
}

fn apply(m: &mut Machine, driver: &mut Driver, op: &Op) -> Result<(), TestCaseError> {
    let (nc, nn) = (cursors(&m.session), nodes(&m.session).len() as NodeId);
    let cursor = |i: usize| i as CursorId % nc;
    // Up to two ids past the last node: those must be refused (I3).
    let node = |i: usize| i as NodeId % (nn + 2);
    let term = || "term".to_string();
    match *op {
        Op::Send(i, a) => drop(m.send(cursor(i), author(a), "hello", vec![]).unwrap()),
        Op::Input(i, a) => drop(m.input(cursor(i), author(a), "more", vec![]).unwrap()),
        Op::Step(i, command) => {
            let busy = m.busy(cursor(i));
            let stepped = m.step(cursor(i), command);
            prop_assert_eq!(
                stepped,
                if busy {
                    Err(Error::Busy(cursor(i)))
                } else {
                    Ok(())
                }
            );
        }
        Op::Go(i, t) => {
            let at = m.session.at(cursor(i)).unwrap();
            match m.go_to(cursor(i), node(t), term(), 0) {
                Err(e) => {
                    prop_assert_eq!(e, Error::NoSuchNode(node(t)));
                    prop_assert!(node(t) >= nn);
                    prop_assert_eq!(m.session.at(cursor(i)), Ok(at));
                }
                Ok(_) => prop_assert!(node(t) < nn),
            }
        }
        Op::Auto(i, on) => m.set_auto(cursor(i), on).unwrap(),
        Op::Abort(i) => drop(m.abort(cursor(i))),
        Op::Open(t) => match m.open(node(t), Author::Core, 0, None) {
            Err(e) => prop_assert_eq!(e, Error::NoSuchNode(node(t))),
            Ok(id) => prop_assert_eq!(id, nc),
        },
        Op::Drive(i, k) => driver.drive(m, cursor(i), k)?,
    }
    Ok(())
}

fn config() -> impl Strategy<Value = Option<Config>> {
    prop_oneof![Just(None), Just(Some(Config::from("{}")))]
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(512))]

    /// I1–I4 hold after every frontend call and every job answered, and
    /// every batch handed out is answered once the cursors are brought to rest.
    #[test]
    fn invariants_hold_under_any_driver(cfg in config(), ops in prop::collection::vec(op(), 0..120)) {
        let (s, _) = Session::create(cfg, "sys", 0);
        let mut m = Machine::new(s);
        let mut d = Driver::default();
        for op in &ops {
            let old = nodes(&m.session);
            apply(&mut m, &mut d, op)?;
            let now = nodes(&m.session);
            // I2: a node never changes once appended.
            prop_assert_eq!(&now[..old.len()], &old[..]);
            // I3: every cursor is at a node of its session.
            for c in 0..cursors(&m.session) {
                prop_assert!(m.session.tree.node(m.session.at(c).unwrap()).is_ok());
            }
        }
        // Rest every cursor: abort, then answer whatever the step still asks.
        for c in 0..cursors(&m.session) {
            m.abort(c).unwrap();
            for _ in 0..64 {
                if !m.busy(c) {
                    break;
                }
                d.drive(&mut m, c, 4)?;
            }
            prop_assert!(!m.busy(c), "cursor {} rests", c);
        }
        prop_assert!(d.batches.is_empty());
        prop_assert_eq!(d.run, d.joined, "I4: every batch run is answered");
        // I2: what was queued for the log is each node as it is now.
        let logged: Vec<Node> = m
            .session
            .outbox
            .iter()
            .filter_map(|r| match r {
                Record::Write { node, .. } => Some(node.clone()),
                _ => None,
            })
            .collect();
        prop_assert_eq!(logged, nodes(&m.session));
    }
}

fn body() -> impl Strategy<Value = Body> {
    let ids = prop::collection::vec(0..3u8, 0..4).prop_map(|ids| {
        Body::Results(
            ids.into_iter()
                .map(|i| (format!("c{i}"), Outcome::ok("x"), Author::Tools))
                .collect(),
        )
    });
    let calls = prop::collection::vec(0..3u8, 0..4).prop_map(|ids| Body::Assistant {
        parts: ids
            .into_iter()
            .map(|i| Part::Call {
                id: format!("c{i}"),
                tool: "t".into(),
                args_raw: "{}".into(),
                replay: None,
            })
            .collect(),
        stop: Stop::Tools,
        finish_reason: None,
        meta: None,
    });
    prop_oneof![
        Just(Body::Config(Config::from("{}"))),
        Just(Body::System("s".into())),
        Just(Body::user("u")),
        Just(Body::Assistant {
            parts: vec![Part::text("a")],
            stop: Stop::End,
            finish_reason: None,
            meta: None,
        }),
        calls,
        Just(Body::Assistant {
            parts: vec![Part::text("a")],
            stop: Stop::End,
            finish_reason: Some("stop".into()),
            meta: Some(r#"{"model":"m","usage":{"total_tokens":3}}"#.into()),
        }),
        Just(Body::Custom {
            kind: "note".into(),
            data: "n".into(),
        }),
        ids,
    ]
}

/// What I5 says an append under `parent` gives: V2, and nothing else.
fn expected(s: &Session, parent: NodeId, body: &Body) -> Result<NodeId, Error> {
    s.tree.node(parent)?;
    let mut ids: Vec<&String> = match body {
        Body::Results(out) => out.iter().map(|(c, ..)| c).collect(),
        Body::Assistant { parts, .. } => parts
            .iter()
            .filter_map(|p| match p {
                Part::Call { id, .. } => Some(id),
                _ => None,
            })
            .collect(),
        _ => vec![],
    };
    let named = ids.len();
    ids.sort();
    ids.dedup();
    if ids.len() < named {
        return Err(Error::DuplicateCall);
    }
    Ok(nodes(s).len() as NodeId)
}

proptest! {
    /// I5: an append is refused only for a `Results` or `Assistant` naming a
    /// call id twice (V2); any other shape, under any node, is taken. A refused
    /// append changes nothing.
    #[test]
    fn appends_check_only_types(
        steps in prop::collection::vec((0..12u64, body(), any::<bool>()), 0..60),
    ) {
        let (mut s, c) = Session::create(None, "sys", 0);
        for (parent, body, write) in steps {
            let (old, queued, at) = (nodes(&s), s.outbox.len(), s.at(c).unwrap());
            let (want, got) = if write {
                let want = expected(&s, at, &body);
                (want, s.write(c, body, vec![], Author::Core, 0))
            } else {
                let want = expected(&s, parent, &body);
                (want, s.append(parent, Author::Core, body, vec![], 0))
            };
            prop_assert_eq!(&got, &want);
            if got.is_err() {
                prop_assert_eq!(nodes(&s), old);
                prop_assert_eq!(s.outbox.len(), queued);
                prop_assert_eq!(s.at(c), Ok(at));
            } else if write {
                prop_assert_eq!(s.at(c), got);
            }
        }
    }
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
