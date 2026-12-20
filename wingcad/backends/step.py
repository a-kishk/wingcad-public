"""STEP backend: evaluates the same CSG tree with OpenCascade (through occ.py) and writes a STEP file.

Slower than the mesh backend (a few minutes per piece), so it is meant for checking pieces in
SolidWorks, not for iterating. What keeps OpenCascade fast and complete:
  * the ribs are built the way the design guide builds them in SolidWorks (csg.RibBody): every rib
    line is merged in 2D into one planform outline and extruded as ONE solid, which is combined with
    the wing and cut to rib height as a whole. One slab per rib instead (hundreds of cutters) spent
    most of the time intersecting the cutters with each other, and the newer OpenCascade (8.0) could
    not cut them in one boolean at all;
  * the cutter solids (a handful per piece) are subtracted in two booleans, in the guide's order:
    holes, slits and cut-outs first, then the rib bodies;
  * batches of a few tools are kept only as a fallback if the single boolean fails.
"""
from __future__ import annotations

import time

import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.collections import List_TopoDS_Shape
from OCP.gp import gp_Trsf

from . import occ

from ..csg import Box, Cylinder, Difference, Intersection, Loft, Piece, RibBody, Union, oriented_ring, root_plane
from .sections import (CORNER_ANGLE, RUN_POINTS, STEP_POINTS, _corner_runs, _corners, _simple_rings,
                       _spline_ring, planform)


def _wire(ring: np.ndarray, z: float, smooth: bool):
    pts = [(float(x), float(y), float(z)) for x, y in ring]
    if smooth:
        # ring[0] is the trailing edge: a closed (non-periodic) spline keeps the TE corner sharp
        return occ.wire([occ.spline_edge(pts + [pts[0]])])
    return occ.polygon_wire(pts, close=True)


def _run_edge(run: np.ndarray, z: float):
    from shapely.geometry import LineString
    line = LineString(run)
    chord = np.linalg.norm(run[-1] - run[0])
    if len(run) == 2 or line.length - chord < 1e-6:
        return occ.line_edge((*run[0], z), (*run[-1], z))
    pts = [line.interpolate(line.length * k / (RUN_POINTS - 1)).coords[0] for k in range(RUN_POINTS)]
    return occ.spline_edge([(x, y, z) for x, y in pts])


def _cornered_wires(node: Loft):
    """Sections with straight sides and sharp corners (the frame boxes either side of the camber
    split): straight edges stay lines and curved runs become splines, with corners kept exact.
    Every station is split at the same number of corners (the fewest any station has), so the
    loft joins matching edges. None if a station has fewer than two corners."""
    sections = [_corners(poly) for _, poly in node.stations]
    k = min(int((turn > CORNER_ANGLE).sum()) for _, turn in sections)
    if k < 2:
        return None
    runs = [_corner_runs(coords, turn, k) for coords, turn in sections]
    return [occ.wire([_run_edge(r, z) for r in rs]) for rs, (z, _) in zip(runs, node.stations)]


def _loft(node: Loft, n: int):
    simple = _simple_rings(node)
    wires = None
    if simple is not None:
        wires = [_wire(r, z, False) for r, (z, _) in zip(simple, node.stations)]
    elif node.corners:
        wires = _cornered_wires(node)
        if wires is None:
            wires = [_wire(oriented_ring(poly, node.points or n), z, False) for z, poly in node.stations]
    if wires is None:
        # Splines follow curved outlines closely with few points; many-sided polygons make
        # OpenCascade booleans very slow.
        wires = [_wire(_spline_ring(poly, min(node.points or n, STEP_POINTS)), z, True) for z, poly in node.stations]
    return occ.loft(wires, ruled=True)


def _box(node: Box):
    sx, sy, sz = node.size
    solid = occ.translated(occ.box(sx, sy, sz), -sx / 2, -sy / 2, -sz / 2)
    m = np.asarray(node.matrix)
    t = gp_Trsf()
    t.SetValues(*[float(v) for v in m[:3, :].ravel()])
    return occ.moved(solid, t)


def _cylinder(node: Cylinder):
    p0, p1 = np.asarray(node.p0, float), np.asarray(node.p1, float)
    d = p1 - p0
    h = float(np.linalg.norm(d))
    return occ.cylinder(node.radius, h, p0, d / h)


_solids = occ.solids


def _overlap(a, b) -> bool:
    ba, bb = occ.bounds(a), occ.bounds(b)
    return all(ba[i] <= bb[i + 3] and bb[i] <= ba[i + 3] for i in range(3))


def evaluate(node, n: int, cache: dict | None = None) -> list:
    """Evaluate to a list of solids. Lists are never fused or packed into one boolean argument:
    OpenCascade gives wrong answers when one argument is a compound of overlapping solids
    (crossing rib slabs), so intersections and differences are applied pairwise instead.
    Nodes shared between cutters (the skin bands, the sides) are evaluated once via `cache`."""
    if cache is None:
        cache = {}
    key = id(node)
    if key not in cache:
        cache[key] = (node, _evaluate(node, n, cache))  # keep node alive so its id stays unique
    return cache[key][1]


def _evaluate(node, n: int, cache: dict) -> list:
    if isinstance(node, Loft):
        return [_loft(node, n)]
    if isinstance(node, Box):
        return [_box(node)]
    if isinstance(node, Cylinder):
        return [_cylinder(node)]
    if isinstance(node, Union):
        return [s for c in node.children for s in evaluate(c, n, cache)]
    if isinstance(node, Intersection):
        out = evaluate(node.children[0], n, cache)
        for c in node.children[1:]:
            other = evaluate(c, n, cache)
            out = [s for a in out for b in other if _overlap(a, b) for s in _solids(occ.common(a, b))]
        return out
    if isinstance(node, Difference):
        out = evaluate(node.base, n, cache)
        cut = [s for c in node.cutters for s in evaluate(c, n, cache)]
        result = []
        for a in out:
            for b in cut:
                if _overlap(a, b):
                    a = occ.compound(_solids(occ.cut(a, [b])))
            result += _solids(a)
        return result
    if isinstance(node, RibBody):
        return _rib_body(node, n, cache)
    raise TypeError(f"unknown node {type(node).__name__}")


PRISM_Y = 1000.0  # mm either side of the chord line: through any section


def _prisms(shape) -> list:
    """Extrude (X, Z) polygons along Y through the wing: one solid per polygon, its holes kept."""
    from shapely.geometry import Polygon

    def wire(ring):
        return occ.polygon_wire([(float(x), -PRISM_Y, float(z)) for x, z in np.asarray(ring.coords)[:-1]],
                                close=True)
    out = []
    for poly in getattr(shape, "geoms", [shape]):
        if isinstance(poly, Polygon) and poly.area > 1e-9:
            poly = poly.simplify(1e-4)  # drops the near-collinear points the 2D union leaves
            face = occ.face(wire(poly.exterior), [wire(r) for r in poly.interiors])
            out.append(occ.extrude(face, (0, 2 * PRISM_Y, 0)))
    return out


def _common(a: list, b: list) -> list:
    return [s for x in a for y in b if _overlap(x, y) for s in _solids(occ.common(x, y))]


def _less(solids: list, tools: list) -> list:
    out = []
    for s in solids:
        near = [t for t in tools if _overlap(s, t)]
        out += _solids(occ.cut(s, near)) if near else [s]
    return out


def _rib_body(node: RibBody, n: int, cache: dict) -> list:
    """Guide 1.3-1.5: the lattice as one extrusion (the thin-feature Extruded Boss), combined with each
    side of the camber split of the wing (Combine Common + the thickened cut, done on the wing first: two
    lofts, so it costs next to nothing), then cut to rib height outside the full-depth zones (the boundary
    cuts) and clear of the holes (the clearance-ring cut)."""
    lattice = _prisms(planform(node.ribs))
    hollow = evaluate(node.inner, n, cache)
    if node.full_depth:
        full = planform(Union(node.full_depth))
        for c in node.columns:
            full = full.difference(planform(c))
        hollow = _less(hollow, _prisms(full))
    clear = [s for c in node.clear for s in evaluate(c, n, cache)]
    out = []
    for side in (node.upper, node.lower):
        half = evaluate(Intersection([node.wing, side]), n, cache)
        out += _less(_common(lattice, half), hollow + clear)
    return out


def _good(shape, solids: int, volume: float) -> bool:
    return occ.is_valid(shape) and len(_solids(shape)) <= solids and occ.volume(shape) >= 0.5 * volume


def _try_cut(part, tools: list):
    """Cut, or None if OpenCascade fails or returns a broken, split or mostly missing result."""
    try:
        result = occ.cut(part, tools)
    except Exception:  # OCP raises OCCT failures without a common base class
        return None
    return result if _good(result, len(_solids(part)), occ.volume(part)) else None


def _cut(part, tools: list, skipped: list, tick=None):
    """Cut a batch of tools. If OpenCascade fails on the batch, cut them one at a time and skip
    any single tool it cannot handle (reported, so the piece can be checked by hand).
    `tick(k)` is told how many tools of the batch are done while it goes one at a time."""
    result = _try_cut(part, tools)
    if result is not None:
        return result
    for k, tool in enumerate(tools):
        result = _try_cut(part, [tool])
        if result is None:
            skipped.append(tool)
        else:
            part = result
        if tick:
            tick(k + 1)
    return part


def _cut_all(part, tools: list):
    """All tools in one boolean. Returns (part, stray solids dropped), or None if OpenCascade fails.
    The cut can leave a sliver of a slit behind as a solid of its own (two cutters sharing a face);
    the STL has no such pieces, so small extra solids are dropped. Anything bigger means the part
    came apart, and counts as a failure. So does a result much smaller than the body: OpenCascade
    can report success and hand back only a sliver."""
    args, tl = List_TopoDS_Shape(), List_TopoDS_Shape()
    args.Append(part)
    for t in tools:
        tl.Append(t)
    op = BRepAlgoAPI_Cut()
    op.SetArguments(args)
    op.SetTools(tl)
    op.SetRunParallel(True)
    try:
        op.Build()
    except Exception:  # OCP raises OCCT failures without a common base class
        return None
    if not op.IsDone() or not BRepCheck_Analyzer(op.Shape()).IsValid():
        return None
    sized = sorted(((occ.volume(s), s) for s in _solids(op.Shape())), key=lambda vs: -vs[0])
    if not sized or sum(v for v, _ in sized[1:]) > 1e-3 * sized[0][0]:
        return None
    if sized[0][0] < 0.5 * occ.volume(part):  # slits and holes take a few %: the body itself went missing
        return None
    return sized[0][1], sized[1:]


def build(piece: Piece, n: int = 200, verbose: bool = False, batch: int = 20, report=None):
    """The finished part and how many cutter solids OpenCascade could not cut.
    Cut in the guide's order: the holes, slits and cut-outs through the solid body first (1.4), then the
    rib bodies subtracted (1.5, Combine Subtract). In one boolean, a rib lying exactly on a spar slit
    broke the cut; after the slit is in the body, the rib's coinciding faces are no trouble.
    `report` is a progress.Reporter (or None): it gets the step-prep and step-cut stages."""
    t0 = time.time()
    if report:
        report("stage", piece=piece.index + 1, stage="step-prep")
    body = piece.body
    parts = [s for c in (body.children if isinstance(body, Union) else [body]) for s in evaluate(c, n)]
    part = parts[0]
    for p in parts[1:]:
        part = occ.clean(occ.fuse(part, p))
    stages, cache = ([], []), {}  # (holes and cut-outs, rib bodies), each a list of (solid, cutter name)
    for i, c in enumerate(piece.cutters):
        stages[isinstance(c, RibBody)].extend((s, c.name) for s in evaluate(c, n, cache))
        if verbose:
            print(f"    cutter '{c.name}' ready: {sum(map(len, stages))} solids ({time.time() - t0:.0f} s)", flush=True)
        if report:
            report("progress", done=i + 1, total=len(piece.cutters))
    total = sum(map(len, stages))
    if report:
        report("stage", piece=piece.index + 1, stage="step-cut")
        report("progress", done=0, total=total)
    done, skipped = 0, []
    for stage, what in zip(stages, ("holes and cut-outs", "rib bodies")):
        if stage:
            part = _cut_stage(part, stage, what, skipped, batch, verbose, t0,
                              (lambda k, d=done: report("progress", done=d + k, total=total)) if report else None)
            done += len(stage)
    if skipped:
        where = sorted(set(skipped))
        print(f"    WARNING: OpenCascade could not cut {len(skipped)} of {total} cutter solids "
              f"({', '.join(where)}); those bits of slit are missing from the STEP (the STL has them)",
              flush=True)
    part = occ.translated(occ.clean(part), 0, 0, -piece.z0)
    if piece.root_tilt:
        b = occ.bounds(part)
        normal, offset = root_plane(piece.root_tilt, b[1], b[4])
        part = occ.keep_above(part, normal, offset)
        part = occ.rotated(part, (0, 1, 0), 180)
        part = occ.translated(part, 0, 0, -occ.bounds(part)[2])
    return part, len(skipped)


def _cut_stage(part, stage: list, what: str, skipped: list, batch: int, verbose: bool, t0: float, tick):
    """Cut one stage's (solid, name) tools in one boolean, or in batches if OpenCascade fails on that.
    The names of tools it could not cut at all go on `skipped`."""
    tools = [t for t, _ in stage]
    result = _cut_all(part, tools)
    if result is not None:
        part, strays = result
        if verbose:
            print(f"    cut the {what}: {len(tools)} solids in one go ({time.time() - t0:.0f} s)", flush=True)
            if strays:
                print(f"    dropped {len(strays)} loose sliver(s) inside slits, "
                      f"{sum(v for v, _ in strays):.2f} mm3", flush=True)
        if tick:
            tick(len(tools))
        return part
    if verbose:
        print(f"    one-go cut of the {what} failed, cutting in batches of {batch} ({time.time() - t0:.0f} s)",
              flush=True)
    missed = []
    for i in range(0, len(tools), batch):
        part = _cut(part, tools[i:i + batch], missed, (lambda k, i=i: tick(i + k)) if tick else None)
        if verbose:
            print(f"    cut {min(i + batch, len(tools))}/{len(tools)} ({time.time() - t0:.0f} s)", flush=True)
    skipped += [name for t, name in stage if any(t is m for m in missed)]
    return part


def build_to_file(piece: Piece, path, points: int, verbose: bool = False, report=None, mirrored=None) -> int:
    """Write the STEP file (a left wing half, as built) and, with `mirrored`, its mirror image there (the right half;
    `path` None writes only that); returns the number of cutter solids that could not be cut. `points` is the
    spec's resolution.section_points."""
    part, missing = build(piece, points, verbose, report=report)
    if report:
        report("stage", piece=piece.index + 1, stage="step-write")
    if path:
        occ.write_step(part, path)
    if mirrored:
        occ.write_step(occ.mirrored_x(part), mirrored)
    return missing


def export_mesh(part, path, tolerance: float = 0.01):
    occ.write_stl(part, path, tolerance=tolerance, angular_tolerance=0.1)
