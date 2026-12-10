"""What a tag is called. No Qt in this module.

A tag is free text the user puts on a photo ("kayak camping"). It is kept as one line with single spaces, at
most ``NAME_MAX`` characters. Two names are the same tag when they are equal without regard to case
(``key``); the spelling shown is the one first used.
"""

from __future__ import annotations

NAME_MAX = 60


def clean(name: str) -> str:
    """``name`` as a tag is kept: stripped, runs of white space made one space, cut to ``NAME_MAX``.
    "" means it is not a usable name."""
    return " ".join(str(name).split())[:NAME_MAX].strip()


def key(name: str) -> str:
    """What makes two names one tag."""
    return clean(name).casefold()


def same(a: str, b: str) -> bool:
    return key(a) == key(b)


def unique(names) -> list[str]:
    """``names`` cleaned, without the unusable ones and without a second spelling of the same tag (the
    first stays), in order."""
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if not isinstance(name, str):
            continue
        name = clean(name)
        k = name.casefold()
        if name and k not in seen:
            seen.add(k)
            out.append(name)
    return out
