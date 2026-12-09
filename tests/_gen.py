"""Random inputs shared by the differential tests and the soak run."""

import string

NAN = float("nan")  # one shared NaN object: equal to nothing, yet found in a dict by identity


def _text(chars):
    return list(chars)


# (name, elements to draw from, ways to package the two sequences)
_AS_STR = "".join
_UNIVERSES = [
    ("two letters", _text("ab"), "text"),
    ("three letters", _text("abc"), "text"),
    ("eight letters", _text("abcdefgh"), "text"),
    ("letters and blanks", _text(string.ascii_letters + "  \t\n"), "text"),
    ("unicode", _text("aé日😀b ßЖ́\U0010FFFF\x00"), "text"),
    ("latin-1", [chr(c) for c in range(160, 256)], "text"),
    ("many code points", [chr(c) for c in range(0x4E00, 0x4E00 + 3000)], "text"),
    ("lone surrogates", _text("ab\ud800c\udfff "), "text"),
    ("few bytes", [0, 1, 65, 66, 10, 255], "bytes"),
    ("all bytes", list(range(256)), "bytes"),
    ("small ints", list(range(5)), "items"),
    ("many ints", list(range(2000)), "items"),
    ("lines", ["", "\n", "def f():\n", "    return 1\n", "    pass\n", "x = 1\n", "x = 2\n", "# note\n", "  \n"], "items"),
    (
        "mixed",
        [1, 1.0, True, 0, False, -0.0, "1", b"1", None, (1, 2), frozenset({1}), NAN, 2**70, -1, 1.5, "", (), "a", "b"],
        "items",
    ),
]

_PACKAGING = {
    "text": [(_AS_STR, _AS_STR)] * 6 + [(_AS_STR, list), (list, _AS_STR), (tuple, tuple)],
    "bytes": [(bytes, bytes)] * 4 + [(bytes, bytearray), (bytearray, bytes), (list, bytes), (bytes, list), (bytearray, bytearray)],
    "items": [(list, list), (tuple, tuple), (list, tuple)],
}


def _edit(rng, seq, universe):
    """A few insertions, deletions, replacements, moved and repeated chunks."""
    seq = list(seq)
    for _ in range(rng.randrange(0, 9)):
        at = rng.randrange(len(seq) + 1)
        kind = rng.randrange(6)
        if kind == 0:
            seq.insert(at, rng.choice(universe))
        elif kind == 1 and at < len(seq):
            del seq[at]
        elif kind == 2 and at < len(seq):
            seq[at] = rng.choice(universe)
        elif kind == 3:
            chunk = seq[at : at + rng.randrange(1, 30)]
            del seq[at : at + len(chunk)]
            to = rng.randrange(len(seq) + 1)
            seq[to:to] = chunk
        elif kind == 4:
            seq[at:at] = seq[at : at + rng.randrange(1, 30)]
        else:
            del seq[at : at + rng.randrange(1, 30)]
    return seq


def _junk(rng, universe, group):
    roll = rng.randrange(10)
    if roll < 5:
        return None, "None"
    if roll == 5:
        return (lambda x: True), "everything"
    if roll == 6:
        return (lambda x: False), "nothing"
    if roll == 7 and group == "text":
        return (lambda x: x in " \t"), "blanks"
    picked = [elt for elt in universe if rng.randrange(4) == 0]
    return (lambda x, picked=picked: any(x is p or x == p for p in picked)), f"{len(picked)} picked"


def case(rng, max_len=60):
    """One random test case: (a, b, isjunk, autojunk, description)."""
    name, universe, group = rng.choice(_UNIVERSES)
    if rng.randrange(8) == 0:
        universe = universe[: rng.randrange(1, 4)]  # heavy repetition
    n = rng.randrange(max_len + 1)
    b = [rng.choice(universe) for _ in range(n)]
    if rng.randrange(5) == 0:
        a = [rng.choice(universe) for _ in range(rng.randrange(max_len + 1))]
    else:
        a = _edit(rng, b, universe)
    if group == "items" and name == "mixed" and rng.randrange(3) == 0:
        # NaN objects of their own, which match nothing, not even each other
        a = [float("nan") if rng.randrange(15) == 0 else elt for elt in a]
        b = [float("nan") if rng.randrange(15) == 0 else elt for elt in b]
    pack_a, pack_b = rng.choice(_PACKAGING[group])
    isjunk, junk_name = _junk(rng, universe, group)
    autojunk = rng.randrange(3) != 0
    described = f"{name}, {pack_a.__name__}/{pack_b.__name__}, junk={junk_name}, autojunk={autojunk}"
    return pack_a(a), pack_b(b), isjunk, autojunk, described


_WORDS = ["alpha", "beta", "gamma", "delta", "x", "y = 1", "return", "    ", "", "the quick brown fox", "the quick brown dog"]


def lines(rng, max_lines=40):
    """Two related lists of text lines."""
    old = [" ".join(rng.choice(_WORDS) for _ in range(rng.randrange(4))) + "\n" for _ in range(rng.randrange(max_lines + 1))]
    new = _edit(rng, old, [w + "\n" for w in _WORDS])
    if old and rng.randrange(4) == 0:
        # a line that is almost the same: this is what makes ndiff look inside lines
        at = rng.randrange(len(old))
        new.insert(min(at, len(new)), old[at].replace("a", "A", 1))
    return old, new
