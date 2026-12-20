"""Freehand rib editing in the planform, without any window code: what the mouse is over, and how a drag
changes the ribs. The window (gui.py) turns mouse events into these calls.

Points are (x, z): X along the chord behind the front spar, Z along the span, in mm. Ribs data is the
`ribs` part of a spec dict; edits touch its `lines`, `pillar_discs` and `pillar_bands`.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass

from .spec import MAX_RIB_ANGLE, MIN_LINE

MIN_BAND = 1.0  # mm: narrowest full-depth band


@dataclass
class Hit:
    kind: str    # line, disc, band
    index: int
    part: str    # line: a, b (an end) or mid; disc: mid; band: lo, hi (an edge) or mid


def _seg_dist(p, a, b) -> float:
    ax, az = a
    dx, dz = b[0] - ax, b[1] - az
    n = dx * dx + dz * dz
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - az) * dz) / n))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (az + t * dz))


def hit(ribs: dict, p, tol: float) -> Hit | None:
    """The rib, disc or band under point p, within tol mm. Rib ends win over rib middles, ribs over
    discs, discs over bands, and the nearest wins among equals."""
    best = None
    for i, (x0, z0, x1, z1) in enumerate(ribs.get("lines", [])):
        for part, q in (("a", (x0, z0)), ("b", (x1, z1))):
            d = math.dist(p, q)
            if d <= tol * 1.5 and (best is None or (0, d) < best[0]):
                best = ((0, d), Hit("line", i, part))
        d = _seg_dist(p, (x0, z0), (x1, z1))
        if d <= tol and (best is None or (1, d) < best[0]):
            best = ((1, d), Hit("line", i, "mid"))
    if best:
        return best[1]
    for i, (x, z, r) in enumerate(ribs.get("pillar_discs", [])):
        d = math.dist(p, (x, z))
        if d <= max(r, tol) and (best is None or d < best[0]):
            best = (d, Hit("disc", i, "mid"))
    if best:
        return best[1]
    for i, (lo, hi) in enumerate(ribs.get("pillar_bands", [])):
        for part, x in (("lo", lo), ("hi", hi)):
            if x is not None and abs(p[0] - x) <= tol:
                return Hit("band", i, part)
        if p[0] >= lo and (hi is None or p[0] <= hi):
            return Hit("band", i, "mid")
    return None


def clamp_angle(fixed, end) -> tuple[tuple, bool]:
    """`end` moved along the span just enough that the rib from `fixed` runs at most MAX_RIB_ANGLE from
    the span axis (vase mode can't print ribs closer to the chord). Returns (end, whether it moved)."""
    dx, dz = end[0] - fixed[0], end[1] - fixed[1]
    run = abs(dx) / math.tan(math.radians(MAX_RIB_ANGLE))
    if abs(dz) >= run - 1e-9:
        return tuple(end), False
    return (end[0], fixed[1] + math.copysign(run, dz if dz else 1.0)), True


def snap(p, ribs: dict, tol: float, skip: int | None = None):
    """p moved onto the nearest rib end within tol mm (so ribs meet), else p itself."""
    best, out = tol, p
    for i, (x0, z0, x1, z1) in enumerate(ribs.get("lines", [])):
        if i == skip:
            continue
        for q in ((x0, z0), (x1, z1)):
            d = math.dist(p, q)
            if d <= best:
                best, out = d, q
    return out


def _r(v: float) -> float:
    return round(float(v), 2)


def _line(a, b) -> list:
    """A rib as stored: base end first, coordinates to 0.01 mm."""
    if b[1] < a[1]:
        a, b = b, a
    return [_r(a[0]), _r(a[1]), _r(b[0]), _r(b[1])]


class Drag:
    """One press-move-release of the mouse. `apply(p)` gives the ribs data with the edit made at mouse
    point p, `note` says when the angle limit held the rib back."""

    def __init__(self, ribs: dict, tool: str, start, tol: float, hit_: Hit | None = None, disc_radius: float = 10.0):
        self.base, self.tool, self.start, self.tol, self.hit = ribs, tool, tuple(start), tol, hit_
        self.radius = disc_radius
        self.note = ""
        if tool == "rib":
            self.start = snap(self.start, ribs, tol)
        self.last = self.start  # where the mouse is, as the window last saw it

    def apply(self, p) -> dict:
        ribs = copy.deepcopy(self.base)
        lines, discs, bands = ribs.setdefault("lines", []), ribs.setdefault("pillar_discs", []), ribs.setdefault(
            "pillar_bands", [])
        self.note = ""
        dx, dz = p[0] - self.start[0], p[1] - self.start[1]
        if self.tool == "rib":
            end, clamped = clamp_angle(self.start, snap(p, self.base, self.tol))
            self._clamped(clamped)
            if math.dist(self.start, end) >= MIN_LINE:
                lines.append(_line(self.start, end))
        elif self.tool == "disc":
            discs.append([_r(p[0]), _r(p[1]), _r(self.radius)])
        elif self.tool == "band":
            lo, hi = sorted((self.start[0], p[0]))
            if hi - lo >= MIN_BAND:
                bands.append([_r(lo), _r(hi)])
        elif self.tool == "move" and self.hit:
            h = self.hit
            if h.kind == "line":
                x0, z0, x1, z1 = self.base["lines"][h.index]
                if h.part == "mid":
                    lines[h.index] = _line((x0 + dx, z0 + dz), (x1 + dx, z1 + dz))
                else:
                    fixed = (x1, z1) if h.part == "a" else (x0, z0)
                    end, clamped = clamp_angle(fixed, snap(p, self.base, self.tol, skip=h.index))
                    self._clamped(clamped)
                    if math.dist(fixed, end) >= MIN_LINE:
                        lines[h.index] = _line(fixed, end)
            elif h.kind == "disc":
                x, z, r = self.base["pillar_discs"][h.index]
                discs[h.index] = [_r(x + dx), _r(z + dz), r]
            elif h.kind == "band":
                lo, hi = self.base["pillar_bands"][h.index]
                if h.part == "mid":
                    lo, hi = lo + dx, None if hi is None else hi + dx
                elif h.part == "lo":
                    lo = min(p[0], hi - MIN_BAND) if hi is not None else p[0]
                else:
                    hi = max(p[0], lo + MIN_BAND)
                bands[h.index] = [_r(lo), None if hi is None else _r(hi)]
        return ribs

    def _clamped(self, clamped: bool):
        if clamped:
            self.note = (f"Held at {MAX_RIB_ANGLE:g} degrees from the span: vase mode can't print ribs that run "
                         "closer to the chord.")


def delete(ribs: dict, h: Hit) -> dict:
    ribs = copy.deepcopy(ribs)
    key = {"line": "lines", "disc": "pillar_discs", "band": "pillar_bands"}[h.kind]
    del ribs[key][h.index]
    return ribs


def describe(h: Hit) -> str:
    return {"line": "rib", "disc": "full-depth disc", "band": "full-depth band"}[h.kind]
