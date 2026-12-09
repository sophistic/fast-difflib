"""CPython's own difflib tests and doctests, run against fast_difflib.

The tests come from the Python that runs them (`test.test_difflib`), so whatever version of
difflib you have, this checks that we behave like *that* one. Some Linux distributions ship
Python without the `test` package; then these are skipped.
"""

import difflib
import doctest
import importlib
import sys
import unittest

import fast_difflib


def _run(test_case, suite):
    result = unittest.TestResult()
    suite.run(result)
    problems = result.failures + result.errors
    test_case.assertFalse(problems, "\n".join(f"{case}\n{trace}" for case, trace in problems))
    test_case.assertGreater(result.testsRun, 0)
    return result.testsRun


def _cpython_tests():
    sys.modules.pop("test.test_difflib", None)
    try:
        return importlib.import_module("test.test_difflib")
    except ImportError:
        raise unittest.SkipTest("this Python comes without its test suite")


class CPythonSuite(unittest.TestCase):
    def tearDown(self):
        sys.modules["difflib"] = difflib
        sys.modules.pop("test.test_difflib", None)
        fast_difflib.uninstall()

    def test_as_a_replacement_module(self):
        # `import fast_difflib as difflib`
        sys.modules["difflib"] = fast_difflib
        module = _cpython_tests()
        self.assertIs(module.difflib, fast_difflib)
        ran = _run(self, unittest.defaultTestLoader.loadTestsFromModule(module))
        self.assertGreaterEqual(ran, 40)

    def test_after_install(self):
        # `fast_difflib.install()`: the real module, with our matcher inside
        fast_difflib.install()
        module = _cpython_tests()
        self.assertIs(module.difflib, difflib)
        self.assertIs(module.difflib.SequenceMatcher, fast_difflib.SequenceMatcher)
        ran = _run(self, unittest.defaultTestLoader.loadTestsFromModule(module))
        self.assertGreaterEqual(ran, 40)


class Doctests(unittest.TestCase):
    def tearDown(self):
        fast_difflib.uninstall()

    def test_difflib_doctests_after_install(self):
        # (SequenceMatcher's own docstrings are not picked up here, since the class now lives
        # elsewhere; they have their own test below.)
        fast_difflib.install()
        self.assertGreaterEqual(_run(self, doctest.DocTestSuite(difflib)), 10)

    def test_doctests_of_the_private_copy(self):
        copy = sys.modules.get("fast_difflib._difflib")
        if copy is None:
            self.skipTest("difflib has no source file here")
        self.assertIs(copy.SequenceMatcher, fast_difflib.SequenceMatcher)
        self.assertGreaterEqual(_run(self, doctest.DocTestSuite(copy)), 10)

    def test_sequence_matcher_docstrings(self):
        # The examples in SequenceMatcher's own docstrings, with our class under that name.
        finder = doctest.DocTestFinder()
        globs = {**vars(difflib), "SequenceMatcher": fast_difflib.SequenceMatcher}
        tests = [t for t in finder.find(difflib.SequenceMatcher, "SequenceMatcher", module=difflib, globs=globs) if t.examples]
        self.assertGreaterEqual(len(tests), 8)
        runner = doctest.DocTestRunner(verbose=False)
        for test in tests:
            runner.run(test, out=lambda text: None)
        self.assertEqual(runner.summarize(verbose=False).failed, 0)


if __name__ == "__main__":
    unittest.main()
