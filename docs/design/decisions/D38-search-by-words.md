# D38: Search by words (`Tree.search`, and the `recall` built-in)

**Status:** proposed 2026-12-08; built on branch `code-mode`, awaiting review. Replaces D35 §5
(`recall` as a part of code mode, scored in Python).
Companion: the guide, `docs/guide/built-ins.md` ("Search the session by keyword").

## Context

D35 gave code mode a `recall` tool: BM25 written in Python, which read and split the text of
every node in scope on every call. Two things were wrong with where it sat.

- Search is not code mode. A person who will not let a model run Python in the driver's process
  may still want it to find what was said two compactions ago.
- It cost the whole session's text per query (and, until 2026-12-08, a count that was redone
  for every node scored: 4.3 s for one query over 5,000 nodes).

An experiment the same day (akb #765, "treelog-mini") compared an in-memory BM25 of about 120
lines of Rust, with no dependencies, against tantivy on session-shaped trees of 500 to 50,000
nodes: faster at every size (35 to 60 times on a walk), 96 to 98% the same top ten. It works
because of what the tree already guarantees: ids dense from 0, nodes that never change, one
parent each.

John, 2026-12-08: "Search itself is something of a special use case, it enables and simplifies
a LOT of potential tools and behaviors to make it built-in ... tight enough ... to accept into
the core."

## Decision

### 1. An index in core, built when a search asks

`tau_core::search::Index` holds, for one tree, each word's nodes and counts, and each node's
length. It has no IO and no dependencies. Nothing writes to it as nodes are added:
`Index::search` first reads the nodes added since it last looked, so

- a session that never searches pays nothing, in time or memory;
- the first search reads every node (8 ms for a real session of 476 nodes and 455 kB of text);
- a later one reads only the new nodes, then costs the query's words (microseconds at that
  size);
- nothing is saved: a session opened from disk builds it again at its first search, from the
  same nodes, so it finds the same.

The tree itself (`tree::Tree`) is unchanged and still compares equal by its nodes. The binding
keeps one index beside each open session, under a lock of its own.

### 2. What is found

**The text of a node** is a `System` or `User` node's text, an `Assistant` node's text parts
(not its reasoning, not its calls), and a `Results` node's outcomes. A `Config` or `Custom` node
has none.

- So a slot (D35 §3) and a script's logged calls are not found by their words. They are what a
  model never read: a script's answer is on the walk and is found; what the script read on the
  way is read by id from the nodes beside that reply. Searching them would return text the
  conversation never held.
- Core needs no extension to say what a node's words are.

**A word** is a run of letters and digits (Unicode), lowercased; a run of one character is
dropped. No stemming. `tide_table` is two words; `東京` is one.

### 3. The score: the contract with JMFTS

For a query, a node scores the sum over the query's words of

    idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avg))
    idf = ln((N - df + 0.5) / (df + 0.5) + 1)

`N` (nodes with text), `df` (nodes holding the word) and `avg` (mean length) are counted over
the whole session, whatever part is searched. Best first; between equals, the newer node. A
node that holds none of the words is never returned.

`k1 = 1.2`, `b = 0.75` unless the caller says otherwise. `k1` must be finite and at least 0, `b`
from 0 to 1 and `limit` 1 or more; a search outside them is refused (`ValueError`, naming the
parameter, its value and its range) rather than answering `[]`, since a negative `k1` or a `b`
above 1 can score every node 0 or less, and an unrefused `[]` reads as "nothing found". A query
with no words is not refused: it finds nothing. They enter at query time: changing
them needs no rebuild.

The words, the formula, its defaults and whole-session counts are meant to be shared with JMFTS
(tantivy, on disk), so the two can be held to one corpus of expected rankings. That corpus is
not written yet.

### 4. The part searched: a node's history

`Tree.search(query, at, limit, k1, b)` returns node ids. Without `at`, every node. With it, the
**history** of `at`: every node reached from it by a parent, `derived_from` or `copied_from`,
which is its walk and the walks that compaction, prune and `/clear` left behind. A node that
was copied forward is in it once, as the copy. A side branch and a sub-agent's branch are not
in it.

The index keeps the history it marked last. All three links point at older nodes and a node's
history never changes, so when the next search is from the same node or one below it, only the
nodes since are walked; from anywhere else it is marked afresh.

### 5. `Recall`, a built-in of its own

`tau.Recall`, key `recall`, off by default, one tool:

- `recall(query, scope, limit)`: `scope` is `history` (of the calling reply) or `session`. It
  answers one line per node, `node ID (kind): excerpt`, and leaves out the reply that makes the
  call, which holds the query's words too.
- Options `k1` and `b` (`extensions.recall`), checked when read, by the rules `Tree.search`
  holds its own arguments to (section 3).

In a script (D35), `recall(...)` exists where the tool is offered, is called through the tool's
hooks as any tool is, and answers a list of node ids, not the listing. `store` and `slots` stay
with code mode; `slots[id]` reads every id `recall` answers, in either scope and from any cursor
(D35 §2).

## Consequences

- One new public method (`Tree.search`) and one new public name (`Recall`). Any extension or
  frontend can search; none has to.
- `code` no longer brings `recall`: turn `recall` on as well.
- A slot is found by its id only. The `store` call's answer, on the walk, carries the id.
- Rankings differ from D35's: other defaults (`k1` was 1.5), whole-session counts, no
  one-character words, and `_` no longer part of a word.
- A long text written without spaces (Chinese, Japanese) is one word per run, as before.
- Memory, once a search has been made: about 1.5 to 3 times the session's text (#765's
  estimate, not measured here).

## Not decided

- Stemming (#765: 1 to 5 points of recall@100 on BEIR, per engine).
- The shared corpus of expected rankings, and where it lives.
- Scores in the answer, for a caller that wants a threshold.
- Phrases, and a search of one kind of node only.
- Nothing bounds the index; #765 expects tantivy to win whole-session queries past 50,000
  nodes, which no session here approaches.
