//! Search by words (D38): what an `Index` finds in a tree, in a node's history, and with
//! other tuning.

use tau_core::search::{Index, SearchError, Tuning, words};
use tau_core::tree::{Author, Body, Outcome, Part, Provenance, Session, Stop};

fn say(s: &mut Session, parent: u64, text: &str) -> u64 {
    s.append(parent, Author::Core, Body::user(text), vec![], 0)
        .unwrap()
}

fn from(s: &mut Session, parent: u64, text: &str, from: Provenance) -> u64 {
    s.append_from(parent, Author::Core, Body::user(text), vec![], 0, from)
        .unwrap()
}

fn find(index: &mut Index, s: &Session, query: &str, at: Option<u64>) -> Vec<u64> {
    index
        .search(&s.tree, query, at, 10, Tuning::default())
        .unwrap()
}

#[test]
fn words_are_runs_of_letters_and_digits_lowercased_and_longer_than_one() {
    let found: Vec<String> = words("The tide_table, a 7 at Ålesund: 東京 x86!").collect();
    assert_eq!(
        found,
        ["the", "tide", "table", "at", "ålesund", "東京", "x86"]
    );
}

#[test]
fn the_best_match_is_first_and_a_node_without_the_words_is_never_found() {
    let (mut s, c) = Session::create(None, "the harbour office", 0);
    let root = s.at(c).unwrap();
    let tides = say(
        &mut s,
        root,
        "tide tables for the harbour, and more tide tables",
    );
    let master = say(
        &mut s,
        tides,
        "the harbour master spoke of the weather at length today",
    );
    let last = say(&mut s, master, "nothing of the sort");
    let mut index = Index::default();
    assert_eq!(find(&mut index, &s, "tide tables", None), [tides]);
    assert_eq!(
        find(&mut index, &s, "TIDE harbour", None),
        [tides, root, master]
    );
    assert_eq!(find(&mut index, &s, "zeppelin", None), [] as [u64; 0]);
    assert_eq!(find(&mut index, &s, "", None), [] as [u64; 0]);
    assert_eq!(
        index
            .search(&s.tree, "the", None, 2, Tuning::default())
            .unwrap()
            .len(),
        2
    );
    assert!(
        index
            .search(&s.tree, "the", Some(last + 1), 2, Tuning::default())
            .is_err()
    );
}

#[test]
fn between_equal_matches_the_newer_node_is_first() {
    let (mut s, c) = Session::create(None, "sys", 0);
    let root = s.at(c).unwrap();
    let a = say(&mut s, root, "red fox");
    let b = say(&mut s, a, "red fox");
    assert_eq!(find(&mut Index::default(), &s, "fox", None), [b, a]);
}

#[test]
fn every_kind_of_text_is_found_and_a_custom_node_is_not() {
    let (mut s, c) = Session::create(None, "sys", 0);
    let root = s.at(c).unwrap();
    let reply = Body::Assistant {
        parts: vec![
            Part::thinking("zeppelin plans"),
            Part::text("the kestrel flies"),
            Part::Call {
                id: "1".into(),
                tool: "zeppelin".into(),
                args_raw: "{\"zeppelin\": 1}".into(),
                replay: None,
            },
        ],
        stop: Stop::Tools,
        finish_reason: None,
        meta: None,
    };
    let a = s.append(root, Author::Provider, reply, vec![], 0).unwrap();
    let results = Body::Results(vec![
        ("1".into(), Outcome::ok("an osprey"), Author::Tools),
        ("2".into(), Outcome::Err("no heron".into()), Author::Tools),
    ]);
    let r = s.append(a, Author::Tools, results, vec![], 0).unwrap();
    let custom = Body::Custom {
        kind: "slot".into(),
        data: "kestrel osprey heron".into(),
    };
    s.append(r, Author::Core, custom, vec![], 0).unwrap();
    let mut index = Index::default();
    assert_eq!(find(&mut index, &s, "kestrel", None), [a]);
    assert_eq!(find(&mut index, &s, "osprey heron", None), [r]);
    assert_eq!(find(&mut index, &s, "zeppelin", None), [] as [u64; 0]);
}

#[test]
fn a_history_leaves_out_another_branch_and_follows_what_a_node_was_made_from() {
    let (mut s, c) = Session::create(None, "sys", 0);
    let root = s.at(c).unwrap();
    let old = say(&mut s, root, "the fox in the old line");
    let kept = say(&mut s, old, "a fox worth keeping");
    let aside = say(&mut s, old, "a fox on another branch");
    // A pruned line: a summary made from the old line's end, then a copy of one node.
    let derived = Provenance {
        derived_from: Some(kept),
        copied_from: None,
    };
    let summary = from(&mut s, root, "what was said before", derived);
    let copied = Provenance {
        copied_from: Some(kept),
        derived_from: None,
    };
    let copy = from(&mut s, summary, "a fox worth keeping", copied);
    let tip = say(&mut s, copy, "and a new fox");
    let mut index = Index::default();
    let mut all = find(&mut index, &s, "fox", None);
    all.sort_unstable();
    assert_eq!(all, [old, kept, aside, copy, tip]);
    // The old line through `derived_from`; `kept` once, as its copy; never `aside`.
    let mut history = find(&mut index, &s, "fox", Some(tip));
    history.sort_unstable();
    assert_eq!(history, [old, copy, tip]);
    assert_eq!(find(&mut index, &s, "fox", Some(aside)).len(), 2);
    assert_eq!(find(&mut index, &s, "fox", Some(root)), [] as [u64; 0]);
}

#[test]
fn an_index_used_before_finds_what_a_new_one_does() {
    let (mut s, c) = Session::create(None, "sys", 0);
    let mut used = Index::default();
    let mut nodes = vec![s.at(c).unwrap()];
    for i in 0..40u64 {
        // A line with side branches, and now and then a node made from an earlier one.
        let parent = nodes[usize::try_from(i * 7 % (i + 1)).unwrap()];
        let source = nodes[usize::try_from(i * 3 % (i + 1)).unwrap()];
        let from_ = match i % 5 {
            0 => Provenance {
                derived_from: Some(source),
                copied_from: None,
            },
            3 => Provenance {
                copied_from: Some(source),
                derived_from: None,
            },
            _ => Provenance::default(),
        };
        nodes.push(from(
            &mut s,
            parent,
            &format!("fox number{i} hen{}", i % 4),
            from_,
        ));
        for at in [
            nodes[nodes.len() - 1],
            nodes[usize::try_from(i * 5 % (i + 1)).unwrap()],
        ] {
            for query in ["fox", "hen1 fox", "number3"] {
                let fresh = find(&mut Index::default(), &s, query, Some(at));
                assert_eq!(
                    find(&mut used, &s, query, Some(at)),
                    fresh,
                    "{query} at {at}"
                );
            }
        }
    }
}

#[test]
fn tuning_changes_what_a_repeat_and_a_long_text_are_worth() {
    let (mut s, c) = Session::create(None, "sys", 0);
    let root = s.at(c).unwrap();
    let long = say(
        &mut s,
        root,
        "fox fox fox and a great many other words besides these",
    );
    let short = say(&mut s, long, "fox here");
    let mut index = Index::default();
    let with = |index: &mut Index, k1, b| {
        index
            .search(&s.tree, "fox", None, 10, Tuning { k1, b })
            .unwrap()
    };
    assert_eq!(with(&mut index, 1.2, 0.75), [short, long]);
    assert_eq!(with(&mut index, 1.2, 0.0), [long, short]); // length does not count
    assert_eq!(with(&mut index, 0.0, 0.0), [short, long]); // nor do repeats: equal, the newer
}

fn tried(k1: f64, b: f64, limit: usize) -> Result<Vec<u64>, SearchError> {
    let (mut s, c) = Session::create(None, "sys", 0);
    let root = s.at(c).unwrap();
    say(&mut s, root, "the fox ran");
    Index::default().search(&s.tree, "fox", None, limit, Tuning { k1, b })
}

fn refused(result: Result<Vec<u64>, SearchError>) -> String {
    match result {
        Err(e @ SearchError::Invalid { .. }) => e.to_string(),
        other => panic!("not refused: {other:?}"),
    }
}

#[test]
fn a_number_out_of_range_is_refused_with_its_name_value_and_range() {
    assert_eq!(
        refused(tried(-1.0, 0.75, 5)),
        "k1 must be finite and at least 0, not -1.0"
    );
    assert_eq!(
        refused(tried(f64::NAN, 0.75, 5)),
        "k1 must be finite and at least 0, not NaN"
    );
    assert_eq!(
        refused(tried(f64::INFINITY, 0.75, 5)),
        "k1 must be finite and at least 0, not inf"
    );
    assert_eq!(
        refused(tried(1.2, 2.0, 5)),
        "b must be from 0 to 1, not 2.0"
    );
    assert_eq!(
        refused(tried(1.2, -0.1, 5)),
        "b must be from 0 to 1, not -0.1"
    );
    assert_eq!(
        refused(tried(1.2, f64::NAN, 5)),
        "b must be from 0 to 1, not NaN"
    );
    assert_eq!(
        refused(tried(1.2, 0.75, 0)),
        "limit must be 1 or more, not 0"
    );
}

#[test]
fn the_ends_of_each_range_are_accepted() {
    for (k1, b) in [(0.0, 0.0), (0.0, 1.0), (1.2, 0.0), (1.2, 1.0), (1e9, 0.5)] {
        assert_eq!(tried(k1, b, 1).unwrap().len(), 1, "k1 {k1}, b {b}");
    }
}

#[test]
fn a_query_with_no_words_finds_nothing_and_is_not_an_error() {
    let (mut s, c) = Session::create(None, "sys", 0);
    let root = s.at(c).unwrap();
    say(&mut s, root, "the fox ran");
    for query in ["", "   ", "a 7 !"] {
        let found = Index::default().search(&s.tree, query, None, 5, Tuning::default());
        assert_eq!(found, Ok(vec![]), "{query:?}");
    }
}

#[test]
fn a_refused_number_is_refused_before_a_node_is_looked_up() {
    let (s, _) = Session::create(None, "sys", 0);
    let found = Index::default().search(&s.tree, "x", Some(999), 5, Tuning { k1: -1.0, b: 0.5 });
    assert!(matches!(
        found,
        Err(SearchError::Invalid { name: "k1", .. })
    ));
}
