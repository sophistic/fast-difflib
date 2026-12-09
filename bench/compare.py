"""Times difflib, fast_difflib and (if installed) CyDifflib on the same inputs.

    python bench/compare.py            # the table in the README
    python bench/compare.py --quick    # skip the inputs on which difflib takes many seconds
    python bench/compare.py --markdown

Every workload is run through each library and the results are compared before anything is
timed, so a number only shows up for a library that gave the same answer as difflib.
The time shown is the best of several runs.
"""

import argparse
import difflib
import importlib
import random
import sys
import time

import fast_difflib


def text(rng, n, alphabet):
    return "".join(rng.choice(alphabet) for _ in range(n))


def edited(rng, s, edits, alphabet):
    s = list(s)
    for _ in range(edits):
        at = rng.randrange(len(s))
        kind = rng.randrange(3)
        if kind == 0:
            s[at] = rng.choice(alphabet)
        elif kind == 1:
            del s[at]
        else:
            s.insert(at, rng.choice(alphabet))
    return "".join(s)


def source_lines(rng, n):
    names = ["value", "result", "index", "item", "total", "count", "buffer", "node"]
    shapes = [
        "    {a} = {b} + {n}\n",
        "    if {a} > {n}:\n",
        "        return {a}\n",
        "    for {a} in range({n}):\n",
        "        {a}.append({b})\n",
        "\n",
        "def {a}_{n}({b}):\n",
        "    # {a} {b} {n}\n",
    ]
    return [rng.choice(shapes).format(a=rng.choice(names), b=rng.choice(names), n=rng.randrange(200)) for _ in range(n)]


def edited_lines(rng, lines, edits):
    lines = list(lines)
    for _ in range(edits):
        at = rng.randrange(len(lines))
        kind = rng.randrange(3)
        if kind == 0:
            lines[at] = lines[at].replace("=", "+=", 1) if "=" in lines[at] else "    pass\n"
        elif kind == 1:
            del lines[at]
        else:
            lines.insert(at, "    log(%d)\n" % rng.randrange(1000))
    return lines


def workloads(quick):
    rng = random.Random(2026)
    letters = "abcdefghijklmnopqrstuvwxyz"
    prose = letters + "      "

    s1, s2 = "the quick brown fox jumps over the lazy dog near the bank", "the quick brown dog jumps over a lazy fox near the river bank"
    yield "two sentences (60 chars), ratio()", lambda m: m.SequenceMatcher(None, s1, s2).ratio()
    yield "two sentences (60 chars), get_opcodes()", lambda m: m.SequenceMatcher(None, s1, s2).get_opcodes()

    words = sorted({text(rng, rng.randrange(4, 11), letters[:12]) for _ in range(20_000)})
    yield f"get_close_matches, {len(words):,} words", lambda m: m.get_close_matches("badcafe", words, 5, 0.6)

    old = source_lines(rng, 3_000)
    new = edited_lines(rng, old, 120)
    yield "unified_diff, 3,000 lines", lambda m: list(m.unified_diff(old, new))
    yield "ndiff, 3,000 lines", lambda m: list(m.ndiff(old, new))

    p1 = text(rng, 2_000, prose)
    p2 = edited(rng, p1, 40, prose)
    yield "2,000 chars of prose, 40 edits", lambda m: m.SequenceMatcher(None, p1, p2).get_opcodes()
    yield "same, autojunk=False", lambda m: m.SequenceMatcher(None, p1, p2, autojunk=False).get_opcodes()

    d1 = text(rng, 5_000, "ACGT")
    d2 = edited(rng, d1, 100, "ACGT")
    yield "5,000 chars, 4 letters, 100 edits, autojunk=False", lambda m: m.SequenceMatcher(None, d1, d2, autojunk=False).get_opcodes()

    u1, u2 = text(rng, 3_000, letters), text(rng, 3_000, letters)
    yield "two unrelated 3,000-char strings, autojunk=False", lambda m: m.SequenceMatcher(None, u1, u2, autojunk=False).ratio()

    b1 = text(rng, 5_000, prose).encode()
    b2 = edited(rng, b1.decode(), 100, prose).encode()
    yield "5,000 bytes, 100 edits, autojunk=False", lambda m: m.SequenceMatcher(None, b1, b2, autojunk=False).get_matching_blocks()

    t1 = text(rng, 20_000, "abcdefghi")
    t2 = edited(rng, t1, 400, "abcdefghi")
    yield "20,000 chars, 400 edits (default autojunk)", lambda m: m.SequenceMatcher(None, t1, t2).get_opcodes()
    if not quick:
        yield "20,000 chars, 400 edits, autojunk=False", lambda m: m.SequenceMatcher(None, t1, t2, autojunk=False).get_opcodes()


def best_time(call, budget):
    """Best of as many runs as fit in the budget (at least 3, unless a single run is very slow)."""
    best = float("inf")
    spent, runs = 0.0, 0
    while runs < 3 or spent < budget:
        started = time.perf_counter()
        call()
        elapsed = time.perf_counter() - started
        best = min(best, elapsed)
        spent += elapsed
        runs += 1
        if elapsed > 2.0 or runs >= 20_000:
            break
    return best


def show(seconds):
    if seconds < 1e-3:
        return f"{seconds * 1e6:.1f} µs"
    if seconds < 1:
        return f"{seconds * 1e3:.2f} ms"
    return f"{seconds:.2f} s"


def times(ratio):
    return f"{ratio:,.0f}×" if ratio >= 10 else f"{ratio:.1f}×"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--quick", action="store_true", help="skip the slowest input")
    parser.add_argument("--markdown", action="store_true", help="print a Markdown table")
    parser.add_argument("--budget", type=float, default=0.5, help="seconds of timing per measurement")
    args = parser.parse_args()

    libraries = [("difflib", difflib), ("fast_difflib", fast_difflib)]
    try:
        libraries.insert(1, ("cydifflib", importlib.import_module("cydifflib")))
    except ImportError:
        print("(CyDifflib is not installed: `pip install cydifflib` to include it)", file=sys.stderr)

    rows = []
    for name, work in workloads(args.quick):
        expected = work(difflib)
        row = [name]
        for _label, module in libraries:
            row.append(best_time(lambda: work(module), args.budget) if work(module) == expected else None)
        rows.append(row)
        print(".", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)

    header = ["input", *(label for label, _ in libraries), "vs difflib"]
    if len(libraries) == 3:
        header.append("vs cydifflib")
    table = []
    for name, *measured in rows:
        ours = measured[-1]
        line = [name, *("wrong result" if t is None else show(t) for t in measured), times(measured[0] / ours)]
        if len(libraries) == 3:
            line.append(times(measured[1] / ours))
        table.append(line)

    print(f"Python {sys.version.split()[0]}, fast_difflib {fast_difflib.__version__}")
    if args.markdown:
        print("| " + " | ".join(header) + " |")
        print("|" + "|".join(["---"] + ["---:"] * (len(header) - 1)) + "|")
        for line in table:
            print("| " + " | ".join(line) + " |")
    else:
        widths = [max(len(line[i]) for line in [header, *table]) for i in range(len(header))]
        for line in [header, *table]:
            print("  ".join(cell.ljust(widths[0]) if i == 0 else cell.rjust(widths[i]) for i, cell in enumerate(line)))


if __name__ == "__main__":
    main()
