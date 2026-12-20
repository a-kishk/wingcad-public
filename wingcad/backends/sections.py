"""Section and planform shapes both CAD backends draw from: spline points around a wing section, slit
polygons as they are, corner runs of the camber-split sides, prisms along Y as 2D (X, Z) outlines, and
the lofts and cylinders the SolidWorks base part holds.
Plain numpy and shapely, so the SolidWorks backend works without OpenCascade."""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from ..csg import Box, Cylinder, Difference, Intersection, Loft, Piece, RibBody, Union, oriented_ring

STEP_POINTS = 60  # spline points per section; more points make far larger STEP files


def _spline_ring(poly, n: int) -> np.ndarray:
    """n points around a smooth section for a spline through them, starting at the TE (max X), spread by
    arc length and turning angle in equal shares. Spread by arc length alone, a 60-point spline cut
    almost 1 mm inside the airfoil at the LE, deeper than the cutters poke past the skin, so rib slits
    near the nose stayed closed; this keeps it within about 0.05 mm. The turning is blurred along the
    outline first: a sharp corner (the aileron notch) would otherwise pull a tight bunch of points onto
    itself and the spline would swing inside the skin beside it. Both shares are fractions of the whole
    outline, so similar sections at neighbouring stations get matching points."""
    ring = oriented_ring(poly, 4000)
    seg = np.roll(ring, -1, axis=0) - ring
    length = np.linalg.norm(seg, axis=1)
    heading = np.arctan2(seg[:, 1], seg[:, 0])
    turn = np.abs((np.diff(np.r_[heading[-1], heading]) + np.pi) % (2 * np.pi) - np.pi)
    blur = np.exp(-0.5 * (np.arange(-30, 31) / 10) ** 2)
    turn = np.convolve(np.r_[turn[-30:], turn, turn[:30]], blur / blur.sum(), "valid")
    weight = length / length.sum() + turn / turn.sum()
    at = np.r_[0, np.cumsum(weight)] / weight.sum()
    closed = np.vstack([ring, ring[:1]])
    t = np.arange(n) / n
    return np.c_[np.interp(t, at, closed[:, 0]), np.interp(t, at, closed[:, 1])]


def _simple_rings(node: Loft):
    """Polygons with a few vertices each (slits): use the vertices as they are."""
    rings = []
    for _, poly in node.stations:
        coords = np.array(poly.exterior.coords)[:-1]
        if len(coords) > 50:
            return None
        if not poly.exterior.is_ccw:
            coords = coords[::-1]
        rings.append(np.roll(coords, -int(np.argmax(coords[:, 0] + 1e-6 * coords[:, 1])), axis=0))
    return rings if len({len(r) for r in rings}) == 1 else None


CORNER_ANGLE = 60.0   # degrees of turn that make a vertex a corner in a non-smooth section
RUN_POINTS = 120      # spline points per curved run between corners


def _corners(poly):
    """Outline points (CCW) and each vertex's turning angle in degrees."""
    coords = np.array(poly.exterior.coords)[:-1]
    if not poly.exterior.is_ccw:
        coords = coords[::-1]
    a, b = coords - np.roll(coords, 1, axis=0), np.roll(coords, -1, axis=0) - coords
    turn = np.degrees(np.abs(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], (a * b).sum(axis=1))))
    return coords, turn


def _corner_runs(coords, turn, k: int):
    """Split an outline at its k sharpest corners: a list of point runs, each starting and ending
    on a corner, beginning at the corner with the largest X."""
    corners = np.sort(np.argsort(-turn)[:k])
    start = corners[np.argmax(coords[corners, 0] + 1e-6 * coords[corners, 1])]
    coords = np.roll(coords, -start, axis=0)
    corners = sorted((corners - start) % len(coords)) + [len(coords)]
    closed = np.vstack([coords, coords[:1]])
    return [closed[i:j + 1] for i, j in zip(corners[:-1], corners[1:])]



def planform(node):
    """A node that is a prism along Y (Boxes turned about Y, Cylinders along Y, and their unions,
    intersections and differences) as a shapely shape in the (X, Z) plane."""
    from shapely import affinity
    from shapely.geometry import Point, box
    from shapely.ops import unary_union
    if isinstance(node, Box):
        m = np.asarray(node.matrix)
        if not np.allclose(m[1, :3], [0, 1, 0]):
            raise ValueError(f"'{node.name}' is not a prism along Y")
        sx, _, sz = node.size
        return affinity.affine_transform(box(-sx / 2, -sz / 2, sx / 2, sz / 2),
                                         [m[0, 0], m[0, 2], m[2, 0], m[2, 2], m[0, 3], m[2, 3]])
    if isinstance(node, Cylinder):
        (x0, _, z0), (x1, _, z1) = node.p0, node.p1
        if abs(x1 - x0) > 1e-9 or abs(z1 - z0) > 1e-9:
            raise ValueError(f"'{node.name}' is not a prism along Y")
        return Point(x0, z0).buffer(node.radius, 32)
    if isinstance(node, Union):
        return unary_union([planform(c) for c in node.children])
    if isinstance(node, Intersection):
        out = planform(node.children[0])
        for c in node.children[1:]:
            out = out.intersection(planform(c))
        return out
    if isinstance(node, Difference):
        out = planform(node.base)
        for c in node.cutters:
            out = out.difference(planform(c))
        return out
    raise TypeError(f"'{node.name}' ({type(node).__name__}) is not a prism along Y")


def _merged(cutters: list) -> list:
    """The same straight hole or slit cut zone by zone, as one cutter through the piece (guide 1.4)."""
    out = []
    for c in cutters:
        prev = next((o for o in out if type(o) is type(c) and o.name == c.name), None)
        if (isinstance(c, Cylinder) and prev is not None and c.radius == prev.radius
                and np.allclose([*prev.p0[:2], *prev.p1[:2]], [*c.p0[:2], *c.p1[:2]]) and abs(prev.p1[2] - c.p0[2]) < 1e-6):
            out[out.index(prev)] = Cylinder(prev.p0, c.p1, c.radius, c.name)
        elif (isinstance(c, Loft) and prev is not None and c.name.endswith(" slit")
              and abs(prev.stations[-1][0] - c.stations[0][0]) < 1e-6):
            out[out.index(prev)] = replace(prev, stations=prev.stations + c.stations[1:])
        else:
            out.append(c)
    return out


def _cutters(piece: Piece) -> list:
    # the rib zones first: built after a hole cylinder, a zone's skin band can come out faulty (new_wing
    # piece 2 with ribs in the plug)
    return sorted(_merged(piece.cutters), key=lambda c: not isinstance(c, RibBody))


def _leaves(piece: Piece, cutters: list) -> list:
    """Every loft and cylinder the piece's build takes, in a fixed order: what the base part holds."""
    out, seen = [], set()

    def walk(n):
        if isinstance(n, (Loft, Cylinder)):
            if id(n) not in seen:
                seen.add(id(n))
                out.append(n)
        elif isinstance(n, (Union, Intersection)):
            for c in n.children:
                walk(c)
        elif isinstance(n, Difference):
            for c in [n.base, *n.cutters]:
                walk(c)
        elif isinstance(n, RibBody):
            for c in [n.wing, n.inner, n.upper, n.lower, *n.clear]:
                walk(c)
    for n in [piece.body, *cutters]:
        walk(n)
    return out


def base_bodies(pieces: list) -> list:
    """What the wing base part holds, piece by piece: (piece name, its lofts and cylinders) in the order
    the base part numbers its bodies. The base part is built from this and kept while it stays the same."""
    return [(piece.name, _leaves(piece, _cutters(piece))) for piece in pieces]
