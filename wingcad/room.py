"""Room for the straight spar (guide 1.1).

The spar runs straight through every piece, while the sections taper towards `scale_center` and dihedral
tilts the holes, so towards the tip the spar hole comes closer to the skin. The spar never bends: the wing
has to fit around it. This works out the thinnest wall around the holes, checks it against `spar.min_wall`,
and says how far the planform can go before the front spar runs out of room:

  max_span       the span this taper reaches (root chord, chord lost and twist per mm all kept)
  min_tip_chord  the smallest tip chord at this span (root chord kept)
  dihedral       the dihedral range that fits this planform
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Optional

import numpy as np
from shapely.geometry import LineString, Point, Polygon

from .geometry import Wing
from .planform import hole_clearance

STATIONS = 21  # span stations checked per candidate: the wall changes smoothly along the span


@dataclass
class SparRoom:
    min_wall: float
    wall: float                       # thinnest wall between any hole (spars, aileron axle) and the skin, mm
    z: float                          # ... at this span station
    hole: str                         # ... around this hole
    max_span: Optional[float]         # None: no limit within 3x the span
    min_tip_chord: Optional[float]    # None: no tip chord fits (the dihedral or the root is the problem)
    dihedral: Optional[tuple]         # (lowest, highest) degrees; None: no dihedral fits
    cove: Optional[tuple] = None      # (from, to) span stations of the aileron cut-out, when the thinnest wall
                                      # is a spar hole's against the aileron cove rather than the skin

    @property
    def ok(self) -> bool:
        return self.wall >= self.min_wall - 1e-6

    def fixes(self, spec) -> list[str]:
        """Ways to get the front spar its wall back, as short phrases."""
        out = []
        if self.max_span is not None and self.max_span < spec.span:
            out.append(f"a span of at most {self.max_span:.0f} mm with this taper")
        if self.min_tip_chord is not None and self.min_tip_chord > spec.tip_chord:
            out.append(f"a tip chord of at least {self.min_tip_chord:.1f} mm")
        if self.dihedral and not self.dihedral[0] <= spec.dihedral <= self.dihedral[1]:
            out.append(f"dihedral between {self.dihedral[0]:.2f} and {self.dihedral[1]:.2f} deg")
        return out + ["a thicker airfoil or a smaller spar"]

    def describe(self, spec) -> str:
        hole = self.hole.replace("_", " ")
        if not self.ok and self.cove:
            where = "runs into" if self.wall <= 0 else f"has only {self.wall:.1f} mm of wall to"
            fix = f"end the rear spar before {self.cove[0]:.0f} mm (its depth), " if self.hole == "rear_spar" else ""
            return (f"The {hole} hole {where} the aileron cove at {self.z:.0f} mm; spar.min_wall asks for "
                    f"{self.min_wall:g} mm of wall. To fix: {fix}narrow the aileron (chord), move it further out, "
                    f"or move the {hole} forward.")
        if not self.ok:
            where = "breaks through the skin" if self.wall <= 0 else f"has only {self.wall:.1f} mm of wall"
            text = (f"The {hole} hole {where} at {self.z:.0f} mm; spar.min_wall asks for {self.min_wall:g} mm.")
            if self.hole == "front_spar":
                text += " Fits with " + ", or ".join(self.fixes(spec)) + "."
            return text
        text = f"Spar wall {self.wall:.1f} mm at its thinnest ({hole}, {self.z:.0f} mm), at least {self.min_wall:g}."
        room = []
        if self.max_span is None:
            room.append(f"this taper fits the spar past {3 * spec.span:.0f} mm span")
        else:
            room.append(f"this taper fits the spar to {self.max_span:.0f} mm span")
        if self.min_tip_chord is not None:
            room.append(f"at this span the tip chord can shrink to {self.min_tip_chord:.1f} mm")
        if self.dihedral:
            room.append(f"dihedral {self.dihedral[0]:.2f} to {self.dihedral[1]:.2f} deg fits")
        return text + " Room: " + "; ".join(room) + "."


def _front_wall(wing: Wing, z: float) -> float:
    """Wall between the front spar hole and the skin at z. Past the tip the planform carries on with the
    same taper and twist (and the tip airfoil)."""
    spec = wing.spec
    foil = wing.foil(min(z, spec.span))
    outline = Polygon(wing._place(foil.outline(), z, foil))
    centre = Point(wing.spar_axis(z))
    r = spec.spar_hole / 2
    return outline.exterior.distance(centre) - r if outline.contains(centre) else -r


def _with(wing: Wing, **changes) -> Wing:
    """The same wing (airfoils already loaded) with some planform fields changed."""
    other = copy.copy(wing)
    other.spec = copy.copy(wing.spec)
    other._cache = {}  # the sections change with the planform
    for key, value in changes.items():
        setattr(other.spec, key, value)
    return other


def _fits(wing: Wing, min_wall: float) -> bool:
    return all(_front_wall(wing, z) >= min_wall for z in np.linspace(0.0, wing.spec.span, STATIONS))


def max_span(wing: Wing, min_wall: float, step: float = 10.0) -> Optional[float]:
    """How far the front spar keeps `min_wall` with this root chord, taper and twist per mm (on a multi-panel
    wing: with the outer panel's carried on)."""
    spec = wing.spec
    lost = spec.outer_taper()  # chord lost per mm of span
    end = 3 * spec.span
    if lost > 0:
        end = min(end, spec.span + spec.tip_chord / lost)  # where the chord would reach nothing
    ok = -1.0
    for z in np.r_[np.arange(0.0, end, step), end]:
        if _front_wall(wing, z) < min_wall:
            lo, hi = ok, z
            if lo < 0:
                return 0.0
            while hi - lo > 0.1:
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if _front_wall(wing, mid) >= min_wall else (lo, mid)
            return lo
        ok = z
    return None if end >= 3 * spec.span else end


def min_tip_chord(wing: Wing, min_wall: float) -> Optional[float]:
    """Smallest tip chord at this span that keeps `min_wall` around the front spar everywhere."""
    spec = wing.spec
    hi = 2 * max(spec.root_chord, spec.tip_chord)
    if not _fits(_with(wing, tip_chord=hi), min_wall):
        return None
    lo = 0.0
    while hi - lo > 0.05:
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if _fits(_with(wing, tip_chord=mid), min_wall) else (mid, hi)
    return hi


def dihedral_range(wing: Wing, min_wall: float) -> Optional[tuple]:
    """Dihedral (degrees) that keeps `min_wall` around the front spar along the whole span. Dihedral only
    moves the hole up or down (by z * tan), so at every station the hole's centre has a band it must stay in."""
    spec = wing.spec
    grow = spec.spar_hole / 2 + min_wall
    lo, hi = -math.inf, math.inf
    for z in np.linspace(0.0, spec.span, STATIONS):
        inner = wing.airfoil_outline(z).buffer(-grow)
        band = inner.intersection(LineString([(0.0, -1e4), (0.0, 1e4)]))
        if band.is_empty:
            return None
        y0, y1 = band.bounds[1], band.bounds[3]
        if z == 0:
            if not y0 <= 0 <= y1:
                return None
            continue
        # the hole sits at y = -z tan(dihedral)
        lo, hi = max(lo, -y1 / z), min(hi, -y0 / z)
    if lo > hi:
        return None
    return math.degrees(math.atan(lo)), math.degrees(math.atan(hi))


def spar_room(wing: Wing) -> SparRoom:
    spec = wing.spec
    need = spec.spar.min_wall
    wall, z, hole = hole_clearance(wing)
    cove = None
    if hole in ("front_spar", "rear_spar") and wing.notched(z):
        centre = Point(wing.hole_center(hole, z))
        r = spec.rear_hole / 2 if hole == "rear_spar" else spec.spar_hole / 2
        skin = wing.outline(z).exterior.distance(centre) - r  # the wall the skin alone leaves
        if skin > wall + 1e-6:
            cove = wing.surface_at(z).notch_span()
    return SparRoom(need, wall, z, hole, max_span(wing, need), min_tip_chord(wing, need), dihedral_range(wing, need),
                    cove)
