"""Vase-mode layer check: every print layer must be one outline with no holes.

This is the rule the whole design guide works towards. A layer that fails would make the slicer
add a travel move (an island or an enclosed hole) when printing with spiralized outer contours.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import manifold3d as mf


@dataclass
class LayerProblem:
    z: float
    outlines: int
    holes: int


@dataclass
class CheckResult:
    layers: int
    problems: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def summary(self) -> str:
        if self.ok:
            return f"PASS: {self.layers} layers, each one outline with no holes"
        lines = [f"FAIL: {len(self.problems)} of {self.layers} layers break the single-outline rule"]
        for p in self.problems[:10]:
            lines.append(f"  z={p.z:7.2f} mm: {p.outlines} outlines, {p.holes} holes")
        if len(self.problems) > 10:
            lines.append(f"  ... {len(self.problems) - 10} more")
        return "\n".join(lines)


def _signed_area(ring) -> float:
    r = np.asarray(ring)
    x, y = r[:, 0], r[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def check_layers(part: mf.Manifold, layer_height: float = 0.2, min_area: float = 0.5, tick=None) -> CheckResult:
    """Slice along Z (print direction). Islands and holes smaller than `min_area` mm^2 are ignored.
    `tick(done, total)` is called after every layer."""
    lo, hi = part.bounding_box()[2], part.bounding_box()[5]
    zs = np.arange(lo + layer_height / 2, hi, layer_height)
    problems = []
    for i, z in enumerate(zs):
        if tick:
            tick(i, len(zs))
        section = part.slice(float(z))
        outlines = holes = 0
        for comp in section.decompose():
            if comp.area() < min_area:
                continue
            outlines += 1
            for ring in comp.to_polygons():
                a = _signed_area(ring)
                if a < 0 and -a >= min_area:
                    holes += 1
        if outlines != 1 or holes:
            problems.append(LayerProblem(float(z), outlines, holes))
    if tick:
        tick(len(zs), len(zs))
    return CheckResult(len(zs), problems)


def from_trimesh(tm) -> mf.Manifold:
    """A trimesh as a manifold, at the float32 precision an STL file stores."""
    return mf.Manifold(mf.Mesh(vert_properties=np.asarray(tm.vertices, np.float32),
                               tri_verts=np.asarray(tm.faces, np.uint32)))


def check_file(path, layer_height: float = 0.2, axis: int = 2, min_area: float = 0.5, tick=None) -> CheckResult:
    import trimesh
    tm = trimesh.load(str(path), force="mesh")
    if axis != 2:
        tm.vertices = np.roll(tm.vertices, 2 - axis, axis=1)
    return check_layers(from_trimesh(tm), layer_height, min_area, tick)


@dataclass
class SolidResult:
    """End caps print solid in an ordinary slicer: they only need to be one closed body."""
    bodies: int
    closed: bool

    @property
    def ok(self) -> bool:
        return self.closed and self.bodies == 1

    def summary(self) -> str:
        if self.ok:
            return "PASS: one closed solid (an end cap: prints solid, so no vase layer check)"
        what = "not closed" if not self.closed else f"{self.bodies} separate bodies"
        return f"FAIL: an end cap must be one closed solid, this one is {what}"


def check_solid(path) -> SolidResult:
    """An end cap's file (STL or STEP): one closed body."""
    if str(path).lower().endswith((".step", ".stp")):
        from .backends import occ
        solids = occ.solids(occ.read_step(path))
        return SolidResult(len(solids), all(occ.is_valid(s) for s in solids) and bool(solids))
    import trimesh
    tm = trimesh.load(str(path), force="mesh")
    part = from_trimesh(tm)
    return SolidResult(len(part.decompose()), part.status() == mf.Error.NoError and tm.is_watertight)


def _wire_area(wire) -> float:
    """Area inside a section's inner wire. A plane through a vertex can leave a wire with no edges
    (a point); that is no hole."""
    from .backends import occ
    try:
        return occ.area(occ.face(wire))
    except Exception:  # not planar (a point), or OpenCascade could not make the face
        return 0.0


def _step_layers(path, zs, min_area: float) -> list:
    """The problems on these layers of a STEP file (one worker's share of check_step)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from .backends import occ
    shape = occ.read_step(path)
    problems = []
    for z in zs:
        section = BRepAlgoAPI_Common(shape, occ.plane_rect(z)).Shape()
        faces = [f for f in occ.faces(section) if occ.area(f) >= min_area]
        holes = sum(1 for f in faces for w in occ.inner_wires(f) if _wire_area(w) >= min_area)
        if len(faces) != 1 or holes:
            problems.append(LayerProblem(float(z), len(faces), holes))
    return problems


MESH_TOLERANCE = 0.01  # mm: how far the fast checks' mesh may stray from the exact STEP surface (slits are 0.1 mm)


def mesh_step(path) -> mf.Manifold:
    """A STEP file's exact shape meshed to within MESH_TOLERANCE, as a manifold (float32, as an STL stores it).
    ValueError if the mesh is not one closed surface: a check of a broken mesh would prove nothing."""
    import tempfile
    from pathlib import Path
    import trimesh
    from .backends import occ
    with tempfile.TemporaryDirectory() as tmp:
        stl = Path(tmp) / "mesh.stl"
        occ.write_stl(occ.read_step(path), stl, MESH_TOLERANCE, angular_tolerance=0.1, relative=False)
        part = from_trimesh(trimesh.load(str(stl), force="mesh"))
    if part.status() != mf.Error.NoError or part.is_empty():
        raise ValueError(f"{path}: the mesh of the STEP is not one closed surface ({part.status()}), "
                         f"use the exact check (without --fast)")
    return part


def check_step_fast(path, layer_height: float = 0.2, min_area: float = 0.5) -> CheckResult:
    """The layer check on a fine mesh of the STEP (to 0.01 mm) instead of its exact surfaces: seconds instead of
    minutes, the same layers and rules as check_step. CI uses it on pull requests; the exact check still runs on
    every merge and in the weekly full MK3 run."""
    return check_layers(mesh_step(path), layer_height, min_area)


def check_step(path, layer_height: float = 0.2, min_area: float = 0.5, jobs: int = 0, every: int = 1) -> CheckResult:
    """Layer check on a STEP file's exact geometry (no meshing): cut it with a plane at every
    layer and count the faces and holes in the section. Slow, about 1 s per layer on one core.
    The span (print direction) must be Z, as wingcad writes it.
    `jobs` worker processes share the layers (0: one per CPU core, at most 8: each holds its own copy
    of the part); `every` checks only every n-th layer, a quick sample of a long piece."""
    import os
    from concurrent.futures import ProcessPoolExecutor
    from .backends import occ
    bb = occ.bounds(occ.read_step(path))
    zs = np.arange(bb[2] + layer_height / 2, bb[5], layer_height)[::max(1, every)]
    jobs = min(jobs or min(os.cpu_count() or 1, 8), len(zs))
    if jobs <= 1:
        return CheckResult(len(zs), _step_layers(path, zs, min_area))
    # interleaved shares, so every worker gets an even mix of easy and busy layers
    with ProcessPoolExecutor(jobs) as pool:
        shares = pool.map(_step_layers, [path] * jobs, [zs[i::jobs] for i in range(jobs)], [min_area] * jobs)
        problems = sorted((p for share in shares for p in share), key=lambda p: p.z)
    return CheckResult(len(zs), problems)


@dataclass
class Mismatch:
    z: float
    step: float
    stl: float


@dataclass
class CompareResult:
    """A STEP piece against the STL of the same piece, section by section. The two agree to a few
    hundredths of a percent; a cut that went wrong in OpenCascade (a sliver handed back, a chunk left in
    or cut away) shows as a far larger difference. Single missing slits are too small to show: the build
    reports those itself."""
    stations: int
    tolerance: float
    mismatches: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.mismatches

    def summary(self) -> str:
        if self.ok:
            return f"PASS: STEP matches the STL at {self.stations} sections (area within {self.tolerance:.1%})"
        lines = [f"FAIL: STEP and STL section areas differ by more than {self.tolerance:.1%} at "
                 f"{len(self.mismatches)} of {self.stations} sections"]
        for m in self.mismatches[:10]:
            lines.append(f"  z={m.z:7.2f} mm: STEP {m.step:.1f} mm2, STL {m.stl:.1f} mm2")
        if len(self.mismatches) > 10:
            lines.append(f"  ... {len(self.mismatches) - 10} more")
        return "\n".join(lines)


def _area(face) -> float:
    """A face's area to 1e-7 (the default integration can be off by over 1% on a section face
    bounded by long splines)."""
    from .backends import occ
    return occ.area(face, 1e-7)


def compare_step_stl(step_path, stl_path, stations: int = 60, tolerance: float = 0.005,
                     fast: bool = False) -> CompareResult:
    """Section area of the STEP and the STL at `stations` heights, within `tolerance` (relative).
    `fast` slices a fine mesh of the STEP (mesh_step) instead of its exact surfaces."""
    import trimesh
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from .backends import occ
    shape = None if fast else occ.read_step(step_path)
    fine = mesh_step(step_path) if fast else None
    mesh = from_trimesh(trimesh.load(str(stl_path), force="mesh"))
    lo, hi = mesh.bounding_box()[2], mesh.bounding_box()[5]
    # off the 0.2 mm layer grid, so no section lands on a loft station or a piece end
    zs = np.linspace(lo, hi, stations + 2)[1:-1] + 0.0137
    out = []
    for z in zs:
        if fast:
            a_step = fine.slice(float(z)).area()
        else:
            section = BRepAlgoAPI_Common(shape, occ.plane_rect(z)).Shape()
            a_step = sum(_area(f) for f in occ.faces(section))
        a_stl = mesh.slice(float(z)).area()
        if abs(a_step - a_stl) > tolerance * a_stl:
            out.append(Mismatch(float(z), a_step, a_stl))
    return CompareResult(len(zs), tolerance, out)
