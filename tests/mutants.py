"""Tests for the tests: plant one bug at a time and expect the test suite to notice.

    python tests/mutants.py            # everything (several minutes)
    python tests/mutants.py rust       # only the Rust engine (runs `cargo test`)
    python tests/mutants.py python     # only the Python layer (runs the unittest suite)

Each "mutant" is a one-line change that makes the code wrong in a specific way: a tie broken
the other way, an off-by-one in the autojunk threshold, a cache that is not reset. A mutant the
tests do not catch points at a hole in the tests. The source is put back after every mutant,
also when interrupted.
"""

import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = "src/engine.rs"
CHARS = "src/chars.rs"
MATCHER = "python/fast_difflib/_matcher.py"
INIT = "python/fast_difflib/__init__.py"

# (file, original text, replacement, what goes wrong). The first occurrence is replaced.
RUST = [
    (ENGINE, "if len as usize > best.2 {", "if len as usize >= best.2 {", "automaton of b: ties go to the later block in a"),
    (ENGINE, "a_end < best_a_end) {", "a_end <= best_a_end) {", "automaton of a: ties go to the later block in b"),
    (ENGINE, "if len > best_len || (len == best_len && len > 0 && a_end < best_a_end) {", "if len > best_len {", "automaton of a: ties in a ignored"),
    (ENGINE, "states.add(states.len[p as usize] + 1, states.first[q as usize]);", "states.add(states.len[p as usize] + 1, position as u32);", "cloned state forgets its first occurrence"),
    (ENGINE, "        *len = states.len[*state as usize];\n", "", "match length not shortened along a suffix link"),
    (ENGINE, "states.link[clone as usize] = states.link[q as usize];", "states.link[clone as usize] = 0;", "cloned state gets the wrong suffix link"),
    (ENGINE, "if states.len[p as usize] + 1 == states.len[q as usize] {", "if true {", "states are never cloned"),
    (ENGINE, "        self.table.copy_within(from..from + self.sigma, to);\n", "        let _ = to;\n", "dense table: clone gets no transitions"),
    (ENGINE, "            self.set(to, self.edge_symbol[edge as usize], self.edge_target[edge as usize]);\n", "            let _ = to;\n", "hashed table: clone gets no transitions"),
    (ENGINE, "{ local[id as usize] } else { 0 };", "{ local[id as usize] } else { 1 };", "junk is not a separator in the automaton"),
    (ENGINE, " && stamp[id as usize] == epoch).then(|| local[id as usize])", ").then(|| local[id as usize])", "symbols numbered for an earlier window are reused"),
    (ENGINE, "while i > alo && j > blo && !junk(j - 1) && equal(i - 1, j - 1) {", "while i > alo && j > blo && equal(i - 1, j - 1) {", "first extension also runs over junk"),
    (ENGINE, "while i + k < ahi && j + k < bhi && junk(j + k) && equal(i + k, j + k) {", "while false {", "no extension over junk to the right"),
    (ENGINE, "let equal = |x: usize, y: usize| a[x] == b[y] && flags[b[y] as usize] & SELF_UNEQUAL == 0;", "let equal = |x: usize, y: usize| { let _ = flags; a[x] == b[y] };", "blocks extended over NaN-like elements"),
    (ENGINE, "count_b[id] > ntest {", "count_b[id] >= ntest {", "autojunk: popular one occurrence too early"),
    (ENGINE, "if autojunk && n >= 200 {", "if autojunk && n > 200 {", "autojunk: starts at 201 elements"),
    (ENGINE, "let ntest = (n / 100 + 1) as u32;", "let ntest = (n / 100) as u32;", "autojunk: threshold off by one"),
    (ENGINE, "queue.push((i + k, ahi, j + k, bhi));", "queue.push((i + k, ahi, j, bhi));", "recursion: right-hand window starts too early in b"),
    (ENGINE, "if alo < i && blo < j {", "if alo < i && blo < j && false {", "recursion: nothing searched to the left"),
    (ENGINE, "if i1 + k1 == i2 && j1 + k1 == j2 {", "if i1 + k1 == i2 {", "blocks merged although not adjacent in b"),
    (ENGINE, "        blocks.sort_unstable();\n", "", "blocks not sorted"),
    (ENGINE, "let k = self.row_prev[j] + 1;", "let k = self.row_prev[j + 1] + 1;", "walk: run extended from the wrong diagonal"),
    (ENGINE, "if k > best {", "if k >= best {", "walk: ties go to the later block"),
    (ENGINE, "start + list.partition_point(|&j| (j as usize) < blo),", "start + list.partition_point(|&j| (j as usize) <= blo),", "walk: first position of the b window skipped"),
    (ENGINE, "                self.row_prev[j as usize + 1] = 0;\n", "                let _ = j;\n", "walk: old row not wiped"),
    (ENGINE, "if visited > budget {", "if false && visited > budget {", "walk never gives up"),
    (ENGINE, "                    self.local[id] = 0;\n", "", "pair count starts from a stale value"),
    (ENGINE, "                self.available[id as usize] = self.count_b[id as usize];\n", "                let _ = id;\n", "quick_ratio counts not restored"),
    (CHARS, "(self.keys[slot] == code).then(|| self.ids[slot])", "Some(self.ids[slot])", "unknown characters get somebody else's id"),
    (CHARS, "text.bytes().map(|byte| self.ascii[byte as usize]).map(|id| if id == NONE { absent } else { id }).collect()", "text.bytes().map(|byte| self.ascii[byte as usize]).collect()", "unknown ASCII characters not marked absent"),
]

PYTHON = [
    (MATCHER, "map(index.get, a, repeat(_ABSENT))", "map(index.get, a, repeat(0))", "elements of a missing from b become b's first element"),
    (MATCHER, "self.matching_blocks = self.opcodes = None\n        self._a_loaded = False\n\n    def set_seq2", "self.matching_blocks = self.opcodes = None\n\n    def set_seq2", "set_seq1 keeps matching the previous a"),
    (MATCHER, "self._engine = None\n        self._a_loaded = False\n        self._autojunk", "self._engine = getattr(self, '_engine', None)\n        self._a_loaded = False\n        self._autojunk", "set_seq2 keeps matching against the previous b"),
    (MATCHER, "odd = [i for i, elt in enumerate(index) if not elt == elt]", "odd = ()", "NaN treated like any other element"),
    (MATCHER, "distinct = dict.fromkeys(b) if isjunk else ()", "distinct = b if isjunk else ()", "isjunk asked about every element, not every distinct one"),
    (MATCHER, "                if isjunk(elt):\n                    junk.add(elt)", "                if not isjunk(elt):\n                    junk.add(elt)", "junk inverted"),
    (MATCHER, "if 0 <= alo <= ahi <= la and 0 <= blo <= bhi <= lb:", "if True:", "odd windows not handed to difflib"),
    (MATCHER, "self._autojunk = self.autojunk", "self._autojunk = True", "autojunk=False ignored"),
    (MATCHER, 'from_str(b, "".join(self.bjunk), self._autojunk)', 'from_str(b, "", self._autojunk)', "junk ignored for str"),
    (MATCHER, "from_bytes(b, bytes(self.bjunk), self._autojunk)", 'from_bytes(b, b"", self._autojunk)', "junk ignored for bytes"),
    (MATCHER, "array(_IDS, map(lookup, self.bjunk)).tobytes(),", 'b"",', "junk ignored for other sequences"),
    (MATCHER, "matches = engine.overlap_str(a)", "matches = engine.overlap_str(self.b)", "quick_ratio counts b against itself"),
    (MATCHER, 'state["_engine"] = None', 'state["_a_loaded"] = False', "native matcher left in the pickled state"),
    (MATCHER, "cls.find_longest_match is SequenceMatcher.find_longest_match", "True", "subclass's own find_longest_match bypassed"),
    (MATCHER, "if len(idxs) > ntest:", "if len(idxs) >= ntest:", "bpopular: threshold off by one"),
    (MATCHER, "return 2.0 * (la if la < lb else lb) / length if length else 1.0", "return 2.0 * (la if la > lb else lb) / length if length else 1.0", "real_quick_ratio uses the longer length"),
    (MATCHER, "elif mode == _BYTES and type(a) is bytes:", "elif mode == _BYTES:", "bytes path taken for any a"),
    (MATCHER, "        if self.matching_blocks is not None:\n            return self.matching_blocks\n        if not self._native_search:", "        if not self._native_search:", "matching blocks not cached"),
    (MATCHER, "        matches = engine.matched()\n", "        matches = engine.overlap()\n", "ratio() returns quick_ratio()"),
    (INIT, "    module.SequenceMatcher = SequenceMatcher\n", "", "unified_diff and friends keep using difflib's matcher"),
    (INIT, "    module.Match = _difflib.Match\n", "", "two different Match types"),
    (INIT, "    _difflib.SequenceMatcher = _original\n", "    pass\n", "uninstall() does nothing"),
]

COMMANDS = {
    "rust": ["cargo", "test", "--no-default-features", "--lib", "--quiet"],
    "python": [sys.executable, "-m", "unittest", "discover", "-s", "tests", "--failfast"],
}
TIMEOUT = 300  # a mutant that hangs the tests counts as caught


def tests_fail(command):
    # No bytecode files: a mutant of the same length as the original, written and put back
    # within one second, would leave a .pyc behind that Python takes for up to date.
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        return process.wait(timeout=TIMEOUT) != 0
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return True


def main():
    wanted = sys.argv[1:] or ["rust", "python"]
    survivors = []
    for kind in wanted:
        mutants = {"rust": RUST, "python": PYTHON}[kind]
        if tests_fail(COMMANDS[kind]):
            sys.exit(f"the {kind} tests fail before any mutation: fix that first")
        for number, (file, old, new, what) in enumerate(mutants, 1):
            path = ROOT / file
            source = path.read_text()
            if old not in source:
                sys.exit(f"{file}: mutation target not found, update tests/mutants.py:\n{old}")
            try:
                path.write_text(source.replace(old, new, 1))
                caught = tests_fail(COMMANDS[kind])
            finally:
                path.write_text(source)
            print(f"{kind} {number:2}/{len(mutants)}  {'caught  ' if caught else 'SURVIVED'}  {what}", flush=True)
            if not caught:
                survivors.append(what)
    print(f"\n{len(survivors)} survived" if survivors else "\nevery mutant was caught")
    sys.exit(1 if survivors else 0)


if __name__ == "__main__":
    main()
