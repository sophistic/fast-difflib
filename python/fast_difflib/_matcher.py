"""SequenceMatcher with the search for matching blocks done in native code.

The class below subclasses the standard library's SequenceMatcher and replaces only the parts
that are slow: preparing `b`, finding the longest matching block, and the recursion that
collects all blocks. Everything built on top of the blocks (opcodes, grouped opcodes, the diff
generators) is still the standard library's own code.
"""

import difflib as _difflib
from array import array
from itertools import count, repeat
from operator import eq

from . import _core

_Base = _difflib.SequenceMatcher
Match = _difflib.Match

# Elements are handed to the native side as 32-bit ids.
_IDS = next(code for code in "IL" if array(code).itemsize == 4)
_ABSENT = 0xFFFFFFFF  # an element of `a` that does not occur in `b`

_STR, _BYTES, _GENERIC = 1, 2, 0


class _OnDemand:
    """`b2j` and `bpopular`: built the first time they are read, plain attributes from then on.

    (A `__getattr__` on the class would do the same job, but it slows down every other
    attribute access, and that shows on short strings.)
    """

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, matcher, owner=None):
        if matcher is None:
            return self
        matcher._chain_b()
        return matcher.__dict__[self.name]


class SequenceMatcher(_Base):
    __doc__ = _Base.__doc__

    # False in subclasses that bring their own search, so that we never bypass it.
    _native_search = True

    b2j = _OnDemand()
    bpopular = _OnDemand()
    _chained = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._native_search = (
            cls.find_longest_match is SequenceMatcher.find_longest_match
            and cls.get_matching_blocks is SequenceMatcher.get_matching_blocks
        )

    def set_seq1(self, a):
        if a is self.a:
            return
        self.a = a
        self.matching_blocks = self.opcodes = None
        self._a_loaded = False

    def set_seq2(self, b):
        if b is self.b:
            return
        self.b = b
        self.matching_blocks = self.opcodes = None
        self.fullbcount = None
        if self._chained:
            del self.b2j, self.bpopular
            self._chained = False
        self._engine = None
        self._a_loaded = False
        self._autojunk = self.autojunk

        # difflib looks at every element of `b` right here: it hashes them all, and asks
        # `isjunk` about each distinct one in order of first appearance. We do the same now so
        # that errors and side effects happen at the same moment; the rest waits until needed.
        isjunk = self.isjunk
        kind = type(b)
        if kind is str or kind is bytes:
            self._index = None
            distinct = dict.fromkeys(b) if isjunk else ()
        else:
            self._index = distinct = dict(zip(dict.fromkeys(b), count()))
        self.bjunk = junk = set()
        if isjunk:
            for elt in distinct:
                if isjunk(elt):
                    junk.add(elt)

    def _chain_b(self):
        """The rest of difflib's `__chain_b`, for code that reads `b2j` or `bpopular`."""
        b = self.b
        b2j = {}
        for i, elt in enumerate(b):
            b2j.setdefault(elt, []).append(i)
        for elt in self.bjunk:
            del b2j[elt]
        popular = set()
        n = len(b)
        if self._autojunk and n >= 200:
            ntest = n // 100 + 1
            for elt, idxs in b2j.items():
                if len(idxs) > ntest:
                    popular.add(elt)
            for elt in popular:
                del b2j[elt]
        self.b2j = b2j
        self.bpopular = popular
        self._chained = True

    def __getstate__(self):
        # The native matcher cannot be pickled or copied; it is rebuilt on demand.
        state = self.__dict__.copy()
        state["_engine"] = None
        state["_a_loaded"] = False
        return state

    # ------------------------------------------------------------------------------------
    # Handing the sequences to the native side
    # ------------------------------------------------------------------------------------

    def _native(self):
        """The native matcher, loaded with the current `a` and `b`."""
        engine = self._engine
        if engine is None:
            engine = self._build()
        if not self._a_loaded:
            self._load_a(engine)
        return engine

    def _build(self):
        b = self.b
        kind = type(b)
        engine = None
        if kind is str:
            try:
                engine = _core.Matcher.from_str(b, "".join(self.bjunk), self._autojunk)
                self._mode = _STR
                self._index = None
            except UnicodeEncodeError:
                pass  # lone surrogates: number the characters the general way instead
        elif kind is bytes:
            engine = _core.Matcher.from_bytes(b, bytes(self.bjunk), self._autojunk)
            self._mode = _BYTES
            self._index = None
        if engine is None:
            index = self._index
            if index is None:
                index = self._index = dict(zip(dict.fromkeys(b), count()))
            lookup = index.__getitem__
            # Elements that are not equal to themselves (NaN): difflib's dict finds them by
            # identity, but its `==` comparisons do not, and the native side has to know.
            if all(map(eq, index, index)):
                odd = ()
            else:
                odd = [i for i, elt in enumerate(index) if not elt == elt]
            engine = _core.Matcher.from_ids(
                array(_IDS, map(lookup, b)).tobytes(),
                len(index),
                array(_IDS, map(lookup, self.bjunk)).tobytes(),
                array(_IDS, odd).tobytes(),
                self._autojunk,
            )
            self._mode = _GENERIC
        self._engine = engine
        return engine

    def _load_a(self, engine):
        a = self.a
        mode = self._mode
        if mode == _STR and type(a) is str:
            try:
                engine.set_a_str(a)
                self._a_loaded = True
                return
            except UnicodeEncodeError:
                pass
        elif mode == _BYTES and type(a) is bytes:
            engine.set_a_bytes(a)
            self._a_loaded = True
            return
        index = self._index
        if index is None:
            if mode == _STR:
                index = dict(zip(engine.symbols(), count()))
            else:
                index = dict(zip(range(256), range(256)))
            self._index = index
        engine.set_a_ids(array(_IDS, map(index.get, a, repeat(_ABSENT))).tobytes())
        self._a_loaded = True

    # ------------------------------------------------------------------------------------
    # The methods that do real work
    # ------------------------------------------------------------------------------------

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        la, lb = len(self.a), len(self.b)
        if ahi is None:
            ahi = la
        if bhi is None:
            bhi = lb
        try:
            if 0 <= alo <= ahi <= la and 0 <= blo <= bhi <= lb:
                return Match._make(self._native().find_longest_match(alo, ahi, blo, bhi))
        except (TypeError, OverflowError):
            pass
        # Windows that reach outside the sequences, or bounds that are not plain integers:
        # whatever difflib does with those, do exactly that.
        return super().find_longest_match(alo, ahi, blo, bhi)

    find_longest_match.__doc__ = _Base.find_longest_match.__doc__

    def get_matching_blocks(self):
        if self.matching_blocks is not None:
            return self.matching_blocks
        if not self._native_search:
            return super().get_matching_blocks()
        self.matching_blocks = blocks = list(map(Match._make, self._native().matching_blocks()))
        return blocks

    get_matching_blocks.__doc__ = _Base.get_matching_blocks.__doc__

    def ratio(self):
        if self.matching_blocks is not None or not self._native_search:
            return super().ratio()
        engine = self._engine or self._build()
        if not self._a_loaded:
            self._load_a(engine)
        # No need to turn the blocks into Python objects just to add up their sizes.
        matches = engine.matched()
        length = len(self.a) + len(self.b)
        return 2.0 * matches / length if length else 1.0

    ratio.__doc__ = _Base.ratio.__doc__

    def quick_ratio(self):
        a = self.a
        engine = self._engine or self._build()
        if self._a_loaded:
            matches = engine.overlap()
        else:
            matches = None
            if self._mode == _STR and type(a) is str:
                try:
                    # Counting common characters does not need `a` prepared for matching, and
                    # get_close_matches() rejects most candidates right here.
                    matches = engine.overlap_str(a)
                except UnicodeEncodeError:
                    pass
            if matches is None:
                self._load_a(engine)
                matches = engine.overlap()
        length = len(a) + len(self.b)
        return 2.0 * matches / length if length else 1.0

    quick_ratio.__doc__ = _Base.quick_ratio.__doc__

    def real_quick_ratio(self):
        la, lb = len(self.a), len(self.b)
        length = la + lb
        return 2.0 * (la if la < lb else lb) / length if length else 1.0

    real_quick_ratio.__doc__ = _Base.real_quick_ratio.__doc__
