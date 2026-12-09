"""A long random comparison against the standard library.

    python tests/soak.py --minutes 10 [--seed 1]

Same checks as tests/test_differential.py (every result of every method, with every search
strategy forced in turn), on fresh random inputs for as long as you let it run. Stops at the
first difference and prints the input that caused it.
"""

import argparse
import difflib
import random
import sys
import time
import unittest

import fast_difflib

import _gen
from test_differential import check_pair, outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--minutes", type=float, default=5.0)
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args()

    seed = args.seed if args.seed is not None else random.SystemRandom().randrange(2**32)
    rng = random.Random(seed)
    checker = unittest.TestCase()
    deadline = time.monotonic() + args.minutes * 60
    pairs = elements = line_diffs = 0
    print(f"seed {seed}, Python {sys.version.split()[0]}, fast_difflib {fast_difflib.__version__}", flush=True)
    while time.monotonic() < deadline:
        max_len = rng.choice([8, 8, 40, 40, 40, 150, 150, 400, 1200])
        a, b, isjunk, autojunk, described = _gen.case(rng, max_len)
        try:
            check_pair(checker, rng, a, b, isjunk, autojunk, described)
        except AssertionError:
            print(f"\nDIFFERENCE after {pairs:,} pairs (seed {seed})\ncase: {described}\na = {a!r}\nb = {b!r}", flush=True)
            raise
        pairs += 1
        elements += len(a) + len(b)

        if pairs % 20 == 0:
            old, new = _gen.lines(rng, max_lines=rng.choice([5, 30, 120]))
            n = rng.randrange(4)
            for name, extra in (("unified_diff", {"n": n}), ("context_diff", {"n": n}), ("ndiff", {})):
                got = outcome(lambda: list(getattr(fast_difflib, name)(old, new, **extra)))
                want = outcome(lambda: list(getattr(difflib, name)(old, new, **extra)))
                if got != want:
                    print(f"\nDIFFERENCE in {name} (seed {seed})\nold = {old!r}\nnew = {new!r}", flush=True)
                    raise SystemExit(1)
            line_diffs += 1
        if pairs % 5000 == 0:
            print(f"  {pairs:,} pairs, {elements:,} elements, {line_diffs:,} line diffs: all identical", flush=True)
    print(f"done: {pairs:,} pairs, {elements:,} elements, {line_diffs:,} line diffs, no difference", flush=True)


if __name__ == "__main__":
    main()
