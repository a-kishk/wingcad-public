"""2D views of a spec for previews: the planform with its ribs, and one section.

Everything here is derived from the same rib slabs and full-depth zones the recipe cuts, so the preview
shows the pattern that will be built. Planform coordinates are (X along the chord, Z along the span).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .airfoil import find_airfoil
from .backends.sections import planform as prism_planform
from .csg import Box, Cylinder
from .geometry import Aileron, Hole, Wing, aileron_layout, layout, ribbed_zone
from .recipe import COVE_CLEAR, _zones, full_depth_zones, pillar_nodes, rib_groups, servo_split
from .spec import MIN_LINE, WingSpec, spec_to_dict


@dataclass
class Planform:
    outline: Polygon                                  # LE / TE in (X, Z)
    ribs: list = field(default_factory=list)          # LineStrings in (X, Z)
    full_depth: object = None                         # shapely geometry: ribs here run skin to camber split
    cuts: list = field(default_factory=list)          # span stations of the cuts
    adjoining: list = field(default_factory=list)     # (z0, z1) of every adjoining section
    holes: list = field(default_factory=list)         # (name, x, z0, z1, diameter)
    surfaces: list = field(default_factory=list)      # SurfacePlan: the aileron, if on
    frame: tuple = None                               # (x0, y0, x1, y1) taking in every section of the wing


@dataclass
class SurfacePlan:
    """The aileron in planform, (X, Z)."""
    kind: str                                         # "aileron"
    shape: Polygon                                    # hinge line (nose front) to TE
    cuts: list                                        # span stations where it is split
    ribs: list                                        # its ribs, LineStrings
    full: object                                      # its full-depth area
    axle: list                                        # the axle's two ends, sockets included
    notch: Polygon                                    # the wing's cut-out for it (cove front to TE)
    servo: tuple = None                               # (x0, x1, z0, z1) of its servo pocket, if any


def _segment(node: Box) -> LineString:
    """Centre line of a rib slab in planform."""
    m = node.matrix
    c = np.array([m[0, 3], m[2, 3]])
    d = np.array([m[0, 2], m[2, 2]]) * node.size[2] / 2
    return LineString([c - d, c + d])


def _zone_ribs(wing: Wing, za: float, zb: float) -> list:
    out = []
    for slabs, lo, hi, _ in rib_groups(wing, za, zb):
        clip = box(lo, za, hi, zb)
        for s in slabs:
            g = _segment(s).intersection(clip)
            if not g.is_empty:
                out.append(g)
    return out


def _zone_full(wing: Wing, za: float, zb: float):
    """Full-depth area of a zone: node discs, and bands (boxes, or a TE band's turned boxes cut to their
    stretch) clipped to the zone's span."""
    shapes = []
    for n in full_depth_zones(wing, za, zb):
        if isinstance(n, Cylinder):
            shapes.append(Point(n.p0[0], n.p0[2]).buffer(n.radius))
        else:
            g = prism_planform(n)
            if not g.is_empty:
                x0, _, x1, _ = g.bounds
                shapes.append(g.intersection(box(x0 - 1, za, x1 + 1, zb)))
    return unary_union(shapes) if shapes else Polygon()


def _rib_layout(shape: Wing, pieces: list, zs: np.ndarray, outline: Polygon):
    """Ribs (LineStrings in (X, Z)) and full-depth area of `shape` over its pieces, clipped to `outline`."""
    spec = shape.spec
    ribs, full = [], []
    for p in pieces:
        for za, zb in _zones(shape, p):
            ribs += _zone_ribs(shape, za, zb)
            full.append(_zone_full(shape, za, zb))
    # where the airfoil is thinner than two ribs, every rib runs full depth (the TE zone)
    thin = []
    for z0, z1 in zip(zs, zs[1:]):
        inner = shape.inset((z0 + z1) / 2)
        o = shape.outline((z0 + z1) / 2).bounds
        ib = inner.bounds if not inner.is_empty else (o[2], 0, o[2], 0)
        thin.append(box(ib[2], z0, o[2] + 1, z1))
        thin.append(box(o[0] - 1, z0, ib[0], z1))
    ribbed = unary_union([box(-1e4, za, 1e4, zb) for za, zb in (ribbed_zone(spec, p, shape.root_wedge())
                                                                 for p in pieces)])
    full_depth = unary_union(full + [unary_union(thin).intersection(ribbed)]).intersection(outline)
    return [g for g in (r.intersection(outline) for r in ribs) if not g.is_empty], full_depth


def planform(wing: Wing, step: float = 5.0) -> Planform:
    spec = wing.spec
    zs = np.union1d(np.r_[np.arange(0.0, spec.span, step), spec.span], wing.kinks())
    bounds = [wing.outline(z).bounds for z in zs]
    le = [(b[0], z) for b, z in zip(bounds, zs)]
    te = [(b[2], z) for b, z in zip(bounds, zs)]
    outline = Polygon(le + te[::-1])
    frame = (min(b[0] for b in bounds), min(b[1] for b in bounds), max(b[2] for b in bounds), max(b[3] for b in bounds))

    holes = []
    for p in layout(spec):
        for za, zb in _zones(wing, p):
            for h in wing.holes((za + zb) / 2, p.index):
                if h.name == "rear_spar":
                    holes.append((h.name, h.center[0], za, zb, h.diameter))
    ribs, full_depth = _rib_layout(wing, layout(spec), zs, outline)
    holes.insert(0, ("front_spar", 0.0, 0.0, spec.span, spec.spar_hole))
    adj = spec.pieces.adjoining_length
    plan = Planform(outline, ribs, full_depth, list(spec.pieces.cuts),
                    [(c, c + adj) for c in spec.pieces.cuts] + ([(0.0, wing.root_wedge())] if wing.root_wedge() else []),
                    holes, frame=frame)
    for surface in wing.surfaces:
        plan.surfaces.append(_surface_plan(wing, surface, outline, plan.holes, step))
    return plan


def _surface_plan(wing: Wing, s, outline: Polygon, holes: list, step: float) -> SurfacePlan:
    spec, a = wing.spec, s.aileron
    az = np.linspace(a.start, a.end, 12)
    nose = [(s.nose(z)[0] - s.nose(z)[2], z) for z in az]
    te = [(wing.airfoil_outline(z).bounds[2], z) for z in az]
    shape = Polygon(nose + te[::-1])
    nz = np.linspace(*s.notch_span(), 12)
    cove = [(s.nose(z)[0] - s.nose(z)[2] - a.gap, z) for z in nz]
    notch = Polygon(cove + [(outline.bounds[2] + 5, z) for z in nz[::-1]]).intersection(outline)
    for z0, z1 in s.sockets():
        holes.append((s.axle_name, s.axle_center((z0 + z1) / 2)[0], z0, z1, s.axle_hole))
    # the axle is straight: from the start of the first socket to the end of the last (or the surface's ends)
    ends = s.sockets() or [(a.start, a.end)]
    axle = [(s.axle_center(z)[0], z) for z in (ends[0][0], ends[-1][1])]
    parts = aileron_layout(spec)
    az = np.r_[np.arange(a.start, a.end, step), a.end]
    ribs, full = _rib_layout(Aileron(wing, s), parts, az, shape)
    servo = None
    if s.servo:
        x0, _, x1, _ = s.pocket().bounds
        servo = (x0, x1, *s.servo_span())
    return SurfacePlan(s.kind, shape, [p.z0 for p in parts[1:]], ribs, full, axle, notch, servo)


@dataclass
class Section:
    z: float
    piece: int                                        # 0-based index of the piece this station is printed in
    adjoining: bool                                   # station is in an adjoining section (no ribs)
    outline: Polygon
    inset: Polygon
    split: LineString
    holes: list                                       # geometry.Hole
    slits: list = field(default_factory=list)         # LineStrings in (X, Y)
    aileron: Polygon = None                           # the aileron's section at this station, if any
    aileron_holes: list = field(default_factory=list)
    aileron_slits: list = field(default_factory=list)  # empty in the aileron's adjoining sections
    pocket: Polygon = None                            # the servo pocket, if this station has one


def _slits(shape: Wing, z: float, outline: Polygon, inset: Polygon, holes: list, cove: list, keep: list,
           ribs: list, full_depth, columns: list = ()) -> list:
    """Rib slits at station z in (X, Y): skin to rib height, or skin to skin where the rib runs full depth."""
    level = LineString([(-1e4, z), (1e4, z)])
    xs = []
    for r in ribs:
        g = r.intersection(level)
        for pt in getattr(g, "geoms", [g]):
            if isinstance(pt, Point):
                xs.append(pt.x)
    y0, y1 = outline.bounds[1] - 1, outline.bounds[3] + 1
    rings = unary_union([Point(h.center).buffer(h.diameter / 2 + shape.spec.thin.spar_clearance) for h in holes]
                        + [Point(c.center).buffer(c.diameter / 2) for c in cove] + keep)
    band = outline.difference(inset)
    out = []
    for x in sorted(xs):
        cut = LineString([(x, y0), (x, y1)])
        full = full_depth.contains(Point(x, z)) and not any(lo <= x <= hi for lo, hi in columns)
        g = cut.intersection(outline if full else band).difference(rings)
        out += [s for s in getattr(g, "geoms", [g]) if isinstance(s, LineString) and not s.is_empty]
    return out


def section(wing: Wing, z: float, plan: Planform = None) -> Section:
    spec = wing.spec
    plan = plan or planform(wing)
    pieces = layout(spec)
    piece, adjoining = pieces[-1], True
    for p in pieces:
        za, zb = ribbed_zone(spec, p, wing.root_wedge())
        if za <= z <= zb:
            piece, adjoining = p, False
            break
    else:
        piece = next((p for p in pieces if p.z0 <= z <= p.z1), pieces[-1])
    notched = wing.notched(z)
    outline = wing.outline(z, notched)
    holes = wing.holes(z, piece.index)
    cove = []
    if notched:
        s = wing.surface_at(z)
        x, y, r = s.nose(z)
        cove = [Hole("cove", (x, y), 2 * (r + s.aileron.gap + spec.rib_height(z) + COVE_CLEAR))]
    split_holes, columns, keep = holes + cove, [], []
    servo = wing.servo_at(z) if not adjoining else None
    if servo:
        split_holes, columns = servo_split(wing, z, split_holes)
        keep = [servo.servo_keepout(z)]
    sec = Section(z, piece.index, adjoining, outline, wing.inset(z, notched), wing.split_line(z, split_holes), holes)
    if keep:
        sec.pocket = servo.pocket()
    for s, sp in zip(wing.surfaces, plan.surfaces):
        if s.aileron.start <= z <= s.aileron.end:
            ail = Aileron(wing, s)
            sec.aileron, sec.aileron_holes = ail.outline(z), ail.holes(z, 0)
            if any(za <= z <= zb for za, zb in (ribbed_zone(spec, p) for p in aileron_layout(spec))):
                sec.aileron_slits = _slits(ail, z, sec.aileron, ail.inset(z), sec.aileron_holes, [], [],
                                           sp.ribs, sp.full)
            break
    if adjoining:
        return sec
    sec.slits = _slits(wing, z, outline, sec.inset, holes, cove, keep, plan.ribs, plan.full_depth, columns)
    if keep:
        x, y = servo.servo_slit()
        sec.slits.append(LineString([(x, y), (x, outline.bounds[3] + 1)]).intersection(outline))
    return sec


def grid_as_freehand(wing: Wing, pattern: str = None) -> tuple[list, list]:
    """The grid pattern of the spec's rib fields (`pattern` diamond, truss or honeycomb; default: the spec's own) as
    freehand data: (lines, discs). Lines are clipped a little outside the planform so every rib still runs
    past the skin, and the full-depth discs around the pillar_lines nodes become pillar_discs."""
    spec = copy.deepcopy(wing.spec)
    spec.ribs.pattern = pattern or (spec.ribs.pattern if spec.ribs.pattern != "freehand" else "truss")
    grid = Wing(spec)
    zs = np.r_[np.arange(0.0, spec.span, 5.0), spec.span]
    bounds = [wing.airfoil_outline(z).bounds for z in zs]
    outline = Polygon([(b[0], z) for b, z in zip(bounds, zs)] + [(b[2], z) for b, z in zip(bounds, zs)][::-1])
    area = outline.buffer(5.0, join_style=2).intersection(box(-1e4, 0.0, 1e4, spec.span))
    lines = []
    for slabs, lo, hi, _ in rib_groups(grid, 0.0, spec.span):
        clip = area.intersection(box(lo, -1e4, hi, 1e4))
        for s in slabs:
            g = _segment(s).intersection(clip)
            for seg in getattr(g, "geoms", [g]):
                if isinstance(seg, LineString) and seg.length >= MIN_LINE:
                    (xa, za), (xb, zb) = seg.coords[0], seg.coords[-1]
                    lines.append([round(v, 2) for v in ((xa, za, xb, zb) if za <= zb else (xb, zb, xa, za))])
    discs = []
    for n in pillar_nodes(grid, 0.0, spec.span):
        x, z = n.p0[0], n.p0[2]
        if outline.distance(Point(x, z)) < n.radius:
            discs.append([round(float(x), 2), round(float(z), 2), float(n.radius)])
    return sorted(lines, key=lambda l: (l[1], l[0])), discs


def hole_clearance(wing: Wing, step: float = 10.0) -> tuple[float, float, str]:
    """Thinnest wall between a spar or axle hole and the skin: (wall mm, span station, hole name).
    Dihedral and taper move the holes towards the skin; the guide asks for some room to spare."""
    spec = wing.spec
    worst = (float("inf"), 0.0, "")
    parts = [(wing, p) for p in layout(spec)]
    for s in wing.surfaces:
        parts += [(Aileron(wing, s), p) for p in aileron_layout(spec)]
    for shape, p in parts:
        kinks = [k for k in wing.kinks() if p.z0 < k < p.z1]  # a panel's thinnest wall may sit at its end
        for z in np.union1d(np.r_[np.arange(p.z0, p.z1, step), p.z1], kinks):
            section = shape.outline(z, shape.notched(z))
            for h in shape.holes(z, p.index):
                wall = section.exterior.distance(Point(h.center)) - h.diameter / 2
                if not section.contains(Point(h.center)):
                    wall = -h.diameter / 2
                worst = min(worst, (wall, float(z), h.name))
    return worst


# Spec fields that none of Wing's cached sections (the airfoil and notched outlines, the rib-height insets, the
# aileron's nose at each station) depend on, by part of the spec. Anything not named, a new field too, is in the
# key, so changing it starts the sections afresh rather than leaving them stale.
NOT_IN_SECTIONS = {
    "": ("name", "weight", "dihedral", "root_dihedral", "print_thickness"),
    "spar": ("rod", "rear", "min_wall"),
    "pieces": ("cuts", "adjoining_length", "sleeve_offset", "max_print_height", "bed_x", "bed_y", "sides"),
    "ribs": ("pattern", "angle", "front_pitch", "rear_pitch", "offset", "origin_z", "wall", "pillar_lines",
             "pillar_node_radius", "pillar_bands", "pillar_discs", "lines", "drawing_file", "drawing_lines",
             "drawing_discs", "drawing_scale", "drawing_x", "drawing_z"),
    "aileron": ("axle", "socket"),
    "servo": ("enabled", "end", "width", "height", "depth", "cable_width", "cable_height", "axle_gap", "axle_drop"),
    "caps": ("enabled", "clearance", "wall", "depth", "wing_plate", "screw_hole", "aileron_plate", "horn_from_te",
             "horn_depth", "horn_width", "horn_tip", "horn_thickness"),
    "thin": ("rib", "slit", "camber_split", "spar_clearance", "poke"),
    "resolution": ("section_points", "station_spacing", "step_station_spacing", "stl_tolerance"),
}


def airfoil_files(spec: WingSpec) -> list:
    """The spec's airfoil files as they are now: (path, modification time), None for a NACA section."""
    files = []
    for ref in [spec.airfoil, spec.tip_airfoil] + [s.airfoil for s in spec.sections]:
        path = find_airfoil(ref, spec.base_dir) if ref else None
        files.append((str(path), path.stat().st_mtime) if path else None)
    return files


def section_key(spec: WingSpec) -> str:
    """Everything Wing's cached sections depend on: two specs with the same key have the same sections."""
    data = spec_to_dict(spec)
    for part, names in NOT_IN_SECTIONS.items():
        fields = data[part] if part else data
        for name in names:
            fields.pop(name)
    return repr((data, str(spec.base_dir), airfoil_files(spec)))


def keep_sections(wing: Wing, memo):
    """Hand the sections worked out for the last preview on to the new wing when its spec doesn't change them:
    a rib, cut or cap edit then skips rebuilding every station's outlines. memo is what the last call returned."""
    key = section_key(wing.spec)
    if memo and memo[0] == key:
        wing._cache = memo[1]
    return key, wing._cache
