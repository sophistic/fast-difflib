"""Random inputs through the standard library and through fast_difflib: results must be identical."""

import difflib
import random
import unittest

import fast_difflib

import _gen

# (search method, transition table) combinations the native side can be forced into.
# None is what users get: the method is chosen per call.
FORCED = [None, (1, 0), (2, 1), (2, 2), (3, 1), (3, 2)]


def outcome(call):
    """The value of a call, or the type of exception it raised."""
    try:
        return call()
    except Exception as error:
        return type(error)


def check_pair(test, rng, a, b, isjunk, autojunk, described):
    ref = difflib.SequenceMatcher(isjunk, a, b, autojunk)
    blocks = ref.get_matching_blocks()
    opcodes = list(ref.get_opcodes())
    n = rng.randrange(4)
    # Careful: difflib's get_grouped_opcodes trims the cached opcode list in place.
    grouped = list(ref.get_grouped_opcodes(n))
    trimmed = ref.get_opcodes()
    la, lb = len(a), len(b)
    windows = [(0, la, 0, lb)]
    for _ in range(4):
        alo, blo = rng.randrange(la + 1), rng.randrange(lb + 1)
        windows.append((alo, rng.randrange(alo, la + 1), blo, rng.randrange(blo, lb + 1)))
    longest = [ref.find_longest_match(*w) for w in windows]

    for forced in FORCED:
        with test.subTest(case=described, forced=forced, a=a, b=b):
            # ratio() on a fresh matcher takes its own shortcut, so it gets its own matcher.
            fresh = fast_difflib.SequenceMatcher(isjunk, a, b, autojunk)
            if forced:
                fresh._native()._force(*forced)
            test.assertEqual(fresh.ratio(), ref.ratio())

            got = fast_difflib.SequenceMatcher(isjunk, a, b, autojunk)
            if forced:
                got._native()._force(*forced)
            test.assertEqual([got.find_longest_match(*w) for w in windows], longest)
            test.assertEqual(got.get_matching_blocks(), blocks)
            test.assertEqual(got.get_opcodes(), opcodes)
            test.assertEqual(list(got.get_grouped_opcodes(n)), grouped)
            test.assertEqual(got.get_opcodes(), trimmed)
            test.assertEqual(got.ratio(), ref.ratio())
            test.assertEqual(got.quick_ratio(), ref.quick_ratio())
            test.assertEqual(got.real_quick_ratio(), ref.real_quick_ratio())
            test.assertEqual(got.bjunk, ref.bjunk)
            test.assertEqual(got.bpopular, ref.bpopular)
            test.assertEqual(got.b2j, ref.b2j)
            test.assertTrue(all(type(block) is difflib.Match for block in got.get_matching_blocks()))
    return ref


class RandomPairs(unittest.TestCase):
    def test_short_sequences(self):
        rng = random.Random(20261209)
        for _ in range(2500):
            check_pair(self, rng, *_gen.case(rng, max_len=40))

    def test_sequences_long_enough_for_autojunk(self):
        rng = random.Random(20261210)
        for _ in range(250):
            check_pair(self, rng, *_gen.case(rng, max_len=700))

    def test_grouped_opcodes(self):
        rng = random.Random(20261211)
        for _ in range(600):
            a, b, isjunk, autojunk, described = _gen.case(rng, max_len=120)
            for n in (0, 1, 3, 7):
                with self.subTest(case=described, n=n, a=a, b=b):
                    self.assertEqual(
                        list(fast_difflib.SequenceMatcher(isjunk, a, b, autojunk).get_grouped_opcodes(n)),
                        list(difflib.SequenceMatcher(isjunk, a, b, autojunk).get_grouped_opcodes(n)),
                    )

    def test_one_matcher_many_sequences(self):
        # The documented way to compare one sequence against many: set_seq2 once, set_seq1 often.
        rng = random.Random(20261212)
        for _ in range(150):
            ref = difflib.SequenceMatcher()
            got = fast_difflib.SequenceMatcher()
            for _ in range(8):
                a, b, _isjunk, _autojunk, described = _gen.case(rng, max_len=80)
                step = rng.randrange(4)
                for matcher in (ref, got):
                    if step == 0:
                        matcher.set_seqs(a, b)
                    elif step == 1:
                        matcher.set_seq1(a)
                    elif step == 2:
                        matcher.set_seq2(b)
                    else:
                        matcher.set_seq1(b)
                for query in rng.sample(["ratio", "quick_ratio", "real_quick_ratio", "get_matching_blocks", "get_opcodes", "find_longest_match"], 3):
                    with self.subTest(case=described, query=query, a=ref.a, b=ref.b):
                        self.assertEqual(outcome(getattr(got, query)), outcome(getattr(ref, query)))

    def test_odd_windows(self):
        rng = random.Random(20261213)
        odd = [-3, -1, 0, 1, 2, 5, 50, 10**30, None, True, 2.0, "1"]
        for _ in range(400):
            a, b, isjunk, autojunk, described = _gen.case(rng, max_len=30)
            ref = difflib.SequenceMatcher(isjunk, a, b, autojunk)
            got = fast_difflib.SequenceMatcher(isjunk, a, b, autojunk)
            for _ in range(6):
                window = tuple(rng.choice(odd) for _ in range(4))
                with self.subTest(case=described, window=window, a=a, b=b):
                    self.assertEqual(
                        outcome(lambda: got.find_longest_match(*window)),
                        outcome(lambda: ref.find_longest_match(*window)),
                    )


class ModuleFunctions(unittest.TestCase):
    """unified_diff and friends are the standard library's code on top of our matcher."""

    def test_line_diffs(self):
        rng = random.Random(20261214)
        for _ in range(500):
            old, new = _gen.lines(rng)
            n = rng.randrange(5)
            with self.subTest(old=old, new=new, n=n):
                self.assertEqual(list(fast_difflib.unified_diff(old, new, "old", "new", n=n)), list(difflib.unified_diff(old, new, "old", "new", n=n)))
                self.assertEqual(list(fast_difflib.context_diff(old, new, n=n)), list(difflib.context_diff(old, new, n=n)))
                delta = list(difflib.ndiff(old, new))
                self.assertEqual(list(fast_difflib.ndiff(old, new)), delta)
                self.assertEqual(
                    list(fast_difflib.ndiff(old, new, fast_difflib.IS_LINE_JUNK, fast_difflib.IS_CHARACTER_JUNK)),
                    list(difflib.ndiff(old, new, difflib.IS_LINE_JUNK, difflib.IS_CHARACTER_JUNK)),
                )
                self.assertEqual(list(fast_difflib.Differ().compare(old, new)), list(difflib.Differ().compare(old, new)))
                for which in (1, 2):
                    self.assertEqual(list(fast_difflib.restore(delta, which)), list(difflib.restore(delta, which)))
                old_bytes, new_bytes = [line.encode() for line in old], [line.encode() for line in new]
                self.assertEqual(
                    list(fast_difflib.diff_bytes(fast_difflib.unified_diff, old_bytes, new_bytes, b"old", b"new", n=n)),
                    list(difflib.diff_bytes(difflib.unified_diff, old_bytes, new_bytes, b"old", b"new", n=n)),
                )

    def test_html(self):
        rng = random.Random(20261215)
        for _ in range(60):
            old, new = _gen.lines(rng, max_lines=25)
            context = rng.randrange(2) == 0
            with self.subTest(old=old, new=new, context=context):
                # Both classes number their anchors with a class-level counter.
                fast_difflib.HtmlDiff._default_prefix = difflib.HtmlDiff._default_prefix = 0
                self.assertEqual(
                    fast_difflib.HtmlDiff().make_file(old, new, context=context, numlines=2),
                    difflib.HtmlDiff().make_file(old, new, context=context, numlines=2),
                )

    def test_close_matches(self):
        rng = random.Random(20261216)
        words = ["".join(rng.choice("abcdeé ") for _ in range(rng.randrange(12))) for _ in range(300)]
        for _ in range(300):
            word = rng.choice(words) if rng.randrange(2) else "".join(rng.choice("abcde") for _ in range(6))
            n, cutoff = rng.randrange(1, 6), rng.choice([0.0, 0.3, 0.6, 0.9, 1.0])
            with self.subTest(word=word, n=n, cutoff=cutoff):
                self.assertEqual(fast_difflib.get_close_matches(word, words, n, cutoff), difflib.get_close_matches(word, words, n, cutoff))


if __name__ == "__main__":
    unittest.main()
