"""The negative control and the drift control (EXSTNGIMPL-204).

A match rate on its own is not evidence. It has to be shown to discriminate:
if pairing each soft pull with a RANDOM OTHER client's pipeline output produces
a similar mismatch rate, then the measurement is not detecting calculation
accuracy at all and no number from it should be reported as one.
"""

from __future__ import annotations

import random
from typing import Sequence

from . import config
from .compare import Record, is_mismatch


def mismatch_rate(records: Sequence[Record]) -> tuple[int, int, float | None]:
    """(mismatches, comparable, rate) over records that have both sides."""
    comparable = [r for r in records if r.comparable]
    if not comparable:
        return 0, 0, None
    bad = sum(1 for r in comparable if r.mismatch)
    return bad, len(comparable), bad / len(comparable)


def shuffled_control(
    records: Sequence[Record], seed: int = config.SHUFFLE_SEED
) -> tuple[int, int, float | None]:
    """Mismatch rate when each soft-pull figure is paired with another client's.

    Shuffling happens WITHIN a (category, side) group, so a mortgage balance is
    only ever mispaired with another mortgage balance. Shuffling across
    categories would be a straw man: comparing a mortgage balance to a credit
    card payment would mismatch almost always, making any real result look good
    by contrast. Keeping the group fixed means the control answers the question
    that matters -- can this comparison tell the right client's mortgage from a
    different client's mortgage?

    A derangement is attempted so no record keeps its own partner. Groups of one
    cannot be deranged and are dropped rather than silently self-paired.
    """
    rng = random.Random(seed)
    groups: dict[tuple[str, str], list[Record]] = {}
    for record in records:
        if record.comparable:
            groups.setdefault((record.category, record.side), []).append(record)

    bad = 0
    total = 0
    for (_category, side), group in sorted(groups.items()):
        if len(group) < 2:
            continue
        pipe_values = [r.rerun_value for r in group]
        order = list(range(len(group)))
        for _attempt in range(20):
            rng.shuffle(order)
            if all(i != j for i, j in enumerate(order)):
                break
        else:
            # Fell through without a derangement; rotate by one, which is always
            # a derangement for a group of 2 or more.
            order = [(i + 1) % len(group) for i in range(len(group))]
        for position, record in enumerate(group):
            other = pipe_values[order[position]]
            verdict = is_mismatch(record.soft_value, other, side)
            if verdict is None:
                continue
            total += 1
            bad += 1 if verdict else 0
    return bad, total, (bad / total if total else None)


def drift_control(records: Sequence[Record]) -> tuple[int, int, float | None]:
    """(agreements, compared, rate) for frozen June output vs today's re-run.

    A rate of 1.0 means the calculator has not changed on these inputs, which is
    what licenses using the archive as a stand-in for current behaviour.
    """
    compared = [r for r in records if r.frozen_matches_rerun is not None]
    if not compared:
        return 0, 0, None
    agree = sum(1 for r in compared if r.frozen_matches_rerun)
    return agree, len(compared), agree / len(compared)
