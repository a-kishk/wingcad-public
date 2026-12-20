"""Cuts that fit the printer: the fewest pieces no taller than `pieces.max_print_height`, as even as the wing
allows, with every cut where the spec accepts it (aileron parts long enough, the servo pocket inside one piece)."""
from __future__ import annotations

import copy
import math

from .geometry import Wing
from .spec import WingSpec, validate

STEP = 5.0     # mm between the stations tried around each even cut
TRIES = 3      # pieces added past the fewest before giving up


def fit_cuts(spec: WingSpec, max_height: float) -> list[float]:
    """Cuts (mm from the root) for pieces at most `max_height` tall. Raises ValueError if none fit."""
    adj = spec.pieces.adjoining_length
    if max_height <= adj + STEP:
        raise ValueError(f"The max print height must be more than the {adj:g} mm adjoining section")
    if spec.span <= max_height:
        return []
    fewest = math.ceil((spec.span - adj) / (max_height - adj))
    for n in range(fewest, fewest + TRIES + 1):
        cuts = _place(spec, n, max_height)
        if cuts is not None:
            return cuts
    raise ValueError(f"No cuts give pieces of at most {max_height:g} mm that the aileron and servo pocket allow: "
                     "set the cuts by hand")


def _place(spec: WingSpec, n: int, max_height: float) -> list[float] | None:
    """n pieces: each cut tried at its even station first, then further from it, nearest first, keeping every
    piece within max_height. Each try is checked with the cuts placed so far: fewer cuts only make pieces and
    aileron parts longer, so what fails there fails with the rest too."""
    adj = spec.pieces.adjoining_length
    even = [round(k * (spec.span - adj) / n, 1) for k in range(1, n)]
    cuts: list[float] = []
    for k, target in enumerate(even):
        lo = (cuts[-1] if cuts else 0.0) + adj + STEP           # the piece before can't be shorter than its sleeve
        hi = (cuts[-1] if cuts else 0.0) + max_height - adj     # ... nor taller than the printer
        last = k == len(even) - 1
        if last:
            lo = max(lo, spec.span - max_height)                # the tip piece has no sleeve
        for c in _around(target, lo, hi):
            if _ok(spec, cuts + [c]):
                cuts.append(c)
                break
        else:
            return None
    return cuts if _ok(spec, cuts) else None


def _around(target: float, lo: float, hi: float):
    k = 0
    while True:
        out = [c for c in {round(target - k * STEP, 1), round(target + k * STEP, 1)} if lo <= c <= hi]
        if k and target - k * STEP < lo and target + k * STEP > hi:
            return
        yield from out
        k += 1


def _ok(spec: WingSpec, cuts: list[float]) -> bool:
    trial = copy.deepcopy(spec)
    trial.pieces.cuts = list(cuts)
    try:
        validate(trial)
        Wing(trial)  # the servo pocket's checks
    except ValueError:
        return False
    return True
