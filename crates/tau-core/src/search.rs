//! Search by words (D38): BM25 over the text of a session's nodes, in memory, with no
//! dependencies and no IO.
//!
//! An [`Index`] belongs to one tree and is built from it when a search asks: the nodes it has
//! not read yet are read first, so a session that never searches pays nothing and a search pays
//! only for the nodes added since the last one. It leans on what the tree guarantees: node ids
//! are dense from 0, so a node's id is its place in every table; a node never changes and is
//! never removed, so nothing is ever taken out and the counts are exact.
//!
//! The **text** of a node is a `System` or `User` node's text, an `Assistant` node's text parts
//! (not its reasoning, not its calls) and a `Results` node's outcomes. A `Config` or `Custom`
//! node has none and is never found.
//!
//! The **words** of a text ([`words`]) are its runs of letters and digits (Unicode), lowercased,
//! without the runs of one character. There is no stemming.
//!
//! The score of a node for a query is the sum over the query's words of
//! `idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avg))`, where
//! `idf = ln((N - df + 0.5) / (df + 0.5) + 1)`. `N`, `df` and `avg` are counted over every node
//! of the session that has text, whatever part of it is searched.
//!
//! The numbers are checked first (fail early): `k1` is finite and at least 0, `b` is from 0 to 1,
//! `limit` is at least 1. Outside those the score is not a ranking: a negative `k1` or a `b`
//! above 1 can make every score 0 or less, which the search would drop and answer as "nothing
//! found". An empty query, or one with no words, is a real question with a real answer (no
//! node), not an error.
//!
//! The **history** of a node is every node reached from it by a parent, `derived_from` or
//! `copied_from`: its walk, and the walks compaction, prune and `/clear` left behind. A node
//! that was copied forward is in it once, as the copy.

use std::cmp::{Ordering, Reverse};
use std::collections::{BinaryHeap, HashMap};

use crate::tree::{Body, Error, Node, NodeId, Outcome, Part, Tree};

/// The two numbers of BM25: `k1` (how much a repeated word adds; 0 is "held or not") and `b`
/// (how much a long text is marked down; 0 is not at all, 1 is in full).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Tuning {
    pub k1: f64,
    pub b: f64,
}

impl Default for Tuning {
    fn default() -> Self {
        Self { k1: 1.2, b: 0.75 }
    }
}

/// Why a search was refused: a node that is not there, or a number outside its range.
#[derive(Debug, PartialEq)]
pub enum SearchError {
    /// `at` is not a node of the tree.
    Tree(Error),
    /// A number outside its range: the parameter, its value as written, and the range.
    Invalid {
        name: &'static str,
        value: String,
        range: &'static str,
    },
}

impl From<Error> for SearchError {
    fn from(e: Error) -> Self {
        Self::Tree(e)
    }
}

impl std::fmt::Display for SearchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Tree(e) => e.fmt(f),
            Self::Invalid { name, value, range } => {
                write!(f, "{name} must be {range}, not {value}")
            }
        }
    }
}

impl SearchError {
    /// The refusal of a `limit` below 1 (`value` as the caller gave it).
    #[must_use]
    pub fn limit(value: impl std::fmt::Display) -> Self {
        Self::Invalid {
            name: "limit",
            value: value.to_string(),
            range: "1 or more",
        }
    }
}

impl Tuning {
    /// `k1` finite and at least 0, `b` from 0 to 1 (NaN is neither).
    ///
    /// # Errors
    ///
    /// `Invalid`, naming the first number out of range.
    pub fn check(self) -> Result<(), SearchError> {
        if !(self.k1.is_finite() && self.k1 >= 0.0) {
            return Err(SearchError::Invalid {
                name: "k1",
                value: format!("{:?}", self.k1),
                range: "finite and at least 0",
            });
        }
        if !(0.0..=1.0).contains(&self.b) {
            return Err(SearchError::Invalid {
                name: "b",
                value: format!("{:?}", self.b),
                range: "from 0 to 1",
            });
        }
        Ok(())
    }
}

/// The words of `text` (the module's doc).
pub fn words(text: &str) -> impl Iterator<Item = String> + '_ {
    text.split(|c: char| !c.is_alphanumeric())
        .filter(|w| w.chars().nth(1).is_some())
        .map(str::to_lowercase)
}

/// The text of a node with this body (the module's doc); empty if it has none.
#[must_use]
pub fn text(body: &Body) -> String {
    match body {
        Body::System(text) | Body::User { text, .. } => text.clone(),
        Body::Assistant { parts, .. } => {
            let said = parts.iter().filter_map(|p| match p {
                Part::Text { text, .. } => Some(text.as_str()),
                _ => None,
            });
            said.collect::<Vec<_>>().join("\n")
        }
        Body::Results(outcomes) => {
            let said = outcomes.iter().map(|(_, outcome, _)| match outcome {
                Outcome::Ok { value, .. } => value.as_str(),
                Outcome::Err(error) => error.as_str(),
                Outcome::Interrupted => "",
            });
            said.collect::<Vec<_>>().join("\n")
        }
        Body::Config(_) | Body::Custom { .. } => String::new(),
    }
}

const IN: u8 = 1;
const COPIED: u8 = 2;

/// The words of one tree's nodes (the module's doc).
#[derive(Debug, Default)]
pub struct Index {
    /// A word's place in `held`.
    places: HashMap<String, usize>,
    /// Per word: `(node, how many times it holds the word)`, in node order.
    held: Vec<Vec<(usize, u32)>>,
    /// Per node, by id: how many words its text has; 0 for a node with none.
    lengths: Vec<u32>,
    /// The sum of `lengths`, and how many are not 0.
    total: u64,
    texts: u32,
    /// Per node, by id: `IN` if it is in the history of `marked`, `COPIED` if a node of that
    /// history was copied from it. Kept between searches: the history of a node below
    /// `marked` holds all of this, so only the nodes since are walked.
    marks: Vec<u8>,
    marked: Option<NodeId>,
    /// The search's scores (all 0.0 between searches) and the slots it wrote.
    scratch: Vec<f64>,
    touched: Vec<u32>,
}

/// A scored node, ordered best-last: by score, then by id (the newer is the better).
#[derive(Clone, Copy, Debug, PartialEq)]
struct Ranked(f64, usize);

impl Eq for Ranked {}

impl PartialOrd for Ranked {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Ranked {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0.total_cmp(&other.0).then(self.1.cmp(&other.1))
    }
}

fn place(id: NodeId) -> usize {
    usize::try_from(id).expect("a node id")
}

impl Index {
    fn add(&mut self, node: &Node) {
        let id = self.lengths.len();
        let mut counts: HashMap<String, u32> = HashMap::new();
        let mut length = 0;
        for word in words(&text(&node.body)) {
            *counts.entry(word).or_default() += 1; // rules: allow(entry): HashMap API
            length += 1;
        }
        for (word, count) in counts {
            let next = self.held.len();
            let at = *self.places.entry(word).or_insert(next); // rules: allow(entry): HashMap API
            if at == next {
                self.held.push(vec![]);
            }
            self.held[at].push((id, count));
        }
        self.lengths.push(length);
        self.total += u64::from(length);
        self.texts += u32::from(length > 0);
    }

    /// Whether `at` is `marked` or below it: then the marks kept are part of its history.
    fn below_marked(&self, tree: &Tree, at: NodeId) -> bool {
        let Some(marked) = self.marked else {
            return false;
        };
        let mut node = Some(at);
        while let Some(id) = node.filter(|id| *id > marked) {
            node = tree.node(id).ok().and_then(|n| n.parent);
        }
        node == Some(marked)
    }

    /// Mark the history of `at`.
    fn mark(&mut self, tree: &Tree, at: NodeId) {
        if !self.below_marked(tree, at) {
            self.marks.fill(0);
        }
        self.marks.resize(self.lengths.len(), 0);
        self.marked = Some(at);
        let mut pending = vec![at];
        while let Some(id) = pending.pop() {
            let mut next = tree.node(id).ok();
            // A node already marked has everything it reaches marked too.
            while let Some(node) = next.filter(|n| self.marks[place(n.id)] & IN == 0) {
                self.marks[place(node.id)] |= IN;
                if let Some(copied) = node.copied_from {
                    self.marks[place(copied)] |= COPIED;
                }
                pending.extend(node.copied_from.iter().chain(&node.derived_from));
                next = node.parent.and_then(|p| tree.node(p).ok());
            }
        }
    }

    /// The `limit` nodes of `tree` whose text best matches `query`'s words, best first; between
    /// equals, the newer node. With `at`, only nodes of its history. A node that holds none of
    /// the words is never returned.
    ///
    /// # Errors
    ///
    /// `Invalid` if `tuning` or `limit` is out of range (the module's doc); `Tree(NoSuchNode)`
    /// if `at` is not a node of `tree`.
    #[allow(clippy::cast_precision_loss)]
    pub fn search(
        &mut self,
        tree: &Tree,
        query: &str,
        at: Option<NodeId>,
        limit: usize,
        tuning: Tuning,
    ) -> Result<Vec<NodeId>, SearchError> {
        tuning.check()?;
        if limit == 0 {
            return Err(SearchError::limit(limit));
        }
        let found = self.search_scored(tree, query, at, limit, tuning)?;
        Ok(found.into_iter().map(|(node, _)| node).collect())
    }

    /// [`Index::search`] with each node's score. Scores are summed into a dense scratch kept
    /// between searches (all 0.0 between them), and only the slots a search touched are zeroed.
    #[allow(clippy::cast_precision_loss)]
    fn search_scored(
        &mut self,
        tree: &Tree,
        query: &str,
        at: Option<NodeId>,
        limit: usize,
        tuning: Tuning,
    ) -> Result<Vec<(NodeId, f64)>, Error> {
        if let Some(at) = at {
            tree.node(at)?;
        }
        for id in self.lengths.len()..tree.node_count() {
            self.add(tree.node(id as NodeId)?);
        }
        if let Some(at) = at {
            self.mark(tree, at);
        }
        let Tuning { k1, b } = tuning;
        let texts = f64::from(self.texts);
        let average = self.total as f64 / texts.max(1.0);
        let mut asked: Vec<String> = words(query).collect();
        asked.sort_unstable();
        asked.dedup();
        // Each node's score is summed in the order of `asked`, so it is bit-for-bit what a dense
        // array of all N would hold.
        let lists = asked
            .iter()
            .filter_map(|w| self.places.get(w))
            .map(|p| &self.held[*p]);
        let term = |list: &[(usize, u32)], (node, count): &(usize, u32)| {
            let rarity = {
                let holding = list.len() as f64;
                ((texts - holding + 0.5) / (holding + 0.5) + 1.0).ln()
            };
            let (count, length) = (f64::from(*count), f64::from(self.lengths[*node]));
            rarity * count * (k1 + 1.0) / (count + k1 * (1.0 - b + b * length / average))
        };
        let mut scratch = std::mem::take(&mut self.scratch);
        scratch.resize(self.lengths.len(), 0.0);
        let mut touched = std::mem::take(&mut self.touched);
        for list in lists {
            for entry in list {
                let slot = &mut scratch[entry.0];
                if *slot == 0.0 {
                    touched.push(u32::try_from(entry.0).expect("a node id"));
                }
                *slot += term(list, entry);
            }
        }
        let found = self.top(
            limit,
            at,
            touched.iter().map(|n| (*n as usize, scratch[*n as usize])),
        );
        for n in touched.drain(..) {
            scratch[n as usize] = 0.0;
        }
        self.scratch = scratch;
        self.touched = touched;
        Ok(found)
    }

    /// The best `limit` of `scored` (node, score), best first: a bounded min-heap whose root is
    /// the worst kept, so a node replaces it only if it ranks better (higher score; between
    /// equals, the newer node).
    fn top(
        &self,
        limit: usize,
        at: Option<NodeId>,
        scored: impl IntoIterator<Item = (usize, f64)>,
    ) -> Vec<(NodeId, f64)> {
        let mut best: BinaryHeap<Reverse<Ranked>> = BinaryHeap::with_capacity(limit.min(4096) + 1);
        for (node, score) in scored {
            if limit == 0 || score <= 0.0 || (at.is_some() && self.marks[node] != IN) {
                continue;
            }
            let ranked = Ranked(score, node);
            if best.len() < limit {
                best.push(Reverse(ranked));
            } else if best.peek().is_some_and(|Reverse(worst)| ranked > *worst) {
                best.pop();
                best.push(Reverse(ranked));
            }
        }
        best.into_sorted_vec() // ascending of Reverse = best first
            .into_iter()
            .map(|Reverse(Ranked(score, node))| (node as NodeId, score))
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tree::{Author, Session};
    use proptest::prelude::*;

    impl Index {
        /// The search as it was before TAU-m: a dense score per node, every match sorted.
        #[allow(clippy::cast_precision_loss)]
        fn search_dense(
            &self,
            query: &str,
            at: Option<NodeId>,
            limit: usize,
            t: Tuning,
        ) -> Vec<(NodeId, f64)> {
            let Tuning { k1, b } = t;
            let texts = f64::from(self.texts);
            let average = self.total as f64 / texts.max(1.0);
            let mut asked: Vec<String> = words(query).collect();
            asked.sort_unstable();
            asked.dedup();
            let mut scores = vec![0f64; self.lengths.len()];
            for list in asked
                .iter()
                .filter_map(|w| self.places.get(w))
                .map(|p| &self.held[*p])
            {
                let holding = list.len() as f64;
                let rarity = ((texts - holding + 0.5) / (holding + 0.5) + 1.0).ln();
                for (node, count) in list {
                    let (count, length) = (f64::from(*count), f64::from(self.lengths[*node]));
                    scores[*node] += rarity * count * (k1 + 1.0)
                        / (count + k1 * (1.0 - b + b * length / average));
                }
            }
            let mut found: Vec<(usize, f64)> = scores
                .into_iter()
                .enumerate()
                .filter(|(node, score)| *score > 0.0 && (at.is_none() || self.marks[*node] == IN))
                .collect();
            found.sort_unstable_by(|a, b| b.1.total_cmp(&a.1).then(b.0.cmp(&a.0)));
            found.truncate(limit);
            found.into_iter().map(|(n, s)| (n as NodeId, s)).collect()
        }
    }

    const VOCAB: [&str; 12] = [
        "tide", "harbour", "fox", "red", "lamp", "sail", "quay", "gull", "rope", "net", "cod",
        "salt",
    ];

    fn text_of(picks: &[usize]) -> String {
        picks
            .iter()
            .map(|i| VOCAB[*i % VOCAB.len()])
            .collect::<Vec<_>>()
            .join(" ")
    }

    proptest! {
        #![proptest_config(ProptestConfig::with_cases(40))]
        /// The sparse top-k answers exactly as the dense full sort did, scores bit for bit,
        /// over random trees (with branches, so history scope differs from session scope).
        #[test]
        fn top_k_is_the_dense_sort(
            nodes in proptest::collection::vec((0usize..1000, proptest::collection::vec(0usize..12, 0..9)), 1..120),
            queries in proptest::collection::vec(proptest::collection::vec(0usize..14, 0..5), 15),
            limits in proptest::collection::vec(0usize..40, 15),
        ) {
            let (mut s, c) = Session::create(None, "sys", 0);
            let mut ids = vec![s.at(c).unwrap()];
            for (parent, words) in &nodes {
                let parent = ids[parent % ids.len()];
                ids.push(s.append(parent, Author::Core, Body::user(text_of(words)), vec![], 0).unwrap());
            }
            let mut index = Index::default();
            let t = Tuning::default();
            for (q, limit) in queries.iter().zip(&limits) {
                // two words of 14 are not in the corpus
                let query = q.iter().map(|i| VOCAB.get(*i).copied().unwrap_or("zeppelin")).collect::<Vec<_>>().join(" ");
                for limit in [*limit, 0, 1, usize::MAX] {
                    for at in [None, Some(ids[ids.len() / 2]), Some(*ids.last().unwrap())] {
                        {
                        let new = index.search_scored(&s.tree, &query, at, limit, t).unwrap();
                        prop_assert!(index.scratch.iter().all(|x| *x == 0.0) && index.touched.is_empty());
                        let old = index.search_dense(&query, at, limit, t);
                        prop_assert_eq!(new.len(), old.len());
                        for ((n, ns), (o, os)) in new.iter().zip(&old) {
                            prop_assert_eq!(n, o);
                            prop_assert_eq!(ns.to_bits(), os.to_bits());
                        }
                        }
                    }
                }
            }
        }
    }

    /// 500 queries on each of several corpus sizes, with many ties (a 12-word vocabulary).
    #[test]
    fn top_k_is_the_dense_sort_at_several_sizes() {
        let mut x: u64 = 0x2545_F491_4F6C_DD1D;
        let mut next = move |n: usize| {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            usize::try_from(x >> 33).unwrap() % n
        };
        for size in [1usize, 7, 100, 2000] {
            let (mut s, c) = Session::create(None, "sys", 0);
            let mut ids = vec![s.at(c).unwrap()];
            for _ in 0..size {
                let parent = ids[if next(4) == 0 {
                    next(ids.len())
                } else {
                    ids.len() - 1
                }];
                let picks: Vec<usize> = (0..next(9)).map(|_| next(12)).collect();
                ids.push(
                    s.append(parent, Author::Core, Body::user(text_of(&picks)), vec![], 0)
                        .unwrap(),
                );
            }
            let mut index = Index::default();
            let t = Tuning::default();
            let mut ties = 0;
            for _ in 0..500 {
                let words: Vec<&str> = (0..next(5))
                    .map(|_| VOCAB.get(next(14)).copied().unwrap_or("zeppelin"))
                    .collect();
                let query = words.join(" ");
                let limit = [0, 1, 3, 10, 5000][next(5)];
                let at = [None, Some(ids[next(ids.len())])][next(2)];
                {
                    let new = index.search_scored(&s.tree, &query, at, limit, t).unwrap();
                    assert!(index.scratch.iter().all(|x| *x == 0.0) && index.touched.is_empty());
                    let old = index.search_dense(&query, at, limit, t);
                    assert_eq!(new.len(), old.len(), "{size} {query:?} {limit}");
                    for ((n, ns), (o, os)) in new.iter().zip(&old) {
                        assert_eq!(n, o, "{size} {query:?} {limit}");
                        assert_eq!(ns.to_bits(), os.to_bits(), "{size} {query:?} {limit}");
                    }
                    ties += new
                        .windows(2)
                        .filter(|w| w[0].1.to_bits() == w[1].1.to_bits())
                        .count();
                }
            }
            eprintln!("size {size}: 500 queries equal, {ties} adjacent ties resolved by newer-id");
        }
    }
}
