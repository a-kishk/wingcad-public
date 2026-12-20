"""A small CSG tree. The recipe builds one of these per piece; each backend evaluates it its own way."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import Polygon


@dataclass
class Loft:
    """Ruled loft through section polygons at increasing Z. `smooth` asks for spline sections (STEP)."""
    stations: list            # [(z, shapely Polygon)]
    smooth: bool = False
    name: str = ""
    points: int = 0           # points per section; 0 = the spec's section_points
    corners: bool = False     # sections have sharp corners that must stay exact (STEP)


@dataclass
class Box:
    """Box of `size` centred on the origin, then moved by the 4x4 `matrix`."""
    size: tuple
    matrix: np.ndarray
    name: str = ""


@dataclass
class Cylinder:
    p0: tuple
    p1: tuple
    radius: float
    name: str = ""


@dataclass
class Union:
    children: list
    name: str = ""


@dataclass
class Intersection:
    children: list
    name: str = ""


@dataclass
class Difference:
    base: object
    cutters: list
    name: str = ""


@dataclass
class RibBody:
    """One rib zone's ribs as the guide builds them (1.3-1.5), as a cutter: the rib lattice `ribs` (prisms
    along Y: Boxes and Y-axis Cylinders), kept inside `wing` (the section poked past the skin) and split at
    the camber line into the `upper` and `lower` sides. The ribs run `inner` deep (the section shrunk by the
    rib height) except in the `full_depth` zones (prisms along Y), less any `columns`; `clear` (clearance
    rings, the cove) is taken out of all of them."""
    ribs: object
    wing: object
    upper: object
    lower: object
    inner: object
    full_depth: list
    columns: list
    clear: list
    name: str = ""

    def parts(self) -> list:
        """The same ribs as plain CSG: per side, the rib-height ribs and the full-depth ones."""
        out = []
        for side, name in ((self.upper, "upper"), (self.lower, "lower")):
            full = Intersection([self.wing, side])
            out.append(_less(Intersection([Difference(full, [self.inner]), self.ribs]), self.clear,
                             f"{self.name} {name}"))
            if self.full_depth:
                out.append(_less(Intersection([full, self.ribs, Union(self.full_depth)]), self.clear + self.columns,
                                 f"{self.name} {name} full depth"))
        return out


def _less(base, cutters: list, name: str):
    return Difference(base, cutters, name) if cutters else base


@dataclass
class Piece:
    """What a backend needs to make one printable piece."""
    index: int
    name: str
    z0: float
    z1: float
    body: object
    cutters: list = field(default_factory=list)
    root_tilt: float = 0.0  # degrees: the root face is cut at this angle (half the root dihedral); printed tip end down


def root_plane(tilt: float, y_lo: float, y_hi: float) -> tuple[np.ndarray, float]:
    """(normal, offset) of the tilted root face: the part keeps normal . p >= offset. It runs through the root's
    bottom edge for dihedral (the tips go up, so the upper skins of the two halves must be the shorter) and its
    top edge for anhedral. Printed on it, every layer would cross the ribs at a slant and the layers would no
    longer be single outlines, so such a piece is turned over (about Y: the upper skin stays up) to print tip
    end down, with the slanted root face as its last layers."""
    a = math.radians(tilt)
    normal = np.array([0.0, -math.sin(a), math.cos(a)])
    return normal, float(normal[1] * (y_lo if tilt > 0 else y_hi))


def placement(x=0.0, y=0.0, z=0.0, rot_y_deg=0.0) -> np.ndarray:
    a = np.radians(rot_y_deg)
    c, s = np.cos(a), np.sin(a)
    m = np.eye(4)
    m[:3, :3] = [[c, 0, s], [0, 1, 0], [-s, 0, c]]
    m[:3, 3] = [x, y, z]
    return m


def oriented_ring(poly: Polygon, n: int) -> np.ndarray:
    """Resample a polygon's outline to n points, counter-clockwise, starting at its max-X point
    (the trailing edge side), so rings at neighbouring stations line up index by index."""
    ring = poly.exterior
    if not ring.is_ccw:
        ring = type(ring)(list(ring.coords)[::-1])
    pts = np.array(ring.coords)
    i0 = int(np.argmax(pts[:-1, 0] + 1e-6 * pts[:-1, 1]))
    pts = np.r_[pts[i0:-1], pts[:i0 + 1]]  # closed, from the start point round to it again
    s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(pts, axis=0).T))]
    t = s[-1] * np.arange(n) / n  # n points evenly along the outline (vectorised: no shapely call per point)
    return np.c_[np.interp(t, s, pts[:, 0]), np.interp(t, s, pts[:, 1])]
