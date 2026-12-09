//! The matching engine: `difflib.SequenceMatcher` semantics on sequences of integer ids.
//!
//! The Python layer turns the elements of both sequences into ids (equal elements get equal ids)
//! and tells us which ids are junk. Everything here then has to agree with CPython's `difflib`
//! exactly, including which block wins when several are equally long:
//!
//! * `find_longest_match` returns the longest block made only of "interesting" elements
//!   (not junk, not popular). Among equally long blocks it takes the one starting earliest in
//!   `a`, then earliest in `b`. The block is then grown over popular elements, then over junk.
//! * `matching_blocks` applies that recursively to the left and to the right of each block.
//!
//! difflib finds the longest block by walking every pair of equal elements, which is quadratic
//! when elements repeat a lot (characters of a text, say). We pick per call between two methods
//! that return the same block:
//!
//! * the same pair walk (`longest_direct`), which is the cheapest when elements are mostly distinct;
//! * a suffix automaton of one window, scanned with the other (`longest_automaton`), which is
//!   linear in the window sizes however often elements repeat.

/// Id of an element of `a` that does not occur in `b` at all.
pub const ABSENT: u32 = u32::MAX;

const NONE: u32 = u32::MAX;

// What we know about an id.
const JUNK: u8 = 1;
const POPULAR: u8 = 2;
/// The element is not equal to itself (a NaN, say). Such an element can start a block, because
/// dict lookup finds it by identity, but difflib's `==` never extends a block over it.
const SELF_UNEQUAL: u8 = 4;
/// Junk and popular ids are missing from difflib's `b2j`; all the others are "interesting".
const DULL: u8 = JUNK | POPULAR;

// Cost model for choosing a method, in eighths of a nanosecond. The numbers were measured on an
// Apple M-series laptop (bench/calibrate.py prints the raw timings); the choice is not sensitive
// to their exact values, only to their order of magnitude.
/// Direct walk: per pair of equal elements, and per element of the `a` window.
const WALK_PAIR: u64 = 10;
const WALK_ELEMENT: u64 = 48;
/// Automaton with a dense table: per element built, per element scanned, and per table entry
/// to clear (`DENSE_CLEAR / 8` per state-symbol pair).
const DENSE_BUILD: u64 = 64;
const DENSE_SCAN: u64 = 32;
const DENSE_CLEAR: u64 = 3;
/// Automaton with hashed transitions.
const HASHED_BUILD: u64 = 168;
const HASHED_SCAN: u64 = 80;
/// A dense table may always have this many entries (16 MB), and more as long as it stays
/// under 32 entries per element, which is about what the hashed table costs in memory.
const DENSE_ENTRIES: u64 = 1 << 22;
const DENSE_ENTRIES_PER_ELEMENT: u64 = 32;

/// Windows on which the automaton costs at least this much (20 µs) are worth a closer look
/// before choosing: a sample of this many elements of the `a` window, about 1 µs of work.
const WORTH_SAMPLING: u64 = 160_000;
const SAMPLES: u64 = 64;

fn walk_cost(pairs: u64, wa: u64) -> u64 {
    WALK_PAIR.saturating_mul(pairs).saturating_add(WALK_ELEMENT * wa)
}

fn dense_cost(built: u64, scanned: u64, sigma: u64) -> u64 {
    DENSE_BUILD * built + DENSE_SCAN * scanned + DENSE_CLEAR * built.saturating_mul(sigma) / 4
}

fn hashed_cost(built: u64, scanned: u64) -> u64 {
    HASHED_BUILD * built + HASHED_SCAN * scanned
}

fn dense_fits(built: u64, sigma: u64) -> bool {
    (2 * built + 1).saturating_mul(sigma) <= DENSE_ENTRIES.max(DENSE_ENTRIES_PER_ELEMENT * built)
}

/// Which method `find_longest_match` uses. `Auto` is the only one meant for real use; the others
/// exist so the tests can check that every method returns the same answer.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Strategy {
    Auto,
    Direct,
    AutomatonOnB,
    AutomatonOnA,
}

/// How the automaton stores its transitions. Same remark as for [`Strategy`].
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Table {
    Auto,
    Dense,
    Hashed,
}

pub type Block = (usize, usize, usize);

pub struct Matcher {
    b: Vec<u32>,
    /// Per id: how often it occurs in `b`.
    count_b: Vec<u32>,
    /// Per id: `JUNK`, `POPULAR`, `SELF_UNEQUAL`.
    flags: Vec<u8>,
    /// Number of distinct interesting ids in `b`.
    interesting_ids: u64,
    /// Positions in `b` of each interesting id, ascending: `occ[occ_start[id]..occ_start[id + 1]]`.
    occ_start: Vec<u32>,
    occ: Vec<u32>,

    a: Vec<u32>,
    /// `a_weight[i]` = number of pairs the direct walk could visit for `a[..i]`.
    a_weight: Vec<u64>,

    pub strategy: Strategy,
    pub table: Table,

    // Scratch space, allocated on first use and kept between calls.
    available: Vec<u32>,
    row_prev: Vec<u32>,
    row_cur: Vec<u32>,
    stamp: Vec<u32>,
    local: Vec<u32>,
    epoch: u32,
    states: States,
    dense: Dense,
    hashed: Hashed,
}

impl Matcher {
    /// `b` holds ids below `n_ids`. With `autojunk`, ids that are too frequent in a `b` of 200 or
    /// more elements become "popular", as in difflib.
    pub fn new(b: Vec<u32>, n_ids: usize, junk_ids: &[u32], self_unequal_ids: &[u32], autojunk: bool) -> Result<Self, &'static str> {
        if b.len() >= u32::MAX as usize || n_ids >= u32::MAX as usize {
            return Err("sequence too long");
        }
        let mut count_b = vec![0u32; n_ids];
        for &id in &b {
            *count_b.get_mut(id as usize).ok_or("id out of range")? += 1;
        }
        let mut flags = vec![0u8; n_ids];
        for &id in junk_ids {
            *flags.get_mut(id as usize).ok_or("junk id out of range")? |= JUNK;
        }
        for &id in self_unequal_ids {
            *flags.get_mut(id as usize).ok_or("id out of range")? |= SELF_UNEQUAL;
        }
        let n = b.len();
        if autojunk && n >= 200 {
            let ntest = (n / 100 + 1) as u32;
            for id in 0..n_ids {
                if flags[id] & JUNK == 0 && count_b[id] > ntest {
                    flags[id] |= POPULAR;
                }
            }
        }

        // Occurrence lists by counting sort. While filling, `occ_start[id + 1]` is the next free
        // slot of `id`; once done it has become the end of the list, which is where it must be.
        let mut occ_start = vec![0u32; n_ids + 2];
        for id in 0..n_ids {
            occ_start[id + 2] = occ_start[id + 1] + if flags[id] & DULL == 0 { count_b[id] } else { 0 };
        }
        let mut occ = vec![0u32; occ_start[n_ids + 1] as usize];
        for (j, &id) in b.iter().enumerate() {
            if flags[id as usize] & DULL == 0 {
                let slot = &mut occ_start[id as usize + 1];
                occ[*slot as usize] = j as u32;
                *slot += 1;
            }
        }
        occ_start.pop();
        let interesting_ids = (0..n_ids).filter(|&id| flags[id] & DULL == 0 && count_b[id] > 0).count() as u64;

        Ok(Matcher {
            interesting_ids,
            available: Vec::new(),
            row_prev: Vec::new(),
            row_cur: Vec::new(),
            stamp: Vec::new(),
            local: Vec::new(),
            epoch: 0,
            b,
            count_b,
            flags,
            occ_start,
            occ,
            a: Vec::new(),
            a_weight: Vec::new(),
            strategy: Strategy::Auto,
            table: Table::Auto,
            states: States::default(),
            dense: Dense::default(),
            hashed: Hashed::default(),
        })
    }

    /// `a` holds ids below `n_ids`, or [`ABSENT`].
    pub fn set_a(&mut self, a: Vec<u32>) -> Result<(), &'static str> {
        if a.len() >= u32::MAX as usize {
            return Err("sequence too long");
        }
        let mut weight = Vec::with_capacity(a.len() + 1);
        let mut total = 0u64;
        weight.push(0);
        for &id in &a {
            if id != ABSENT {
                if id as usize >= self.flags.len() {
                    return Err("id out of range");
                }
                // Zero for junk and popular ids, whose occurrence lists are empty.
                total += u64::from(self.occ_start[id as usize + 1] - self.occ_start[id as usize]);
            }
            weight.push(total);
        }
        self.a = a;
        self.a_weight = weight;
        Ok(())
    }

    pub fn len_a(&self) -> usize {
        self.a.len()
    }

    pub fn len_b(&self) -> usize {
        self.b.len()
    }

    pub fn id_count(&self) -> usize {
        self.count_b.len()
    }

    pub fn popular_ids(&self) -> Vec<u32> {
        (0..self.flags.len() as u32).filter(|&id| self.flags[id as usize] & POPULAR != 0).collect()
    }

    #[cfg(test)]
    fn is_junk(&self, id: u32) -> bool {
        self.flags[id as usize] & JUNK != 0
    }

    #[cfg(test)]
    fn is_interesting(&self, id: u32) -> bool {
        self.flags[id as usize] & DULL == 0
    }

    /// Size of the multiset intersection of `a` and `b`: what `quick_ratio` counts.
    pub fn multiset_overlap(&mut self) -> usize {
        let a = std::mem::take(&mut self.a);
        let matches = self.multiset_overlap_with(&a);
        self.a = a;
        matches
    }

    /// The same for any `a` (ids below `id_count()`, or [`ABSENT`]), leaving the current one alone.
    pub fn multiset_overlap_with(&mut self, a: &[u32]) -> usize {
        if self.available.len() != self.count_b.len() {
            self.available.clone_from(&self.count_b);
        }
        let mut matches = 0;
        for &id in a {
            if id != ABSENT && self.available[id as usize] > 0 {
                self.available[id as usize] -= 1;
                matches += 1;
            }
        }
        // Put back what was taken, so that the next call does not have to copy all the counts.
        for &id in a {
            if id != ABSENT {
                self.available[id as usize] = self.count_b[id as usize];
            }
        }
        matches
    }

    /// difflib's `get_matching_blocks`, including the final `(len(a), len(b), 0)` sentinel.
    pub fn matching_blocks(&mut self) -> Vec<Block> {
        let (la, lb) = (self.a.len(), self.b.len());
        let mut queue = vec![(0, la, 0, lb)];
        let mut blocks: Vec<Block> = Vec::new();
        while let Some((alo, ahi, blo, bhi)) = queue.pop() {
            let (i, j, k) = self.find_longest_match(alo, ahi, blo, bhi);
            if k > 0 {
                blocks.push((i, j, k));
                if alo < i && blo < j {
                    queue.push((alo, i, blo, j));
                }
                if i + k < ahi && j + k < bhi {
                    queue.push((i + k, ahi, j + k, bhi));
                }
            }
        }
        blocks.sort_unstable();

        // Merge blocks that touch, exactly as difflib does.
        let mut merged: Vec<Block> = Vec::with_capacity(blocks.len() + 1);
        let (mut i1, mut j1, mut k1) = (0, 0, 0);
        for (i2, j2, k2) in blocks {
            if i1 + k1 == i2 && j1 + k1 == j2 {
                k1 += k2;
            } else {
                if k1 > 0 {
                    merged.push((i1, j1, k1));
                }
                (i1, j1, k1) = (i2, j2, k2);
            }
        }
        if k1 > 0 {
            merged.push((i1, j1, k1));
        }
        merged.push((la, lb, 0));
        merged
    }

    /// difflib's `find_longest_match`. Requires `alo <= ahi <= len(a)` and `blo <= bhi <= len(b)`.
    pub fn find_longest_match(&mut self, alo: usize, ahi: usize, blo: usize, bhi: usize) -> Block {
        assert!(alo <= ahi && ahi <= self.a.len() && blo <= bhi && bhi <= self.b.len());
        let (mut i, mut j, mut k) = self.longest_interesting(alo, ahi, blo, bhi);

        let (a, b, flags) = (&self.a, &self.b, &self.flags);
        // An element of `a` equals an element of `b`, as difflib's `==` sees it.
        let equal = |x: usize, y: usize| a[x] == b[y] && flags[b[y] as usize] & SELF_UNEQUAL == 0;
        let junk = |y: usize| flags[b[y] as usize] & JUNK != 0;

        // Grow over elements that are not junk: in practice the popular ones, which the search skipped.
        while i > alo && j > blo && !junk(j - 1) && equal(i - 1, j - 1) {
            (i, j, k) = (i - 1, j - 1, k + 1);
        }
        while i + k < ahi && j + k < bhi && !junk(j + k) && equal(i + k, j + k) {
            k += 1;
        }
        // Then over junk on both sides.
        while i > alo && j > blo && junk(j - 1) && equal(i - 1, j - 1) {
            (i, j, k) = (i - 1, j - 1, k + 1);
        }
        while i + k < ahi && j + k < bhi && junk(j + k) && equal(i + k, j + k) {
            k += 1;
        }
        (i, j, k)
    }

    /// The longest block of interesting elements inside the two windows; `(alo, blo, 0)` if none.
    fn longest_interesting(&mut self, alo: usize, ahi: usize, blo: usize, bhi: usize) -> Block {
        let (wa, wb) = ((ahi - alo) as u64, (bhi - blo) as u64);
        if wa == 0 || wb == 0 {
            return (alo, blo, 0);
        }
        // Upper bound on the pairs of equal interesting elements in the windows: every
        // occurrence in all of `b` of every element of the `a` window.
        let bound = (self.a_weight[ahi] - self.a_weight[alo]).min(wa.saturating_mul(wb));
        if bound == 0 {
            return (alo, blo, 0);
        }
        self.ensure_scratch();
        let on_b = wb <= wa;
        match self.strategy {
            Strategy::Auto => {}
            Strategy::Direct => return self.longest_direct(alo, ahi, blo, bhi, u64::MAX).expect("unlimited budget"),
            Strategy::AutomatonOnB => return self.longest_automaton(true, alo, ahi, blo, bhi),
            Strategy::AutomatonOnA => return self.longest_automaton(false, alo, ahi, blo, bhi),
        }

        let (built, scanned) = (wa.min(wb), wa.max(wb));
        // What the automaton costs at the very least, and at the very most.
        let at_best = dense_cost(built, scanned, 1);
        if walk_cost(bound, wa) <= at_best {
            // Elements are mostly distinct (lines of a file, typically): nothing beats the walk.
            return self.longest_direct(alo, ahi, blo, bhi, u64::MAX).expect("unlimited budget");
        }
        let automaton_cost = |sigma: u64| {
            let hashed = hashed_cost(built, scanned);
            if dense_fits(built, sigma) {
                hashed.min(dense_cost(built, scanned, sigma))
            } else {
                hashed
            }
        };
        let at_worst = automaton_cost(self.interesting_ids.min(built) + 1);

        // Elements repeat, so how many pairs are there really inside these windows? The first
        // guess costs nothing: assume the occurrences are spread evenly over `b`. On large
        // windows, where a wrong guess is expensive, sample the `a` window instead, and if
        // that leaves the answer open, spend one linear pass on counting exactly.
        let weight = self.a_weight[ahi] - self.a_weight[alo];
        let mut pairs = ((u128::from(weight) * u128::from(wb) / self.b.len() as u128) as u64).min(bound);
        let mut automaton = at_worst;
        if at_best >= WORTH_SAMPLING {
            pairs = self.sample_pairs(alo, ahi, blo, bhi, SAMPLES).min(bound);
            if walk_cost(pairs, wa) > at_best && walk_cost(pairs, wa) < at_worst {
                let (exact, sigma) = self.count_pairs(alo, ahi, blo, bhi);
                if exact == 0 {
                    return (alo, blo, 0);
                }
                pairs = exact;
                automaton = automaton_cost(sigma + 1);
            }
        }
        if walk_cost(pairs, wa) <= automaton {
            // An estimate can be wrong. Should the walk turn out to cost more than twice the
            // automaton, it gives up and we use the automaton after all, so that a bad guess
            // costs a constant factor and never brings back the quadratic behaviour.
            let budget = 2 * automaton / WALK_PAIR;
            if let Some(block) = self.longest_direct(alo, ahi, blo, bhi, budget) {
                return block;
            }
        }
        self.longest_automaton(on_b, alo, ahi, blo, bhi)
    }

    /// Estimates the pairs of equal interesting elements between the windows from evenly spaced
    /// elements of the `a` window (all of them, if there are no more than `samples`).
    fn sample_pairs(&self, alo: usize, ahi: usize, blo: usize, bhi: usize, samples: u64) -> u64 {
        let wa = (ahi - alo) as u64;
        let samples = wa.min(samples);
        let mut total = 0u64;
        for t in 0..samples {
            let id = self.a[alo + (t * wa / samples) as usize];
            if id != ABSENT {
                let list = &self.occ[self.occ_start[id as usize] as usize..self.occ_start[id as usize + 1] as usize];
                total += (list.partition_point(|&j| (j as usize) < bhi) - list.partition_point(|&j| (j as usize) < blo)) as u64;
            }
        }
        (u128::from(total) * u128::from(wa) / u128::from(samples)) as u64
    }

    fn ensure_scratch(&mut self) {
        if self.row_prev.is_empty() {
            self.row_prev.resize(self.b.len() + 1, 0);
            self.row_cur.resize(self.b.len() + 1, 0);
            self.stamp.resize(self.flags.len(), 0);
            self.local.resize(self.flags.len(), 0);
        }
    }

    fn next_epoch(&mut self) -> u32 {
        self.epoch = self.epoch.wrapping_add(1);
        if self.epoch == 0 {
            self.stamp.fill(0);
            self.epoch = 1;
        }
        self.epoch
    }

    /// The exact number of pairs of equal interesting elements between the two windows, and the
    /// number of distinct interesting elements in the `b` window. Linear in the window sizes.
    fn count_pairs(&mut self, alo: usize, ahi: usize, blo: usize, bhi: usize) -> (u64, u64) {
        let epoch = self.next_epoch();
        let mut distinct = 0u64;
        for &id in &self.b[blo..bhi] {
            let id = id as usize;
            if self.flags[id] & DULL == 0 {
                if self.stamp[id] != epoch {
                    self.stamp[id] = epoch;
                    self.local[id] = 0;
                    distinct += 1;
                }
                self.local[id] += 1;
            }
        }
        let mut pairs = 0u64;
        for &id in &self.a[alo..ahi] {
            // Only interesting ids were stamped.
            if id != ABSENT && self.stamp[id as usize] == epoch {
                pairs += u64::from(self.local[id as usize]);
            }
        }
        (pairs, distinct)
    }

    /// difflib's own walk: for each element of the `a` window, visit its occurrences in the `b`
    /// window and extend the diagonal runs. `row_prev[j]` is the run ending at `b[j - 1]`.
    ///
    /// Gives up with `None` once it would visit more than `budget` pairs.
    fn longest_direct(&mut self, alo: usize, ahi: usize, blo: usize, bhi: usize, budget: u64) -> Option<Block> {
        let (mut best_i, mut best_j, mut best) = (alo, blo, 0u32);
        let (mut prev_lo, mut prev_hi) = (0usize, 0usize);
        let mut visited = 0u64;
        let mut finished = true;
        for i in alo..ahi {
            let id = self.a[i];
            let (lo, hi) = if id == ABSENT {
                (0, 0)
            } else {
                let start = self.occ_start[id as usize] as usize;
                let list = &self.occ[start..self.occ_start[id as usize + 1] as usize];
                (start + list.partition_point(|&j| (j as usize) < blo), start + list.partition_point(|&j| (j as usize) < bhi))
            };
            visited += (hi - lo) as u64;
            if visited > budget {
                finished = false;
                break;
            }
            for &j in &self.occ[lo..hi] {
                let j = j as usize;
                let k = self.row_prev[j] + 1;
                self.row_cur[j + 1] = k;
                if k > best {
                    (best_i, best_j, best) = (i + 1 - k as usize, j + 1 - k as usize, k);
                }
            }
            // Wipe the row before last (only the cells it touched), then swap the rows.
            for &j in &self.occ[prev_lo..prev_hi] {
                self.row_prev[j as usize + 1] = 0;
            }
            std::mem::swap(&mut self.row_prev, &mut self.row_cur);
            (prev_lo, prev_hi) = (lo, hi);
        }
        for &j in &self.occ[prev_lo..prev_hi] {
            self.row_prev[j as usize + 1] = 0;
        }
        finished.then_some((best_i, best_j, best as usize))
    }

    /// Builds a suffix automaton of one window (`b`'s if `on_b`) and scans the other through it.
    fn longest_automaton(&mut self, on_b: bool, alo: usize, ahi: usize, blo: usize, bhi: usize) -> Block {
        // Number the interesting ids of the built window 1, 2, …; 0 is a separator that stands
        // for every element no block may contain, and that the scanned side never produces.
        let epoch = self.next_epoch();
        let (built, lo, hi) = if on_b { (&self.b, blo, bhi) } else { (&self.a, alo, ahi) };
        let mut sigma = 1u32;
        for &id in &built[lo..hi] {
            if id != ABSENT && self.flags[id as usize] & DULL == 0 && self.stamp[id as usize] != epoch {
                self.stamp[id as usize] = epoch;
                self.local[id as usize] = sigma;
                sigma += 1;
            }
        }
        let (flags, stamp, local) = (&self.flags, &self.stamp, &self.local);
        // Symbol of an element on the built side, and on the scanned side (`None`: cannot match).
        let built_symbol = |id: u32| if id != ABSENT && flags[id as usize] & DULL == 0 { local[id as usize] } else { 0 };
        let scan_symbol =
            |id: u32| (id != ABSENT && flags[id as usize] & DULL == 0 && stamp[id as usize] == epoch).then(|| local[id as usize]);

        let max_states = 2 * (hi - lo) + 1;
        let dense = match self.table {
            Table::Dense => true,
            Table::Hashed => false,
            Table::Auto => {
                let built = (hi - lo) as u64;
                let scanned = ((ahi - alo) + (bhi - blo)) as u64 - built;
                dense_fits(built, u64::from(sigma)) && dense_cost(built, scanned, u64::from(sigma)) <= hashed_cost(built, scanned)
            }
        };
        let symbols = built[lo..hi].iter().map(|&id| built_symbol(id));
        let (a, b, states) = (&self.a, &self.b, &mut self.states);
        if dense {
            let table = &mut self.dense;
            table.reset(max_states, sigma as usize);
            build(states, table, symbols);
            if on_b {
                scan_a(states, table, a, alo, ahi, blo, scan_symbol)
            } else {
                scan_b(states, table, b, alo, blo, bhi, scan_symbol)
            }
        } else {
            let table = &mut self.hashed;
            table.reset(max_states, sigma as usize);
            build(states, table, symbols);
            if on_b {
                scan_a(states, table, a, alo, ahi, blo, scan_symbol)
            } else {
                scan_b(states, table, b, alo, blo, bhi, scan_symbol)
            }
        }
    }
}

// ---------------------------------------------------------------------------------------------
// Suffix automaton
// ---------------------------------------------------------------------------------------------

/// State 0 is the root. `first` is the smallest position at which the state's strings end.
#[derive(Default)]
struct States {
    len: Vec<u32>,
    link: Vec<u32>,
    first: Vec<u32>,
}

impl States {
    fn add(&mut self, len: u32, first: u32) -> u32 {
        self.len.push(len);
        self.link.push(NONE);
        self.first.push(first);
        (self.len.len() - 1) as u32
    }
}

/// Transitions of the automaton. Target 0 means "none": nothing ever leads back to the root.
trait Transitions {
    fn reset(&mut self, max_states: usize, sigma: usize);
    fn get(&self, state: u32, symbol: u32) -> u32;
    fn set(&mut self, state: u32, symbol: u32, target: u32);
    /// Gives the fresh state `to` every transition of `from`.
    fn copy_all(&mut self, from: u32, to: u32);
}

#[derive(Default)]
struct Dense {
    sigma: usize,
    table: Vec<u32>,
}

impl Transitions for Dense {
    fn reset(&mut self, max_states: usize, sigma: usize) {
        self.sigma = sigma;
        self.table.clear();
        self.table.resize(max_states * sigma, 0);
    }
    #[inline]
    fn get(&self, state: u32, symbol: u32) -> u32 {
        self.table[state as usize * self.sigma + symbol as usize]
    }
    #[inline]
    fn set(&mut self, state: u32, symbol: u32, target: u32) {
        self.table[state as usize * self.sigma + symbol as usize] = target;
    }
    fn copy_all(&mut self, from: u32, to: u32) {
        let (from, to) = (from as usize * self.sigma, to as usize * self.sigma);
        self.table.copy_within(from..from + self.sigma, to);
    }
}

/// An open-addressing map from (state, symbol) to an edge, plus each state's edges as a linked
/// list so that they can be copied to a clone.
#[derive(Default)]
struct Hashed {
    keys: Vec<u64>,
    edges: Vec<u32>,
    mask: usize,
    head: Vec<u32>,
    edge_symbol: Vec<u32>,
    edge_target: Vec<u32>,
    edge_next: Vec<u32>,
}

const EMPTY: u64 = u64::MAX;

impl Hashed {
    /// The slot holding `key`, or the empty slot where it belongs. The table is never full.
    #[inline]
    fn slot(&self, key: u64) -> usize {
        let mut slot = (key.wrapping_mul(0x9E37_79B9_7F4A_7C15) >> 32) as usize & self.mask;
        while self.keys[slot] != key && self.keys[slot] != EMPTY {
            slot = (slot + 1) & self.mask;
        }
        slot
    }
}

#[inline]
fn key(state: u32, symbol: u32) -> u64 {
    u64::from(state) << 32 | u64::from(symbol)
}

impl Transitions for Hashed {
    fn reset(&mut self, max_states: usize, _sigma: usize) {
        // An automaton with s states has fewer than 1.5 s transitions: the table stays under half full.
        let capacity = (4 * max_states).next_power_of_two().max(16);
        self.mask = capacity - 1;
        self.keys.clear();
        self.keys.resize(capacity, EMPTY);
        self.edges.clear();
        self.edges.resize(capacity, 0);
        self.head.clear();
        self.head.resize(max_states, NONE);
        self.edge_symbol.clear();
        self.edge_target.clear();
        self.edge_next.clear();
    }
    #[inline]
    fn get(&self, state: u32, symbol: u32) -> u32 {
        let slot = self.slot(key(state, symbol));
        if self.keys[slot] == EMPTY {
            0
        } else {
            self.edge_target[self.edges[slot] as usize]
        }
    }
    #[inline]
    fn set(&mut self, state: u32, symbol: u32, target: u32) {
        let slot = self.slot(key(state, symbol));
        if self.keys[slot] == EMPTY {
            let edge = self.edge_symbol.len() as u32;
            self.edge_symbol.push(symbol);
            self.edge_target.push(target);
            self.edge_next.push(self.head[state as usize]);
            self.head[state as usize] = edge;
            self.keys[slot] = key(state, symbol);
            self.edges[slot] = edge;
        } else {
            self.edge_target[self.edges[slot] as usize] = target;
        }
    }
    fn copy_all(&mut self, from: u32, to: u32) {
        let mut edge = self.head[from as usize];
        while edge != NONE {
            self.set(to, self.edge_symbol[edge as usize], self.edge_target[edge as usize]);
            edge = self.edge_next[edge as usize];
        }
    }
}

/// The textbook online construction (Blumer et al.), one symbol at a time.
fn build<T: Transitions>(states: &mut States, table: &mut T, symbols: impl Iterator<Item = u32>) {
    states.len.clear();
    states.link.clear();
    states.first.clear();
    states.add(0, 0);
    let mut last = 0u32;
    for (position, symbol) in symbols.enumerate() {
        let current = states.add(states.len[last as usize] + 1, position as u32);
        let mut p = last;
        loop {
            if p == NONE {
                states.link[current as usize] = 0;
                break;
            }
            let q = table.get(p, symbol);
            if q == 0 {
                table.set(p, symbol, current);
                p = states.link[p as usize];
                continue;
            }
            if states.len[p as usize] + 1 == states.len[q as usize] {
                states.link[current as usize] = q;
            } else {
                let clone = states.add(states.len[p as usize] + 1, states.first[q as usize]);
                table.copy_all(q, clone);
                states.link[clone as usize] = states.link[q as usize];
                while p != NONE && table.get(p, symbol) == q {
                    table.set(p, symbol, clone);
                    p = states.link[p as usize];
                }
                states.link[q as usize] = clone;
                states.link[current as usize] = clone;
            }
            break;
        }
        last = current;
    }
}

/// Feeds one symbol to the automaton: afterwards `state` holds the longest suffix of the text
/// read so far that occurs in the built window, and `len` is its length.
#[inline]
fn step<T: Transitions>(states: &States, table: &T, state: &mut u32, len: &mut u32, symbol: u32) {
    loop {
        let next = table.get(*state, symbol);
        if next != 0 {
            *state = next;
            *len += 1;
            return;
        }
        if *state == 0 {
            *len = 0;
            return;
        }
        *state = states.link[*state as usize];
        *len = states.len[*state as usize];
    }
}

/// Automaton of the `b` window, scanned with the `a` window. Going through `a` from the left,
/// the first position where the run reaches a new maximum is the block starting earliest in `a`;
/// the state's `first` is its earliest occurrence in `b`.
fn scan_a<T: Transitions>(
    states: &States,
    table: &T,
    a: &[u32],
    alo: usize,
    ahi: usize,
    blo: usize,
    symbol_of: impl Fn(u32) -> Option<u32>,
) -> Block {
    let (mut state, mut len) = (0u32, 0u32);
    let mut best = (alo, blo, 0usize);
    for (i, &id) in a.iter().enumerate().take(ahi).skip(alo) {
        let Some(symbol) = symbol_of(id) else {
            (state, len) = (0, 0);
            continue;
        };
        step(states, table, &mut state, &mut len, symbol);
        if len as usize > best.2 {
            let b_end = blo + states.first[state as usize] as usize;
            best = (i + 1 - len as usize, b_end + 1 - len as usize, len as usize);
        }
    }
    best
}

/// Automaton of the `a` window, scanned with the `b` window. Every longest block shows up at its
/// end in `b` with `first` = its earliest end in `a`, so we keep the longest run, then the
/// smallest `first`, then the earliest position in `b`.
fn scan_b<T: Transitions>(
    states: &States,
    table: &T,
    b: &[u32],
    alo: usize,
    blo: usize,
    bhi: usize,
    symbol_of: impl Fn(u32) -> Option<u32>,
) -> Block {
    let (mut state, mut len) = (0u32, 0u32);
    let (mut best_len, mut best_a_end, mut best_b_end) = (0u32, 0u32, 0usize);
    for (j, &id) in b.iter().enumerate().take(bhi).skip(blo) {
        let Some(symbol) = symbol_of(id) else {
            (state, len) = (0, 0);
            continue;
        };
        step(states, table, &mut state, &mut len, symbol);
        let a_end = states.first[state as usize];
        if len > best_len || (len == best_len && len > 0 && a_end < best_a_end) {
            (best_len, best_a_end, best_b_end) = (len, a_end, j);
        }
    }
    if best_len == 0 {
        return (alo, blo, 0);
    }
    let len = best_len as usize;
    (alo + best_a_end as usize + 1 - len, best_b_end + 1 - len, len)
}

// ---------------------------------------------------------------------------------------------
// Tests: every method against a line-by-line port of difflib on random id sequences.
// ---------------------------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    /// difflib.SequenceMatcher.find_longest_match, transcribed as literally as possible
    /// (loops included, hence the lint).
    #[allow(clippy::needless_range_loop)]
    fn reference_longest(m: &Matcher, alo: usize, ahi: usize, blo: usize, bhi: usize) -> Block {
        let (a, b) = (&m.a, &m.b);
        let (mut besti, mut bestj, mut bestsize) = (alo, blo, 0usize);
        let mut j2len = std::collections::HashMap::<usize, usize>::new();
        for i in alo..ahi {
            let mut newj2len = std::collections::HashMap::new();
            if a[i] != ABSENT && m.is_interesting(a[i]) {
                for j in 0..b.len() {
                    if b[j] != a[i] {
                        continue;
                    }
                    if j < blo {
                        continue;
                    }
                    if j >= bhi {
                        break;
                    }
                    let k = if j > 0 { j2len.get(&(j - 1)).copied().unwrap_or(0) } else { 0 } + 1;
                    newj2len.insert(j, k);
                    if k > bestsize {
                        (besti, bestj, bestsize) = (i + 1 - k, j + 1 - k, k);
                    }
                }
            }
            j2len = newj2len;
        }
        let eq = |x: usize, y: usize| a[x] == b[y] && m.flags[b[y] as usize] & SELF_UNEQUAL == 0;
        let isbjunk = |y: usize| m.is_junk(b[y]);
        while besti > alo && bestj > blo && !isbjunk(bestj - 1) && eq(besti - 1, bestj - 1) {
            (besti, bestj, bestsize) = (besti - 1, bestj - 1, bestsize + 1);
        }
        while besti + bestsize < ahi && bestj + bestsize < bhi && !isbjunk(bestj + bestsize) && eq(besti + bestsize, bestj + bestsize) {
            bestsize += 1;
        }
        while besti > alo && bestj > blo && isbjunk(bestj - 1) && eq(besti - 1, bestj - 1) {
            (besti, bestj, bestsize) = (besti - 1, bestj - 1, bestsize + 1);
        }
        while besti + bestsize < ahi && bestj + bestsize < bhi && isbjunk(bestj + bestsize) && eq(besti + bestsize, bestj + bestsize) {
            bestsize += 1;
        }
        (besti, bestj, bestsize)
    }

    fn reference_blocks(m: &Matcher) -> Vec<Block> {
        let (la, lb) = (m.a.len(), m.b.len());
        let mut queue = vec![(0, la, 0, lb)];
        let mut blocks = Vec::new();
        while let Some((alo, ahi, blo, bhi)) = queue.pop() {
            let (i, j, k) = reference_longest(m, alo, ahi, blo, bhi);
            if k > 0 {
                blocks.push((i, j, k));
                if alo < i && blo < j {
                    queue.push((alo, i, blo, j));
                }
                if i + k < ahi && j + k < bhi {
                    queue.push((i + k, ahi, j + k, bhi));
                }
            }
        }
        blocks.sort();
        let mut out = Vec::new();
        let (mut i1, mut j1, mut k1) = (0, 0, 0);
        for (i2, j2, k2) in blocks {
            if i1 + k1 == i2 && j1 + k1 == j2 {
                k1 += k2;
            } else {
                if k1 > 0 {
                    out.push((i1, j1, k1));
                }
                (i1, j1, k1) = (i2, j2, k2);
            }
        }
        if k1 > 0 {
            out.push((i1, j1, k1));
        }
        out.push((la, lb, 0));
        out
    }

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
        }
        fn below(&mut self, n: usize) -> usize {
            (self.next() % n as u64) as usize
        }
    }

    /// A random pair of related sequences plus junk and self-unequal ids.
    fn random_matcher(rng: &mut Rng, max_len: usize) -> Matcher {
        let n_ids = [1, 2, 3, 4, 8, 30, 300][rng.below(7)];
        let lb = rng.below(max_len + 1);
        let b: Vec<u32> = (0..lb).map(|_| rng.below(n_ids) as u32).collect();
        // `a`: usually an edited copy of `b`, sometimes unrelated, with a few absent elements.
        let mut a: Vec<u32> =
            if rng.below(4) == 0 { (0..rng.below(max_len + 1)).map(|_| rng.below(n_ids) as u32).collect() } else { b.clone() };
        for _ in 0..rng.below(8) {
            let at = rng.below(a.len() + 1);
            match rng.below(5) {
                0 => a.insert(at, rng.below(n_ids) as u32),
                1 if at < a.len() => {
                    a.remove(at);
                }
                2 if at < a.len() => a[at] = rng.below(n_ids) as u32,
                3 if at < a.len() => a[at] = ABSENT,
                4 if at < a.len() => {
                    // Move a chunk to the end.
                    let end = (at + rng.below(20)).min(a.len());
                    let chunk: Vec<u32> = a.drain(at..end).collect();
                    a.extend(chunk);
                }
                _ => {}
            }
        }
        let pick = |rng: &mut Rng, one_in: usize| -> Vec<u32> { (0..n_ids as u32).filter(|_| rng.below(one_in) == 0).collect() };
        let junk = if rng.below(3) == 0 { pick(rng, 4) } else { Vec::new() };
        let self_unequal = if rng.below(6) == 0 { pick(rng, 5) } else { Vec::new() };
        let mut m = Matcher::new(b, n_ids, &junk, &self_unequal, rng.below(2) == 0).unwrap();
        m.set_a(a).unwrap();
        m
    }

    const METHODS: [(Strategy, Table); 6] = [
        (Strategy::Auto, Table::Auto),
        (Strategy::Direct, Table::Auto),
        (Strategy::AutomatonOnB, Table::Dense),
        (Strategy::AutomatonOnB, Table::Hashed),
        (Strategy::AutomatonOnA, Table::Dense),
        (Strategy::AutomatonOnA, Table::Hashed),
    ];

    #[test]
    fn every_method_matches_difflib_on_random_windows() {
        let mut rng = Rng(0xD1FF_0001);
        for round in 0..6_000 {
            let mut m = random_matcher(&mut rng, if round % 20 == 0 { 400 } else { 60 });
            let (la, lb) = (m.len_a(), m.len_b());
            for _ in 0..4 {
                let (alo, blo) = (rng.below(la + 1), rng.below(lb + 1));
                let (ahi, bhi) = (alo + rng.below(la - alo + 1), blo + rng.below(lb - blo + 1));
                let (alo, ahi, blo, bhi) = if rng.below(3) == 0 { (0, la, 0, lb) } else { (alo, ahi, blo, bhi) };
                let want = reference_longest(&m, alo, ahi, blo, bhi);
                for (strategy, table) in METHODS {
                    (m.strategy, m.table) = (strategy, table);
                    let got = m.find_longest_match(alo, ahi, blo, bhi);
                    assert_eq!(
                        got, want,
                        "round {round} {strategy:?}/{table:?} window ({alo},{ahi},{blo},{bhi})\na={:?}\nb={:?}",
                        m.a, m.b
                    );
                }
            }
        }
    }

    #[test]
    fn every_method_gives_difflibs_matching_blocks() {
        let mut rng = Rng(0xD1FF_0002);
        for round in 0..3_000 {
            let mut m = random_matcher(&mut rng, if round % 25 == 0 { 700 } else { 80 });
            let want = reference_blocks(&m);
            for (strategy, table) in METHODS {
                (m.strategy, m.table) = (strategy, table);
                assert_eq!(m.matching_blocks(), want, "round {round} {strategy:?}/{table:?}\na={:?}\nb={:?}", m.a, m.b);
            }
        }
    }

    #[test]
    fn autojunk_marks_popular_ids_like_difflib() {
        // 200 elements: ntest = 200 / 100 + 1 = 3, and an id is popular with more than 3 occurrences.
        let mut b: Vec<u32> = (0..193).collect();
        b.extend([500, 500, 500, 500]); // 4 occurrences: popular
        b.extend([501, 501, 501]); // 3 occurrences: not popular
        assert_eq!(b.len(), 200);
        assert_eq!(Matcher::new(b.clone(), 1100, &[], &[], true).unwrap().popular_ids(), vec![500]);
        // 199 elements: autojunk does not apply. Junk ids are never popular. And it can be switched off.
        assert!(Matcher::new(b[1..].to_vec(), 1100, &[], &[], true).unwrap().popular_ids().is_empty());
        assert!(Matcher::new(b.clone(), 1100, &[500], &[], true).unwrap().popular_ids().is_empty());
        assert!(Matcher::new(b.clone(), 1100, &[], &[], false).unwrap().popular_ids().is_empty());
        // 300 elements: ntest = 4, so 4 occurrences are no longer enough, but 5 are.
        b.extend(1000..1100);
        assert_eq!(b.len(), 300);
        assert!(Matcher::new(b.clone(), 1100, &[], &[], true).unwrap().popular_ids().is_empty());
        b[0] = 500;
        assert_eq!(Matcher::new(b, 1100, &[], &[], true).unwrap().popular_ids(), vec![500]);
    }

    #[test]
    fn overlap_counts_like_quick_ratio() {
        let mut m = Matcher::new(vec![0, 0, 1, 2, 2, 2], 3, &[0], &[], false).unwrap();
        m.set_a(vec![0, 0, 0, 2, ABSENT, 1, 1]).unwrap();
        assert_eq!(m.multiset_overlap(), 2 + 1 + 1);
        assert_eq!(m.multiset_overlap(), 2 + 1 + 1);
        assert_eq!(m.multiset_overlap_with(&[2, 2, 2, 2, ABSENT]), 3);
        assert_eq!(m.multiset_overlap_with(&[]), 0);
        assert_eq!(m.multiset_overlap(), 2 + 1 + 1);
    }

    #[test]
    fn rejects_ids_out_of_range() {
        assert!(Matcher::new(vec![0, 3], 3, &[], &[], false).is_err());
        assert!(Matcher::new(vec![0], 1, &[1], &[], false).is_err());
        let mut m = Matcher::new(vec![0, 1], 2, &[], &[], false).unwrap();
        assert!(m.set_a(vec![2]).is_err());
        assert!(m.set_a(vec![ABSENT, 1]).is_ok());
    }

    #[test]
    fn the_walk_gives_up_on_budget_and_leaves_no_trace() {
        let mut rng = Rng(0xD1FF_0004);
        for round in 0..2_000 {
            let mut m = random_matcher(&mut rng, 120);
            let (la, lb) = (m.len_a(), m.len_b());
            if la == 0 || lb == 0 {
                continue;
            }
            m.ensure_scratch();
            let (pairs, _) = m.count_pairs(0, la, 0, lb);
            let exact =
                (0..la).flat_map(|i| (0..lb).map(move |j| (i, j))).filter(|&(i, j)| m.a[i] == m.b[j] && m.is_interesting(m.b[j])).count()
                    as u64;
            assert_eq!(pairs, exact, "round {round}");
            assert_eq!(
                m.sample_pairs(0, la.min(SAMPLES as usize), 0, lb, SAMPLES),
                (0..la.min(SAMPLES as usize))
                    .flat_map(|i| (0..lb).map(move |j| (i, j)))
                    .filter(|&(i, j)| m.a[i] == m.b[j] && m.is_interesting(m.b[j]))
                    .count() as u64
            );
            let want = m.longest_direct(0, la, 0, lb, u64::MAX).unwrap();
            // Exactly enough budget succeeds; one less gives up; and afterwards nothing is left behind.
            assert_eq!(m.longest_direct(0, la, 0, lb, pairs), Some(want), "round {round}");
            if pairs > 0 {
                let budget = rng.below(pairs as usize) as u64;
                assert_eq!(m.longest_direct(0, la, 0, lb, budget), None, "round {round}");
                assert!(m.row_prev.iter().chain(&m.row_cur).all(|&cell| cell == 0), "round {round}");
                assert_eq!(m.longest_direct(0, la, 0, lb, u64::MAX), Some(want), "round {round}");
            }
            // Counting once more, on another window, after an automaton has used the same scratch space.
            m.longest_automaton(round % 2 == 0, 0, la, 0, lb);
            let (alo, blo) = (rng.below(la), rng.below(lb));
            let (ahi, bhi) = (alo + rng.below(la - alo + 1), blo + rng.below(lb - blo + 1));
            let equal_pairs = (alo..ahi)
                .flat_map(|i| (blo..bhi).map(move |j| (i, j)))
                .filter(|&(i, j)| m.a[i] == m.b[j] && m.is_interesting(m.b[j]))
                .count() as u64;
            let mut distinct: Vec<u32> = m.b[blo..bhi].iter().copied().filter(|&id| m.is_interesting(id)).collect();
            distinct.sort_unstable();
            distinct.dedup();
            assert_eq!(m.count_pairs(alo, ahi, blo, bhi), (equal_pairs, distinct.len() as u64), "round {round}");
        }
    }

    #[test]
    fn scratch_space_is_clean_between_calls() {
        // Many windows on one matcher, alternating methods: a stale row or table would show up here.
        let mut rng = Rng(0xD1FF_0003);
        let mut m = random_matcher(&mut rng, 300);
        while m.len_a() < 50 || m.len_b() < 50 {
            m = random_matcher(&mut rng, 300);
        }
        for round in 0..3_000 {
            let (la, lb) = (m.len_a(), m.len_b());
            let (alo, blo) = (rng.below(la), rng.below(lb));
            let (ahi, bhi) = (alo + rng.below(la - alo + 1), blo + rng.below(lb - blo + 1));
            (m.strategy, m.table) = METHODS[rng.below(METHODS.len())];
            assert_eq!(m.find_longest_match(alo, ahi, blo, bhi), reference_longest(&m, alo, ahi, blo, bhi), "round {round}");
        }
    }
}
