# fast-difflib

[![tests](https://github.com/sophistic/fast-difflib/actions/workflows/ci.yml/badge.svg)](https://github.com/sophistic/fast-difflib/actions/workflows/ci.yml)

Python's `difflib`, with the same answers and without the waiting.

`fast_difflib` is a drop-in replacement for the standard library's `difflib`. Its
`SequenceMatcher` returns the same matching blocks, opcodes and ratios as the original, tie for
tie, and everything built on top of it (`unified_diff`, `ndiff`, `get_close_matches`, `HtmlDiff`
and the rest) comes along unchanged. The part that searches for matches is written in Rust, and
it switches to a different algorithm on the inputs where difflib's own one falls apart.

```python
import fast_difflib as difflib
```

## How much faster

Measured on an Apple M5 Pro with Python 3.14.7. [CyDifflib](https://github.com/rapidfuzz/CyDifflib)
1.2.0, the existing compiled drop-in, is in the table too. Times are the best of several runs,
and each library has to return exactly difflib's result to get a number at all.

| input | difflib | CyDifflib | fast-difflib | vs difflib | vs CyDifflib |
|---|---:|---:|---:|---:|---:|
| two sentences (60 chars), `ratio()` | 59.5 µs | 9.9 µs | 3.2 µs | 18× | 3.1× |
| two sentences (60 chars), `get_opcodes()` | 59.8 µs | 10.3 µs | 5.4 µs | 11× | 1.9× |
| `get_close_matches`, 19,793 words | 26.66 ms | 12.20 ms | 7.67 ms | 3.5× | 1.6× |
| `unified_diff`, 3,000 lines | 4.67 ms | 6.11 ms | 0.66 ms | 7.1× | 9.3× |
| `ndiff`, 3,000 lines | 5.03 ms | 6.38 ms | 0.92 ms | 5.5× | 6.9× |
| 2,000 chars of prose, 40 edits | 413.5 µs | 849.0 µs | 9.0 µs | 46× | 94× |
| same, `autojunk=False` | 52.37 ms | 2.84 ms | 0.18 ms | 291× | 16× |
| 5,000 chars, 4 letters, 100 edits, `autojunk=False` | 1.02 s | 51.68 ms | 0.41 ms | 2,460× | 125× |
| two unrelated 3,000-char strings, `autojunk=False` | 62.73 ms | 6.76 ms | 0.20 ms | 314× | 34× |
| 5,000 bytes, 100 edits, `autojunk=False` | 379.42 ms | 29.04 ms | 0.54 ms | 704× | 54× |
| 20,000 chars, 400 edits (default autojunk) | 2.61 ms | 19.53 ms | 0.07 ms | 35× | 262× |
| 20,000 chars, 400 edits, `autojunk=False` | 9.71 s | 772.38 ms | 3.59 ms | 2,707× | 215× |

`python bench/compare.py` reproduces the table on your machine.

Two things to read out of it:

- **Ordinary line diffs** were never difflib's problem. The gain there (5× to 9×) is plain
  constant-factor work.
- **Anything where the same elements keep coming back** — the characters of a string, bytes, DNA,
  a log full of identical lines — is where difflib goes quadratic, and where the last rows
  come from. The last row is ten seconds against four milliseconds.

It keeps scaling. Two versions of a 1,000,000-character string over four letters, 10,000 edits
apart, take 0.5 s (and about 100 MB) with `autojunk=False`. difflib would need hours for that;
I did not wait for it. 200,000 characters of prose with 2,000 edits take 0.14 s, and a diff
of two 100,000-line files 25 ms.

### About that second-to-last row

difflib has a rescue mechanism for repetitive input, `autojunk`, on by default: in a sequence
of 200 or more elements, every element that makes up more than about 1% of it is ignored while
searching. It makes difflib fast again, and it quietly wrecks the result for long strings. The
two 20,000-character strings in that row are 98% identical. With autojunk on, every one of
their nine letters counts as "popular", there is nothing left to search with, and `ratio()`
says 0.00095. (We return the same 0.00095, just sooner. Same results means same results.)

So in practice people pass `autojunk=False` to get a correct answer, and then discover the ten
seconds. That is the case this package is for: you can turn autojunk off and still get the
answer right away.

## Using it

Either import it under difflib's name:

```python
import fast_difflib as difflib

matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
matcher.ratio()
matcher.get_opcodes()

print("".join(difflib.unified_diff(old_lines, new_lines, "before", "after")))
difflib.get_close_matches("appel", ["ape", "apple", "peach", "puppy"])
```

or switch the whole process over, including code you do not control (test runners that print
diffs, linters, other libraries):

```python
import fast_difflib

fast_difflib.install()      # difflib.SequenceMatcher is now the fast one
...
fast_difflib.uninstall()    # and back
```

`fast_difflib.SequenceMatcher` is a subclass of `difflib.SequenceMatcher`, and it returns
difflib's own `Match` tuples, so `isinstance` checks and type hints keep working. Sequences can
be anything difflib accepts: `str`, `bytes`, lists or tuples of any hashable objects. `str` and
`bytes` take the shortest path.

### Installing

It is not on PyPI yet. From a checkout, with a Rust toolchain (1.86 or newer) installed:

```sh
pip install .
```

Python 3.10 and later. The build is one `abi3` wheel that works for all of them.

## What is different inside

`SequenceMatcher` finds the longest block the two sequences have in common, then does the same
again to the left and to the right of that block, until nothing is left. Everything it reports
is derived from the list of blocks this produces.

To find the longest block, difflib visits every pair of positions `(i, j)` with
`a[i] == b[j]`. For two files of mostly distinct lines that is about one pair per line. For two
20,000-character strings over nine letters it is 44 million pairs, and that is for one block;
the search runs once per block.

Here is what this package changes.

**1. A second way to find the longest block.** Build a suffix automaton of one window and run
the other window through it. That takes time proportional to the two window lengths, however
many equal pairs there are. The difficulty is not the automaton, it is being *identical* to
difflib:

- When several blocks are equally long, difflib returns the one that starts earliest in `a`
  and, among those, earliest in `b`. So every automaton state carries the position of its
  first occurrence, and the scan breaks ties with it. There are two variants, depending on
  which of the two windows is the smaller one and gets the automaton, and they need different
  tie-breaking to arrive at the same block.
- Junk and "popular" elements may not be part of the block that is searched for, but are
  absorbed at its ends afterwards, in four separate steps. In the automaton they all become
  one separator symbol that the other side never produces; the four steps then run exactly as
  in difflib.
- No shortcuts that change the answer. Stripping a common prefix and suffix first, for
  instance, is the obvious trick, and it gives different blocks than difflib, so it is not done.

**2. Picking the method per call.** The pair walk is still the best method when elements are
mostly distinct, so both are there, and each call estimates which one is cheaper. A cheap
upper bound settles most calls. Otherwise the number of pairs is estimated (from a sample, on
large windows), and because an estimate can be wrong, the walk carries a budget: if it turns
out to cost more than twice what the automaton would have, it stops and the automaton takes
over. A bad guess costs a constant factor, never the quadratic behaviour.

**3. Flat arrays instead of dictionaries of lists.** Elements are numbered once. difflib's
`b2j` dictionary becomes two integer arrays filled by a counting sort, the rows of the pair
walk are reused and wiped only where they were touched, and the automaton's tables are kept
between calls. For small alphabets the transitions are a dense table, for large ones a hash
table.

**4. Less Python on the way in and out.** `ratio()` adds up block sizes without creating a
Python object per block. `quick_ratio()` is one native call, which is what makes
`get_close_matches` faster: it rejects most candidates right there. `b2j` and `bpopular` are
still available as attributes but are only built if somebody reads them.

**5. Nothing else.** `get_opcodes`, `get_grouped_opcodes`, `unified_diff`, `context_diff`,
`ndiff`, `Differ`, `HtmlDiff`, `get_close_matches`, `restore`, `diff_bytes`: all of that is the
standard library's own code, taken from the Python you are running, with our `SequenceMatcher`
underneath. Nothing was copied or reimplemented, so there is nothing to drift out of date.

## Is it really the same?

That is the whole point of a drop-in, so most of the work went here.

- **CPython's own tests.** `test.test_difflib` and difflib's doctests, from the interpreter that
  runs the tests, pass against this package: once imported as a replacement module and once
  after `install()`.
- **Random comparison against difflib.** Thousands of random inputs per run go through both
  libraries, and every result must be equal: matching blocks, opcodes, grouped opcodes, the
  three ratios, `find_longest_match` on random windows, `b2j`, `bjunk`, `bpopular`, and the
  output of the diff functions. The inputs cover `str` (ASCII, Unicode, astral characters, lone
  surrogates), `bytes`, `bytearray`, lists and tuples of mixed objects (including `1`, `1.0` and
  `True`, which are equal, and NaN, which is not even equal to itself), with and without junk,
  with and without autojunk, above and below the 200-element threshold. Each case is repeated
  with every search method forced in turn, so the automaton and the walk are checked against
  difflib separately and not only in the mix that the cost estimate happens to choose.
- **A long run of the same.** `tests/soak.py` does this for as long as you let it. Two runs
  before release, the second one on the final build, compared 407,616 and 273,276 pairs (154
  million elements in total) without a single difference.
- **The engine against a transcription of difflib.** The Rust code has its own tests, against a
  line-by-line port of difflib's algorithm, on random windows and with every method.
- **Tests for the tests.** `tests/mutants.py` plants 52 bugs, one at a time (a tie broken the
  other way, an off-by-one in the autojunk threshold, a cache that is not reset) and checks
  that the test suite notices each of them. It does. The first run let three through; they
  pointed at two weak tests, which were fixed.
- **Edge behaviour.** `isjunk` is called for the same elements, in the same order, at the same
  moment as in difflib. Errors (an unhashable element, a junk function that raises) come up at
  the same point. Out-of-range windows passed to `find_longest_match` are handed to difflib's
  code, so even the nonsense cases agree. Subclasses that override `find_longest_match` are
  respected. Pickling and copying work.

Tested on Python 3.10, 3.12, 3.13, 3.14 and 3.15 beta; CI runs the suite on Linux, macOS and
Windows.

```sh
python -m unittest discover -s tests      # the test suite, a few seconds
cargo test --no-default-features          # the engine on its own
python tests/soak.py --minutes 10         # random comparison, as long as you like
python tests/mutants.py                   # plant bugs, expect failures
```

## Limits and differences

- **The worst case is still quadratic.** Some inputs produce a huge number of tiny blocks that
  the recursion peels off one at a time, for example two strings in which only every other
  character matches. Each step is linear here, so the total is quadratic: 16,000 characters of
  that take 1.4 s. (difflib is cubic on the same input: 155 s for 4,000 characters, against
  0.09 s.) Real text does not look like this, but it is not a guarantee of linear time.
- **Memory.** The automaton needs room: about 100 MB for the million-character example above
  and 55 MB for the 200,000 characters of prose, released when the matcher goes away.
- **The matcher takes a snapshot.** Elements are numbered when a sequence is first used. If
  you mutate a list after passing it in, or modify `b2j` or `bjunk` by hand to steer the
  matching, the native search will not see it. (difflib itself only half supports this.)
- **Elements must behave.** Two elements count as the same if a dictionary says so, which is
  also how difflib finds matches. Objects whose `__eq__` and `__hash__` disagree with each
  other can give different results.
- **Sequences of 4 billion elements or more** are rejected.
- **The GIL is held** during a search, and there is no build for free-threaded Python yet.
- **It does not fix difflib.** Results you may not like, such as what autojunk does, or the
  fact that the blocks are not a minimal edit script, are reproduced faithfully.

## Related projects

- [CyDifflib](https://github.com/rapidfuzz/CyDifflib) is a compiled port of difflib: the same
  algorithm, faster by a constant factor on strings, and a solid drop-in. It is the comparison
  in the table above. Its cost still grows the way difflib's does.
- [difflib-fast](https://github.com/prostomarkeloff/difflib-fast) goes after a different job:
  computing `ratio()` for many pairs of strings at once, on all cores or the GPU. I have not
  benchmarked against it, so the table says nothing about it. Going by its README (December
  2026), it does not provide matching blocks, opcodes, junk handling or the diff functions. If
  bulk `ratio()` is all you need, look there first; if you need difflib as a whole, this
  package is the one that has it.
- [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) and similar libraries compute other
  similarity measures (Levenshtein, Jaro and so on), very quickly. They are the right tool
  when you do not need difflib's particular results.

## Credits

`difflib` was written by Tim Peters; this package leans on his code for everything except the
search, and on his documentation for knowing what "the same" means. The suffix automaton is due
to Blumer, Blumer, Haussler, Ehrenfeucht, Chen and Seiferas (1985). The bindings use
[PyO3](https://pyo3.rs) and [maturin](https://www.maturin.rs).

Most of the code was written by Claude (Anthropic) in Claude Code. That is one reason the
section on testing is as long as it is: don't take the code on trust, run the checks.

MIT licensed.
