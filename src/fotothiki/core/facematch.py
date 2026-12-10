"""Guessing who the unnamed faces are, from the faces a person named. No Qt in this module.

Each unnamed face is compared with the named faces of every person (the cosine of their numbers). A
person's score for a face is half the best match and half the average of the three best, so one lucky
look-alike among many named faces counts for less than a steady resemblance. The best-scoring person the
face was not refused for is the guess, if the score reaches :data:`GUESS_MIN`. That is stricter than the
0.363 the model's authors use for "same person", because children's faces sit closer together than
adults' and a wrong guess costs more than a missed one: a missed face can still be named by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .faceindex import Snapshot

GUESS_MIN = 0.50
SURE = 0.60  # from here on a guess is almost always right (shown as such, still only a guess)
REFERENCES_MAX = 300  # named faces used per person; more are sampled evenly
_TOP = 3
_CHUNK = 8192


@dataclass(frozen=True)
class Guess:
    name: str
    score: float


@dataclass
class PersonPhotos:
    """One person's photos: those with a face named as them, and those with a face guessed to be them
    (best first), which are never also in the first list."""

    confirmed: list[Path] = field(default_factory=list)
    guesses: list[tuple[Path, float]] = field(default_factory=list)


def _scores(faces: np.ndarray, references: np.ndarray) -> np.ndarray:
    """One person's score for each face (see the module text)."""
    sims = faces @ references.T
    if sims.shape[1] <= _TOP:
        top = sims
    else:
        top = np.partition(sims, sims.shape[1] - _TOP, axis=1)[:, -_TOP:]
    return 0.5 * top.max(axis=1) + 0.5 * top.mean(axis=1)


def guesses(snapshot: Snapshot) -> dict[int, Guess]:
    """face id -> the guess for it, for the unnamed faces that have one."""
    names = np.array(snapshot.names, dtype=object)
    people = sorted({n for n in snapshot.names if n})
    unnamed = np.nonzero(names == "")[0]
    if not people or not len(unnamed):
        return {}
    references = []
    for person in people:
        rows = np.nonzero(names == person)[0]
        if len(rows) > REFERENCES_MAX:
            rows = rows[np.linspace(0, len(rows) - 1, REFERENCES_MAX).astype(int)]
        references.append(snapshot.embeddings[rows])
    result: dict[int, Guess] = {}
    for start in range(0, len(unnamed), _CHUNK):
        part = unnamed[start:start + _CHUNK]
        faces = snapshot.embeddings[part]
        table = np.stack([_scores(faces, refs) for refs in references], axis=1)  # (faces, people)
        for row, index in enumerate(part):
            refused = snapshot.rejected[index]
            order = np.argsort(-table[row])
            for p in order:
                score = float(table[row, p])
                if score < GUESS_MIN:
                    break
                if not any(people[p].casefold() == r.casefold() for r in refused):
                    result[int(snapshot.ids[index])] = Guess(people[p], round(score, 4))
                    break
    return result


def photos_by_person(snapshot: Snapshot, found: dict[int, Guess]) -> dict[str, PersonPhotos]:
    """For every person, their photos (see :class:`PersonPhotos`)."""
    confirmed: dict[str, set[int]] = {}
    guessed: dict[str, dict[int, float]] = {}
    for i, name in enumerate(snapshot.names):
        photo = int(snapshot.photo_ids[i])
        if name:
            confirmed.setdefault(name, set()).add(photo)
        else:
            guess = found.get(int(snapshot.ids[i]))
            if guess is not None:
                best = guessed.setdefault(guess.name, {})
                best[photo] = max(best.get(photo, 0.0), guess.score)
    result: dict[str, PersonPhotos] = {}
    for name in sorted(set(confirmed) | set(guessed)):
        sure = confirmed.get(name, set())
        maybe = sorted(((score, photo) for photo, score in guessed.get(name, {}).items() if photo not in sure),
                       key=lambda item: (-item[0], item[1]))
        result[name] = PersonPhotos(
            confirmed=[snapshot.paths[p] for p in sorted(sure) if p in snapshot.paths],
            guesses=[(snapshot.paths[p], score) for score, p in maybe if p in snapshot.paths])
    return result
