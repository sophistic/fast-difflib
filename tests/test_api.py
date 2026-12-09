"""Behaviour around the edges: state, errors, laziness, pickling, subclasses, install()."""

import array
import collections
import copy
import difflib
import pickle
import random
import threading
import time
import unittest

import fast_difflib

Fast = fast_difflib.SequenceMatcher
Ref = difflib.SequenceMatcher


def is_blank(ch):
    return ch in " \t"


def summary(matcher):
    return (
        matcher.get_matching_blocks(),
        matcher.get_opcodes(),
        matcher.ratio(),
        matcher.quick_ratio(),
        matcher.real_quick_ratio(),
        matcher.find_longest_match(),
    )


class Namespace(unittest.TestCase):
    def test_everything_difflib_exports_is_here(self):
        for name in difflib.__all__:
            self.assertTrue(hasattr(fast_difflib, name), name)
        self.assertLessEqual(set(difflib.__all__), set(fast_difflib.__all__))
        for name in ("_mdiff", "_format_range_unified", "_format_range_context"):
            self.assertTrue(callable(getattr(fast_difflib, name)), name)

    def test_types_are_compatible_with_difflib(self):
        self.assertIs(fast_difflib.Match, difflib.Match)
        self.assertTrue(issubclass(Fast, Ref))
        self.assertIsInstance(Fast(None, "a", "b"), Ref)
        self.assertIs(type(Fast(None, "ab", "ab").get_matching_blocks()[0]), difflib.Match)
        self.assertIs(type(Fast(None, "ab", "ab").find_longest_match()), difflib.Match)

    def test_functions_use_our_matcher_and_difflib_is_left_alone(self):
        self.assertIs(fast_difflib.unified_diff.__globals__["SequenceMatcher"], Fast)
        self.assertIs(fast_difflib.Differ.compare.__globals__["SequenceMatcher"], Fast)
        self.assertIsNot(difflib.SequenceMatcher, Fast)
        self.assertIsNot(difflib.unified_diff.__globals__["SequenceMatcher"], Fast)

    def test_install_and_uninstall(self):
        original = difflib.SequenceMatcher
        try:
            fast_difflib.install()
            self.assertIs(difflib.SequenceMatcher, Fast)
            self.assertEqual(list(difflib.unified_diff(["a\n"], ["b\n"]))[-2:], ["-a\n", "+b\n"])
            self.assertEqual(difflib.get_close_matches("appel", ["ape", "apple", "peach"]), ["apple", "ape"])
            fast_difflib.install()  # twice is harmless
        finally:
            fast_difflib.uninstall()
        self.assertIs(difflib.SequenceMatcher, original)
        fast_difflib.uninstall()
        self.assertIs(difflib.SequenceMatcher, original)

    def test_docstrings_and_signatures_carry_over(self):
        import inspect

        for name in ("find_longest_match", "get_matching_blocks", "ratio", "quick_ratio", "set_seq1", "set_seq2"):
            self.assertEqual(inspect.signature(getattr(Fast, name)), inspect.signature(getattr(Ref, name)), name)
        for name in ("find_longest_match", "get_matching_blocks", "ratio", "quick_ratio"):
            self.assertEqual(getattr(Fast, name).__doc__, getattr(Ref, name).__doc__, name)
        self.assertEqual(Fast.__doc__, Ref.__doc__)
        self.assertEqual(inspect.signature(Fast), inspect.signature(Ref))


class JunkAndErrors(unittest.TestCase):
    def test_isjunk_is_called_like_difflib_calls_it(self):
        for b in ("hello world, hello moon", list("abcabc"), b"aXbXc", (3, 1, 3, 2), "", "x" * 300):
            logs = []
            for cls in (Ref, Fast):
                log = []

                def isjunk(elt, log=log):
                    log.append(elt)
                    return elt in ("l", "X", 3, 88)

                matcher = cls(isjunk, b[:3], b)
                at_construction = list(log)
                summary(matcher)
                matcher.set_seq1(b)
                summary(matcher)
                self.assertEqual(log, at_construction, "isjunk must only be called while b is set")
                logs.append(log)
            self.assertEqual(logs[0], logs[1])

    def test_errors_surface_at_the_same_moment(self):
        def explode(elt):
            raise KeyError(elt)

        for cls in (Ref, Fast):
            with self.subTest(cls=cls):
                with self.assertRaises(TypeError):
                    cls(None, [1], [[1], [2]])  # unhashable element of b: at construction
                with self.assertRaises(KeyError):
                    cls(explode, "abc", "abc")
                cls(explode, "abc", "")  # nothing to ask about
                matcher = cls(None, [[1], [2]], [1, 2])  # unhashable element of a: when matching
                self.assertEqual(matcher.real_quick_ratio(), 1.0)
                for method in (matcher.get_matching_blocks, matcher.ratio, matcher.quick_ratio, matcher.get_opcodes, matcher.find_longest_match):
                    with self.assertRaises(TypeError):
                        method()
                with self.assertRaises(TypeError):
                    cls(None, 5, "abc").ratio()
                with self.assertRaises(TypeError):
                    cls(None, "abc", 5)

    def test_autojunk_threshold(self):
        # In a b of n >= 200 elements, an element is "popular" when it occurs more than n // 100 + 1 times.
        for n in (199, 200, 201, 299, 300, 1000):
            for extra in (-1, 0, 1, 2):
                times = n // 100 + 1 + extra
                b = "x" * times + "".join(chr(0x100 + i) for i in range(n - times))
                a = "x" * 5 + b[times : times + 20] + "xx" + b[-30:]
                for autojunk in (True, False):
                    with self.subTest(n=n, times=times, autojunk=autojunk):
                        ref, got = Ref(None, a, b, autojunk), Fast(None, a, b, autojunk)
                        self.assertEqual(got.bpopular, ref.bpopular)
                        self.assertEqual(summary(got), summary(ref))
                        self.assertEqual(set(got._native().symbols()[i] for i in got._native().popular()), ref.bpopular)

    def test_nan_matches_by_identity_only(self):
        nan = float("nan")
        cases = [
            ([1, nan, 2], [1, nan, 2]),  # the same object on both sides
            ([1, float("nan"), 2], [1, float("nan"), 2]),  # two different objects
            ([nan, nan, nan], [nan, nan]),
            ([nan] * 250 + [7], [7] + [nan] * 250),
            ([0, nan, nan, 1], [nan, 0, nan, 1]),
        ]
        for a, b in cases:
            for isjunk in (None, lambda x: x != x, lambda x: x == 1):
                for autojunk in (True, False):
                    with self.subTest(a=a[:6], b=b[:6], autojunk=autojunk):
                        self.assertEqual(summary(Fast(isjunk, a, b, autojunk)), summary(Ref(isjunk, a, b, autojunk)))

    def test_elements_equal_across_types(self):
        a, b = [1, 2.0, True, 0, "x"], [1.0, 2, 1, False, "x", 1]
        self.assertEqual(summary(Fast(None, a, b)), summary(Ref(None, a, b)))


class State(unittest.TestCase):
    def test_b2j_and_bpopular_are_built_only_when_read(self):
        b = "abcab" * 60
        ref, got = Ref(is_blank, "abc", b), Fast(is_blank, "abc", b)
        self.assertNotIn("b2j", vars(got))
        got.ratio()
        self.assertNotIn("b2j", vars(got))
        self.assertEqual(got.b2j, ref.b2j)
        self.assertEqual(got.bpopular, ref.bpopular)
        self.assertEqual(got.bjunk, ref.bjunk)
        self.assertIn("b2j", vars(got))
        got.set_seq2("xyz xyz")
        ref.set_seq2("xyz xyz")
        self.assertNotIn("b2j", vars(got))
        self.assertEqual((got.b2j, got.bpopular, got.bjunk), (ref.b2j, ref.bpopular, ref.bjunk))
        self.assertFalse(hasattr(got, "no_such_attribute"))
        with self.assertRaises(AttributeError):
            got.no_such_attribute

    def test_caching_follows_difflib(self):
        a, b = "abcd" * 5, "bcda" * 5
        got = Fast(None, a, b)
        blocks = got.get_matching_blocks()
        self.assertIs(got.get_matching_blocks(), blocks)
        self.assertIs(got.get_opcodes(), got.get_opcodes())
        got.set_seq1(a)  # the same object: nothing is thrown away
        self.assertIs(got.get_matching_blocks(), blocks)
        got.set_seq2(b)
        self.assertIs(got.get_matching_blocks(), blocks)
        got.set_seq1(str(a + ""))  # an equal string is usually the same object too
        got.set_seq1("abcd")
        self.assertIsNot(got.get_matching_blocks(), blocks)
        self.assertEqual(summary(got), summary(Ref(None, "abcd", b)))
        got.set_seqs("xx", "x")
        self.assertEqual(summary(got), summary(Ref(None, "xx", "x")))

    def test_ratio_first_then_blocks(self):
        rng = random.Random(7)
        for _ in range(200):
            a = "".join(rng.choice("abc ") for _ in range(rng.randrange(40)))
            b = "".join(rng.choice("abc ") for _ in range(rng.randrange(40)))
            ref, got = Ref(is_blank, a, b), Fast(is_blank, a, b)
            self.assertEqual(got.ratio(), ref.ratio())
            self.assertEqual(got.get_matching_blocks(), ref.get_matching_blocks())
            self.assertEqual(got.ratio(), ref.ratio())

    def test_pickle_and_copy(self):
        b = "the quick brown fox jumps over the lazy dog " * 6
        a = b.replace("quick", "slow").replace("lazy ", "")
        for isjunk in (None, is_blank):
            for prepare in (lambda m: None, lambda m: m.ratio(), lambda m: m.get_opcodes(), lambda m: m.b2j):
                for clone in (copy.copy, copy.deepcopy, lambda m: pickle.loads(pickle.dumps(m))):
                    got = Fast(isjunk, a, b)
                    prepare(got)
                    twin = clone(got)
                    self.assertIsInstance(twin, Fast)
                    expected = summary(Ref(isjunk, a, b))
                    self.assertEqual(summary(twin), expected)
                    self.assertEqual(summary(got), expected)
                    twin.set_seq1("the slow fox")
                    self.assertEqual(summary(twin), summary(Ref(isjunk, "the slow fox", b)))
        for items in ([1, 2, 3, 2, 1], (None, "a", 2.5)):
            twin = pickle.loads(pickle.dumps(Fast(None, items, items[::-1])))
            self.assertEqual(summary(twin), summary(Ref(None, items, items[::-1])))

    def test_subclasses_that_change_the_search_are_respected(self):
        def subclass(base):
            class Capped(base):
                calls = 0

                def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
                    type(self).calls += 1
                    i, j, k = super().find_longest_match(alo, ahi, blo, bhi)
                    return difflib.Match(i, j, min(k, 2))  # never report more than 2 at a time

            return Capped

        a, b = "abcdefgh12345", "abcdefgh 12345"
        ref_cls, got_cls = subclass(Ref), subclass(Fast)
        ref, got = ref_cls(None, a, b), got_cls(None, a, b)
        self.assertEqual(got.ratio(), ref.ratio())
        self.assertEqual(got.get_matching_blocks(), ref.get_matching_blocks())
        self.assertEqual(got_cls.calls, ref_cls.calls)
        self.assertGreater(got_cls.calls, 3)

        class Plain(Fast):
            pass

        self.assertTrue(Plain._native_search)
        self.assertFalse(got_cls._native_search)
        self.assertEqual(summary(Plain(None, a, b)), summary(Ref(None, a, b)))


class InputTypes(unittest.TestCase):
    def test_all_sorts_of_sequences(self):
        class Text(str):
            pass

        class Blob(bytes):
            pass

        text_a, text_b = "héllo wörld, 😀 again", "hello wörld 😀😀 again!"
        raw_a, raw_b = text_a.encode(), text_b.encode()
        pairs = [
            (text_a, text_b),
            (Text(text_a), Text(text_b)),
            (text_a, list(text_b)),
            (tuple(text_a), text_b),
            (raw_a, raw_b),
            (Blob(raw_a), raw_b),
            (bytearray(raw_a), raw_b),
            (raw_a, bytearray(raw_b)),
            (memoryview(raw_a), raw_b),
            (raw_a, memoryview(raw_b)),
            (list(raw_a), raw_b),
            (raw_a, [float(x) for x in raw_b]),
            (array.array("i", list(raw_a)), array.array("i", list(raw_b))),
            (range(0, 50, 2), range(0, 50, 3)),
            (collections.deque(text_a), collections.deque(text_b)),
            (text_a.split(), text_b.split()),
            ("ab\ud800cd", "ab𐀀cd"),
            ("abcd", "ab\udfffcd"),
            ("ab\udfffcd", "abcd"),
            ("", ""),
            ("", "abc"),
            ("abc", ""),
            ([], ()),
            (text_a, raw_b),  # nothing in common: characters against integers
        ]
        for a, b in pairs:
            for isjunk in (None, lambda x: x in (" ", 32, "wörld,")):
                with self.subTest(a=a, b=b):
                    self.assertEqual(summary(Fast(isjunk, a, b)), summary(Ref(isjunk, a, b)))

    def test_one_b_against_differently_typed_a(self):
        for b in ("hello world", b"hello world", list("hello world"), "hi\ud800"):
            got, ref = Fast(), Ref()
            got.set_seq2(b)
            ref.set_seq2(b)
            for a in ("hello", b"hello", list("world"), list(b"world"), "wor\ud800ld", (104.0, "h", 104), "world hello"):
                got.set_seq1(a)
                ref.set_seq1(a)
                with self.subTest(a=a, b=b):
                    self.assertEqual(summary(got), summary(ref))


class Scale(unittest.TestCase):
    def test_repetitive_input_does_not_blow_up(self):
        # difflib needs on the order of ten seconds for this one.
        rng = random.Random(3)
        a = "".join(rng.choice("ACGT") for _ in range(20_000))
        b = list(a)
        for _ in range(300):
            b[rng.randrange(len(b))] = rng.choice("ACGT")
        b = "".join(b)
        started = time.perf_counter()
        matcher = Fast(None, a, b, autojunk=False)
        blocks = matcher.get_matching_blocks()
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 3.0)
        self.assertGreater(matcher.ratio(), 0.95)
        # The blocks must be real matches, in order, and not overlapping.
        end_a = end_b = 0
        for i, j, size in blocks:
            self.assertEqual(a[i : i + size], b[j : j + size])
            self.assertGreaterEqual(i, end_a)
            self.assertGreaterEqual(j, end_b)
            end_a, end_b = i + size, j + size

    def test_large_line_diff_matches_difflib(self):
        rng = random.Random(4)
        old = [f"line {i} {rng.random()}\n" for i in range(30_000)]
        new = list(old)
        for _ in range(500):
            at = rng.randrange(len(new))
            new[at : at + rng.randrange(3)] = [f"changed {rng.random()}\n" for _ in range(rng.randrange(3))]
        self.assertEqual(Fast(None, old, new).get_opcodes(), Ref(None, old, new).get_opcodes())
        self.assertEqual(list(fast_difflib.unified_diff(old, new)), list(difflib.unified_diff(old, new)))

    def test_threads(self):
        b = "the quick brown fox jumps over the lazy dog " * 40
        variants = [b.replace("o", "0", n) for n in range(1, 9)]
        expected = [Ref(None, a, b, autojunk=False).ratio() for a in variants]
        shared = Fast(None, variants[0], b, autojunk=False)
        failures = []

        def work(index):
            try:
                for _ in range(30):
                    for a, want in zip(variants, expected):
                        if Fast(None, a, b, autojunk=False).ratio() != want:
                            failures.append((index, "own matcher"))
                    if shared.get_matching_blocks()[-1] != (len(variants[0]), len(b), 0):
                        failures.append((index, "shared matcher"))
                    shared.find_longest_match(0, 50, 0, 50)
            except Exception as error:  # pragma: no cover
                failures.append((index, repr(error)))

        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
