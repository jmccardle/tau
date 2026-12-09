//! TAU-a: scaling benchmark for `tau_core::search::Index` (D38). Synthetic data only.
//!
//! Run (release, two cores):
//!   taskset -c 0,1 cargo run --release -p tau-core --example search_scale -- [sizes...]
//! Prints one JSON object per size on stdout; progress on stderr.
//!
//! No external dependencies: a counting global allocator gives heap bytes, /proc gives RSS.

#![allow(unsafe_code, clippy::all, clippy::pedantic)]

use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::time::Instant;

use tau_core::search::{Index, Tuning, text};
use tau_core::tree::{Author, Body, Outcome, Part, Session, Stop};

struct Counting;
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        let p = unsafe { System.alloc(l) };
        if !p.is_null() {
            let now = LIVE.fetch_add(l.size(), Relaxed) + l.size();
            PEAK.fetch_max(now, Relaxed);
        }
        p
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        unsafe { System.dealloc(p, l) };
        LIVE.fetch_sub(l.size(), Relaxed);
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        let q = unsafe { System.realloc(p, l, n) };
        if !q.is_null() {
            if n >= l.size() {
                let now = LIVE.fetch_add(n - l.size(), Relaxed) + (n - l.size());
                PEAK.fetch_max(now, Relaxed);
            } else {
                LIVE.fetch_sub(l.size() - n, Relaxed);
            }
        }
        q
    }
}
#[global_allocator]
static A: Counting = Counting;

fn rss_kb() -> u64 {
    std::fs::read_to_string("/proc/self/status")
        .unwrap()
        .lines()
        .find_map(|l| l.strip_prefix("VmRSS:"))
        .map(|v| v.trim().trim_end_matches("kB").trim().parse().unwrap())
        .unwrap()
}

/// On-CPU time of this thread in ms (/proc schedstat), so a loaded host does not inflate it.
fn cpu_ms() -> f64 {
    let s = std::fs::read_to_string("/proc/thread-self/schedstat").unwrap();
    s.split_whitespace().next().unwrap().parse::<f64>().unwrap() / 1e6
}

struct Rng(u64);
impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
    fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

/// Zipf(1) sampler over `n` ranks via an inverse-CDF table.
struct Zipf(Vec<f64>);
impl Zipf {
    fn new(n: usize) -> Self {
        let mut acc = 0.0;
        let mut c: Vec<f64> = (1..=n)
            .map(|r| {
                acc += 1.0 / r as f64;
                acc
            })
            .collect();
        for x in &mut c {
            *x /= acc;
        }
        Self(c)
    }
    fn rank(&self, r: &mut Rng) -> usize {
        let u = r.unit();
        self.0.partition_point(|c| *c < u).min(self.0.len() - 1)
    }
}

const SYL: [&str; 24] = [
    "ta", "ro", "mi", "ken", "so", "li", "dar", "ne", "pho", "ve", "ul", "ar", "shi", "gon", "ba",
    "tri", "cu", "lex", "om", "ist", "en", "ple", "ky", "dra",
];
fn pseudo(mut n: usize) -> String {
    let mut s = String::new();
    loop {
        s.push_str(SYL[n % SYL.len()]);
        n /= SYL.len();
        if n == 0 {
            break;
        }
        n -= 1;
    }
    s
}

struct Corpus {
    prose: Vec<String>,
    code: Vec<String>,
    zp: Zipf,
    zc: Zipf,
}
impl Corpus {
    fn new() -> Self {
        let prose = (0..30_000).map(pseudo).collect();
        let kw = [
            "fn", "let", "mut", "self", "return", "match", "impl", "def", "class", "import", "if",
            "else", "for", "in", "None", "Some", "Ok", "Err", "async", "await",
        ];
        let code = (0..8_000)
            .map(|i| match i % 4 {
                0 => format!("{}_{}", pseudo(i * 7 + 1), pseudo(i * 13 + 5)),
                1 => format!("{}{}", pseudo(i + 3), i % 97),
                2 => kw[i % kw.len()].to_string(),
                _ => format!("{}::{}", pseudo(i * 3), pseudo(i * 11 + 2)),
            })
            .collect();
        Self {
            prose,
            code,
            zp: Zipf::new(30_000),
            zc: Zipf::new(8_000),
        }
    }
    fn prose_words(&self, r: &mut Rng, n: usize) -> String {
        let mut s = String::new();
        for i in 0..n {
            if i > 0 {
                s.push(if i % 14 == 13 { '.' } else { ' ' });
                if i % 14 == 13 {
                    s.push(' ');
                }
            }
            s.push_str(&self.prose[self.zp.rank(r)]);
        }
        s
    }
    fn code_lines(&self, r: &mut Rng, lines: usize) -> String {
        let mut s = String::from("```\n");
        for _ in 0..lines {
            for _ in 0..r.below(4) {
                s.push_str("    ");
            }
            for t in 0..2 + r.below(7) {
                if t > 0 {
                    s.push_str([" ", "(", ", ", " = ", ".", ") {"][r.below(6)]);
                }
                s.push_str(&self.code[self.zc.rank(r)]);
            }
            s.push_str(";\n");
        }
        s.push_str("```");
        s
    }
    /// Heavy-tailed length: median ~`med`, occasional 20x.
    fn len(r: &mut Rng, med: f64) -> usize {
        let med = med * std::env::var("TAU_A_SCALE").map_or(1.0, |v| v.parse::<f64>().unwrap());
        let g = (r.unit() + r.unit() + r.unit() - 1.5) * 2.0; // ~N(0,1)-ish
        let mut n = med * (g * 0.9).exp();
        if r.unit() < 0.03 {
            n *= 20.0;
        }
        (n as usize).clamp(3, 6000)
    }
    fn mixed(&self, r: &mut Rng, med: f64, code_share: f64) -> String {
        let n = Self::len(r, med);
        if r.unit() < code_share {
            let c = self.code_lines(r, (n / 6).max(1));
            format!("{}\n{}", self.prose_words(r, (n / 8).max(2)), c)
        } else {
            self.prose_words(r, n)
        }
    }
}

/// Appends user / assistant(text+call) / results turns until the session has `n` nodes.
fn grow(s: &mut Session, tip: &mut u64, c: &Corpus, r: &mut Rng, n: usize, call_no: &mut u64) {
    while s.tree.node_count() < n {
        let mut put = |s: &mut Session, tip: &mut u64, by, body| {
            *tip = s.append(*tip, by, body, vec![], 0).unwrap();
        };
        put(s, tip, Author::Core, Body::user(c.mixed(r, 45.0, 0.15)));
        if s.tree.node_count() >= n {
            break;
        }
        *call_no += 1;
        let id = format!("call_{call_no}");
        let parts = vec![
            Part::thinking(c.prose_words(r, 80)),
            Part::text(c.mixed(r, 120.0, 0.35)),
            Part::Call {
                id: id.clone(),
                tool: "bash".into(),
                args_raw: "{\"cmd\":\"ls\"}".into(),
                replay: None,
            },
        ];
        put(
            s,
            tip,
            Author::Core,
            Body::Assistant {
                parts,
                stop: Stop::Tools,
                finish_reason: None,
                meta: None,
            },
        );
        if s.tree.node_count() >= n {
            break;
        }
        put(
            s,
            tip,
            Author::Core,
            Body::Results(vec![(
                id,
                Outcome::ok(c.mixed(r, 150.0, 0.6)),
                Author::Core,
            )]),
        );
    }
}

fn pct(v: &mut [f64], p: f64) -> f64 {
    v.sort_by(f64::total_cmp);
    v[(((v.len() - 1) as f64) * p).round() as usize]
}

fn queries(c: &Corpus, r: &mut Rng, words: usize, count: usize, min_rank: usize) -> Vec<String> {
    (0..count)
        .map(|_| {
            (0..words)
                .map(|_| {
                    let mut k = c.zp.rank(r);
                    while k < min_rank {
                        k = c.zp.rank(r);
                    }
                    c.prose[k].clone()
                })
                .collect::<Vec<_>>()
                .join(" ")
        })
        .collect()
}

fn main() {
    let sizes: Vec<usize> = std::env::args()
        .skip(1)
        .map(|a| a.parse().unwrap())
        .collect();
    let sizes = if sizes.is_empty() {
        vec![1_000, 10_000, 50_000, 200_000]
    } else {
        sizes
    };
    let c = Corpus::new();
    let t = Tuning::default();
    for n in sizes {
        eprintln!("== {n} nodes: generating");
        let mut r = Rng(0x9E37_79B9_7F4A_7C15 ^ n as u64);
        let (mut s, cur) = Session::create("{}", "You are a coding assistant.", 0);
        let mut tip = s.at(cur).unwrap();
        let mut call_no = 0;
        grow(&mut s, &mut tip, &c, &mut r, n, &mut call_no);
        let nodes = s.tree.node_count();
        let raw: usize = (0..nodes as u64)
            .map(|i| text(&s.tree.node(i).unwrap().body).len())
            .sum();

        // Build: first search over the whole tree.
        let (rss0, heap0) = (rss_kb(), LIVE.load(Relaxed));
        PEAK.store(heap0, Relaxed);
        let mut index = Index::default();
        let (t0, cpu0) = (Instant::now(), cpu_ms());
        let first = index.search(&s.tree, "warm", None, 10, t).unwrap();
        let build_ms = t0.elapsed().as_secs_f64() * 1e3;
        let build_cpu_ms = cpu_ms() - cpu0;
        std::hint::black_box(first);
        let heap1 = LIVE.load(Relaxed);
        let (index_heap, build_peak) = (heap1 - heap0, PEAK.load(Relaxed) - heap0);
        let rss_delta = rss_kb() as i64 - rss0 as i64;

        // Queries (whole session, and history of tip).
        let mut out = format!(
            "{{\"nodes\":{nodes},\"raw_bytes\":{raw},\"build_ms\":{build_ms:.2},\"build_cpu_ms\":{build_cpu_ms:.2},\"index_heap\":{index_heap},\"build_peak_heap\":{build_peak},\"rss_delta_kb\":{rss_delta},\"ratio_heap\":{:.3},\"ratio_rss\":{:.3},\"queries\":[",
            index_heap as f64 / raw as f64,
            rss_delta as f64 * 1024.0 / raw as f64
        );
        let mut first_q = true;
        for (class, min_rank, scope) in [
            ("typical", 30, "session"),
            ("typical", 30, "history"),
            ("common", 0, "session"),
        ] {
            for words in [1usize, 3, 6] {
                if class == "common" && words != 1 {
                    continue;
                }
                let reps = if nodes >= 100_000 { 200 } else { 500 };
                let qs = queries(
                    &c,
                    &mut r,
                    words,
                    reps,
                    if class == "common" { 0 } else { min_rank },
                );
                let qs: Vec<String> = if class == "common" {
                    (0..reps).map(|_| c.prose[r.below(10)].clone()).collect()
                } else {
                    qs
                };
                let at = (scope == "history").then_some(tip);
                let mut times = vec![];
                let mut hits = 0usize;
                for q in &qs {
                    let t0 = Instant::now();
                    let f = index.search(&s.tree, q, at, 10, t).unwrap();
                    times.push(t0.elapsed().as_secs_f64() * 1e3);
                    hits += f.len();
                }
                if !first_q {
                    out.push(',');
                }
                first_q = false;
                out += &format!(
                    "{{\"class\":\"{class}\",\"scope\":\"{scope}\",\"words\":{words},\"p50_ms\":{:.3},\"p99_ms\":{:.3},\"max_ms\":{:.3},\"mean_hits\":{:.1}}}",
                    pct(&mut times, 0.5),
                    pct(&mut times, 0.99),
                    pct(&mut times, 1.0),
                    hits as f64 / qs.len() as f64
                );
            }
        }
        out.push_str("],");

        // Incremental: append 100 nodes, time the next search (reads only the new nodes) vs a bare one.
        let mut inc = vec![];
        for _ in 0..20 {
            {
                let to = s.tree.node_count() + 100;
                grow(&mut s, &mut tip, &c, &mut r, to, &mut call_no);
            }
            let t0 = Instant::now();
            std::hint::black_box(index.search(&s.tree, "warm", None, 10, t).unwrap());
            inc.push(t0.elapsed().as_secs_f64() * 1e3);
        }
        let mut idle = vec![];
        for _ in 0..50 {
            let t0 = Instant::now();
            std::hint::black_box(index.search(&s.tree, "warm", None, 10, t).unwrap());
            idle.push(t0.elapsed().as_secs_f64() * 1e3);
        }
        // History search after the tip moved: `at` is below `marked`, so only new nodes are walked.
        let mut inc_hist = vec![];
        for _ in 0..20 {
            {
                let to = s.tree.node_count() + 100;
                grow(&mut s, &mut tip, &c, &mut r, to, &mut call_no);
            }
            let t0 = Instant::now();
            std::hint::black_box(index.search(&s.tree, "warm", Some(tip), 10, t).unwrap());
            inc_hist.push(t0.elapsed().as_secs_f64() * 1e3);
        }
        out += &format!(
            "\"append100_search_ms_p50\":{:.3},\"append100_history_search_ms_p50\":{:.3},\"idle_search_ms_p50\":{:.3}}}",
            pct(&mut inc, 0.5),
            pct(&mut inc_hist, 0.5),
            pct(&mut idle, 0.5)
        );
        println!("{out}");
    }
}
