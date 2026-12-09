//! Native core of `fast_difflib`.
//!
//! `engine` holds the algorithm, `chars` numbers the characters of a `str`, and the rest of this
//! file is the thin layer Python talks to.

#[forbid(unsafe_code)]
pub mod chars;
#[forbid(unsafe_code)]
pub mod engine;

#[cfg(feature = "python")]
#[pyo3::pymodule]
mod _core {
    use crate::chars::CharIds;
    use crate::engine::{self, Block, ABSENT};
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;

    /// A `b` sequence prepared for matching, together with the current `a`.
    ///
    /// Sequences come in as a `str`, as `bytes`, or as ids: the raw bytes of an array of
    /// native 32-bit unsigned integers, where equal elements have equal ids.
    #[pyclass]
    struct Matcher {
        engine: engine::Matcher,
        /// Set when `b` came in as a `str`.
        chars: Option<CharIds>,
        blocks: Option<Vec<Block>>,
    }

    fn invalid(message: &'static str) -> PyErr {
        PyValueError::new_err(message)
    }

    #[allow(clippy::manual_is_multiple_of)] // `is_multiple_of` needs Rust 1.87; this crate builds with 1.86
    fn ids(raw: &[u8]) -> PyResult<Vec<u32>> {
        if raw.len() % 4 != 0 {
            return Err(invalid("ids must be 4 bytes each"));
        }
        Ok(raw.chunks_exact(4).map(|c| u32::from_ne_bytes([c[0], c[1], c[2], c[3]])).collect())
    }

    impl Matcher {
        fn set_a(&mut self, a: Vec<u32>) -> PyResult<()> {
            self.blocks = None;
            self.engine.set_a(a).map_err(invalid)
        }

        fn blocks(&mut self) -> &[Block] {
            let engine = &mut self.engine;
            self.blocks.get_or_insert_with(|| engine.matching_blocks())
        }
    }

    #[pymethods]
    impl Matcher {
        #[staticmethod]
        fn from_str(b: &str, junk: &str, autojunk: bool) -> PyResult<Self> {
            let mut chars = CharIds::default();
            let b = chars.number(b);
            let junk: Vec<u32> = junk.chars().filter_map(|c| chars.get(c)).collect();
            let engine = engine::Matcher::new(b, chars.len(), &junk, &[], autojunk).map_err(invalid)?;
            Ok(Matcher { engine, chars: Some(chars), blocks: None })
        }

        #[staticmethod]
        fn from_bytes(b: &[u8], junk: &[u8], autojunk: bool) -> PyResult<Self> {
            let b = b.iter().map(|&byte| u32::from(byte)).collect();
            let junk: Vec<u32> = junk.iter().map(|&byte| u32::from(byte)).collect();
            let engine = engine::Matcher::new(b, 256, &junk, &[], autojunk).map_err(invalid)?;
            Ok(Matcher { engine, chars: None, blocks: None })
        }

        #[staticmethod]
        fn from_ids(b: &[u8], n_ids: usize, junk: &[u8], self_unequal: &[u8], autojunk: bool) -> PyResult<Self> {
            let engine = engine::Matcher::new(ids(b)?, n_ids, &ids(junk)?, &ids(self_unequal)?, autojunk).map_err(invalid)?;
            Ok(Matcher { engine, chars: None, blocks: None })
        }

        fn set_a_str(&mut self, a: &str) -> PyResult<()> {
            let chars = self.chars.as_ref().ok_or_else(|| invalid("b was not given as a str"))?;
            let a = chars.lookup(a, ABSENT);
            self.set_a(a)
        }

        fn set_a_bytes(&mut self, a: &[u8]) -> PyResult<()> {
            if self.chars.is_some() || self.engine.id_count() != 256 {
                return Err(invalid("b was not given as bytes"));
            }
            self.set_a(a.iter().map(|&byte| u32::from(byte)).collect())
        }

        fn set_a_ids(&mut self, a: &[u8]) -> PyResult<()> {
            let a = ids(a)?;
            self.set_a(a)
        }

        /// For a `str` matcher: its distinct characters, in id order.
        fn symbols(&self) -> PyResult<String> {
            let chars = self.chars.as_ref().ok_or_else(|| invalid("b was not given as a str"))?;
            Ok(chars.chars().iter().collect())
        }

        /// Ids that autojunk classified as popular.
        fn popular(&self) -> Vec<u32> {
            self.engine.popular_ids()
        }

        fn find_longest_match(&mut self, alo: usize, ahi: usize, blo: usize, bhi: usize) -> PyResult<Block> {
            if !(alo <= ahi && ahi <= self.engine.len_a() && blo <= bhi && bhi <= self.engine.len_b()) {
                return Err(invalid("window out of range"));
            }
            Ok(self.engine.find_longest_match(alo, ahi, blo, bhi))
        }

        /// Same triples as `difflib`'s `get_matching_blocks`, sentinel included.
        fn matching_blocks(&mut self) -> Vec<Block> {
            self.blocks().to_vec()
        }

        /// Total size of the matching blocks: the `M` in `ratio() = 2 M / T`.
        fn matched(&mut self) -> usize {
            self.blocks().iter().map(|block| block.2).sum()
        }

        /// Size of the multiset intersection of `a` and `b`: the `M` of `quick_ratio()`.
        fn overlap(&mut self) -> usize {
            self.engine.multiset_overlap()
        }

        /// The same for a `str` that is not (and does not become) the current `a`.
        fn overlap_str(&mut self, a: &str) -> PyResult<usize> {
            let chars = self.chars.as_ref().ok_or_else(|| invalid("b was not given as a str"))?;
            let a = chars.lookup(a, ABSENT);
            Ok(self.engine.multiset_overlap_with(&a))
        }

        /// Test hook: force one search method (0 automatic, 1 pair walk, 2 automaton of `b`,
        /// 3 automaton of `a`) and one transition table (0 automatic, 1 dense, 2 hashed).
        fn _force(&mut self, strategy: u8, table: u8) -> PyResult<()> {
            self.engine.strategy = match strategy {
                0 => engine::Strategy::Auto,
                1 => engine::Strategy::Direct,
                2 => engine::Strategy::AutomatonOnB,
                3 => engine::Strategy::AutomatonOnA,
                _ => return Err(invalid("unknown strategy")),
            };
            self.engine.table = match table {
                0 => engine::Table::Auto,
                1 => engine::Table::Dense,
                2 => engine::Table::Hashed,
                _ => return Err(invalid("unknown table")),
            };
            self.blocks = None;
            Ok(())
        }
    }
}
