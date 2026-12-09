"""fast_difflib: the standard library's difflib, with the matching done in native code.

Use it like difflib:

    import fast_difflib as difflib

    difflib.SequenceMatcher(None, a, b).get_opcodes()
    difflib.unified_diff(old_lines, new_lines)

Every name of difflib is here. `SequenceMatcher` is ours; the functions and classes built on it
(`unified_diff`, `context_diff`, `ndiff`, `Differ`, `HtmlDiff`, `get_close_matches`, ...) are the
standard library's own code from the Python you are running, wired to our `SequenceMatcher`.

`install()` goes one step further and makes the real `difflib` module use the fast matcher, so
that code you do not control (test runners, linters, other libraries) benefits too.
"""

import difflib as _difflib
import importlib.util as _importlib_util
import sys as _sys

from ._matcher import SequenceMatcher

__version__ = "0.1.0"


def _private_difflib():
    """A second copy of the standard difflib module, whose functions use our SequenceMatcher."""
    spec = _importlib_util.find_spec("difflib")
    if spec.has_location and spec.origin.endswith(".py"):
        # Load it under our own name, so that its classes say where they really live.
        spec = _importlib_util.spec_from_file_location(__name__ + "._difflib", spec.origin)
    module = _importlib_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.__name__ != "difflib":
        _sys.modules[module.__name__] = module
    module.SequenceMatcher = SequenceMatcher
    module.Match = _difflib.Match
    return module


_copy = _private_difflib()
__all__ = [*_copy.__all__, "install", "uninstall"]
# Private helpers such as `_mdiff` come along too: people do use them.
globals().update({_name: _value for _name, _value in vars(_copy).items() if not _name.startswith("__")})

_original = _difflib.SequenceMatcher


def install():
    """Make the standard `difflib` module use the fast SequenceMatcher.

    After this, `difflib.SequenceMatcher` is ours, and so is the matcher behind
    `difflib.unified_diff`, `difflib.ndiff`, `difflib.get_close_matches` and the rest, for every
    piece of code in the process. Code that did `from difflib import SequenceMatcher` before the
    call keeps the old class. Undo with `uninstall()`.
    """
    _difflib.SequenceMatcher = SequenceMatcher


def uninstall():
    """Undo `install()`."""
    _difflib.SequenceMatcher = _original
