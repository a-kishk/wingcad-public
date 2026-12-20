"""The design guide as code: one piece = a solid body minus a list of cutters.

Guide section -> here
  1.1 wing separation, 1.2 adjoining sections  -> body(): main loft + shrunk plug (ribbed like the rest, guide
                                                  6.3 ribs the base-side adjoining section too), sleeve left solid
  1.3 ribs                                     -> rib_groups() (patterns "diamond", "truss", "honeycomb", "freehand", "imported")
  1.3-1.5 the rib body (one per rib zone)      -> csg.RibBody: the lattice kept to the wing, rib height (inset
                                                  loft) except in the full-depth zones, clearance rings, split
                                                  at the camber line (Wing.sides(): through LE, hole centres, TE)
  1.4 spar holes                               -> holes and their slits
  1.6 aileron                                  -> notch_cutters() on the wing, geometry.Aileron for the aileron
  1.7 servo placement                          -> servo_cutters(), servo_split()
"""
from __future__ import annotations

import math

import numpy as np
from shapely.geometry import LineString, Polygon

from .csg import Box, Cylinder, Intersection, Loft, Piece, RibBody, Union, placement
from .geometry import Aileron, Hole, PieceLayout, Wing, _largest, aileron_layout, layout, ribbed_zone
from .spec import honeycomb_wall
from .rib_import import place

BIG = 600.0  # mm, comfortably larger than any section in Y
SIDE_POINTS = 1200  # the camber split must be followed closely: it is only 0.05 mm wide
COVE_CLEAR = 0.5  # mm: ribs keep a rib height plus this clear of the aileron cove (MK3 has none near it)
TE_FIN = 0.5  # mm: thickness of the fin under the full section's trailing edge where the plug ends


def _stations(za: float, zb: float, spacing: float, kinks=()) -> np.ndarray:
    """Loft stations from za to zb at most `spacing` apart, with one on every kink of the planform between
    them so the ruled faces bend where the planform does."""
    ends = [za, *sorted(k for k in kinks if za + 0.5 < k < zb - 0.5), zb]
    out = [za]
    for a, b in zip(ends, ends[1:]):
        n = max(1, int(math.ceil((b - a) / spacing)))
        out += list(np.linspace(a, b, n + 1)[1:])
    return np.array(out)


def _zones(wing: Wing, p: PieceLayout) -> list[tuple[float, float]]:
    """Ribbed zone, split where the holes or the section shape change (end of the rear spar, the aileron
    cut-out and the axle sockets either side of it)."""
    a, b = ribbed_zone(wing.spec, p, wing.root_wedge())
    if p.plug:  # the ribs run through the plug as well (its section shrunk: _plug_loft)
        a = p.z0
    zs = sorted({a, b, *(z for z in wing.breaks() if a + 0.5 < z < b - 0.5)})
    return list(zip(zs, zs[1:]))


def notch_cutters(wing: Wing, p: PieceLayout, spacing: float) -> list:
    """The aileron cut-out of a wing piece. In the plug (the shrunk adjoining section) the cove is
    opened up by the plug offset as well, so the plug still fits inside the next piece's sleeve all round."""
    return [c for s in wing.surfaces for c in _notch_cutters(wing, s, p, spacing)]


def _notch_cutters(wing: Wing, surface, p: PieceLayout, spacing: float) -> list:
    n0, n1 = surface.notch_span()
    adj, shrink = wing.spec.pieces.adjoining_length, wing.spec.pieces.sleeve_offset
    z_main = p.z0 + adj if p.plug else p.z0
    out = []
    for za, zb, grow, name in ((p.z0, z_main, shrink, "plug"), (z_main, p.z1, 0.0, "")):
        za, zb = max(za, n0), min(zb, n1)
        if zb - za < 1e-6:
            continue
        # run on past the piece's own ends so no face is shared with the body
        za -= 1.0 if za <= p.z0 else 0.0
        zb += 1.0 if zb >= p.z1 else 0.0
        stations = [(z, surface.notch(z, grow)) for z in _stations(za, zb, spacing, wing.kinks())]
        out.append(Loft(stations, False, f"{surface.kind} cut-out {name}".strip(), points=SIDE_POINTS, corners=True))
    return out


def servo_cutters(wing: Wing, p: PieceLayout) -> list:
    """The servo pockets and their slits up to the top skin. Both run 1 mm on into the cut-out at the open
    end (empty there: the pocket sits behind the cove), so no face is shared with the body."""
    out = []
    for s in wing.servos():
        s0, s1 = s.servo_span()
        a, b = ribbed_zone(wing.spec, p, wing.root_wedge())
        if not (a - 1e-6 <= s0 and s1 <= b + 1e-6):
            continue
        if s.servo.end == "outboard":
            s0 -= 1.0
        else:
            s1 += 1.0
        pocket = s.pocket()
        slit = _slit_rect(s.servo_slit(), wing.spec.thin.slit)
        out += [Loft([(s0, pocket), (s1, pocket)], False, f"{s.servo_name} pocket", points=SIDE_POINTS, corners=True),
                Loft([(s0, slit), (s1, slit)], False, f"{s.servo_name} slit")]
    return out


def servo_split(wing: Wing, z: float, holes: list) -> tuple[list, list]:
    """Where the zone has the servo pocket: the holes the camber split must run level through, and the
    chordwise columns where no rib may run full depth.

    The split runs level through the pocket at servo_level(), taking the axle's place (the axle lies in
    the rib-free zone around the pocket), so a full-depth rib above the pocket keeps to the upper skin and
    one below it to the lower skin. Where that level misses the rib-free zone (in front of the cable notch,
    towards the axle) a full-depth rib would leave a slit touching neither skin: no full-depth ribs there."""
    s = wing.servo_at(z)
    keep = s.servo_keepout(z)
    x0, _, x1, _ = keep.bounds
    y = s.servo_level()
    split = [h for h in holes if h.name != s.axle_name] + [Hole("servo", ((x0 + x1) / 2, y), x1 - x0)]
    level = LineString([(x0 - 1, y), (x1 + 1, y)]).intersection(keep)
    a, b = max(getattr(level, "geoms", [level]), key=lambda g: g.length).bounds[::2]
    columns = [(lo, hi) for lo, hi in ((x0 - 0.3, a + 0.3), (b - 0.3, x1 + 0.3)) if hi - lo > 0.6 + 1e-6]
    return split, columns


def _extent(wing: Wing, za: float, zb: float):
    xs = [wing.outline(z).bounds for z in (za, zb)]
    return min(b[0] for b in xs) - 5, max(b[2] for b in xs) + 5


def rib_groups(wing: Wing, za: float, zb: float) -> list[tuple[list, float, float, str]]:
    """The rib pattern in planform (X, Z) as (slabs, x_lo, x_hi, name) groups, each still to be clipped to x_lo..x_hi.

    Diagonals at +/- angle from the span run through the nodes (offset + k * 2 * pitch, origin_z), so nodes
    sit in columns every `pitch` mm along the chord. The pitch is front_pitch ahead of the offset column and
    rear_pitch behind it; when the two differ each side is its own group, split at the offset column.
    A truss adds a spanwise rib along every node column. A honeycomb has its own walls (honeycomb_walls()),
    with a spanwise rib along the node column where the two pitches meet. Freehand ribs are the spec's own
    lines, one slab each."""
    r = wing.spec.ribs
    t = wing.spec.thin.rib
    x0, x1 = _extent(wing, za, zb)
    if r.pattern == "freehand":
        return [(_line_slabs(r.lines, t, za, zb), x0 - 10, x1 + 10, "ribs")]
    if r.pattern == "imported":  # a drawing's curves are runs of short lines: overlap them like honeycomb walls
        return [(_line_slabs(place(r)[0], t, za, zb, extend=t), x0 - 10, x1 + 10, "ribs")]
    o = r.offset
    if r.front_pitch == r.rear_pitch:
        sides = [(r.front_pitch, x0 - 10, x1 + 10, "ribs")]
    else:
        # the two sides overlap by half a rib width at the node column: clipped exactly on a face of the
        # spanwise rib there, the clip and the rib leave faces a few nm apart that an STL can't hold
        sides = [(r.front_pitch, x0 - 10, o + t / 4, "front ribs"), (r.rear_pitch, o - t / 4, x1 + 10, "rear ribs")]
        sides = [s for s in sides if s[2] > s[1]]  # an aileron lies wholly behind the node column
    zc = (za + zb) / 2
    slope = math.tan(math.radians(r.angle))
    diag_len = 2 * math.hypot(x1 - x0, zb - za) + 2 * BIG
    span_len = (zb - za) + 4 * BIG
    groups = []
    if r.pattern == "honeycomb":
        for pitch, lo, hi, name in sides:
            # each wall half a rib width longer at both ends, so the three at a corner overlap
            slabs = _line_slabs(honeycomb_walls(r, pitch, lo, hi, za, zb), t, za, zb, extend=t)
            if r.front_pitch != r.rear_pitch:
                slabs.append(Box((t, BIG, span_len), placement(o, 0, zc), "spanwise seam"))
            groups.append((slabs, lo, hi, name))
        return groups
    for pitch, lo, hi, name in sides:
        slabs = []
        width = 2 * pitch
        for sign in (1, -1):
            # x = o + k * width + sign * slope * (z - origin_z) must cover lo..hi for every z in za..zb
            run = [sign * slope * (z - r.origin_z) for z in (za, zb)]
            k0 = int(math.floor((lo - o - max(run)) / width)) - 1
            k1 = int(math.ceil((hi - o - min(run)) / width)) + 1
            for k in range(k0, k1 + 1):
                x = o + k * width + sign * slope * (zc - r.origin_z)
                slabs.append(Box((t, BIG, diag_len), placement(x, 0, zc, sign * r.angle), f"diagonal {sign} {k}"))
        if r.pattern == "truss":
            k0 = math.ceil((max(lo, x0) - o) / pitch)
            k1 = math.floor((min(hi, x1) - o) / pitch)
            for k in range(k0, k1 + 1):
                slabs.append(Box((t, BIG, span_len), placement(o + k * pitch, 0, zc), f"spanwise {k}"))
        groups.append((slabs, lo, hi, name))
    return groups


def _line_slabs(lines: list, t: float, za: float, zb: float, extend: float = 0.0) -> list:
    """A slab along each freehand rib that reaches into za..zb, `extend` longer than the rib (half at each end)."""
    slabs = []
    for i, (xa, z0, xb, z1) in enumerate(lines):
        if max(z0, z1) < za - 1 or min(z0, z1) > zb + 1:
            continue
        angle = math.degrees(math.atan2(xb - xa, z1 - z0))
        slabs.append(Box((t, BIG, math.hypot(xb - xa, z1 - z0) + extend),
                         placement((xa + xb) / 2, 0, (z0 + z1) / 2, angle), f"line {i + 1}"))
    return slabs


def _honeycomb_frame(r, pitch: float) -> tuple[float, float, float]:
    """(h, wall, period): a slanted wall's run along the span, the spanwise walls' length and the span
    between one column's walls."""
    h = pitch / math.tan(math.radians(r.angle))
    wall = honeycomb_wall(r, pitch)
    return h, wall, 2 * (wall + h)


def _honeycomb_column(r, pitch: float, k: int) -> float:
    """Span station of a spanwise wall's start on node column k (columns take turns)."""
    h, wall, _ = _honeycomb_frame(r, pitch)
    return r.origin_z + (wall + h) * (k % 2)


def honeycomb_walls(r, pitch: float, lo: float, hi: float, za: float, zb: float) -> list:
    """Every wall of a honeycomb with node columns `pitch` apart that reaches into lo..hi, za..zb, as
    [x0, z0, x1, z1]. On column k (x = offset + k * pitch) spanwise walls run from
    _honeycomb_column() every period; the end of each joins the nearest wall end on both neighbouring
    columns, h further along the span, so the walls meet three at a corner."""
    h, wall, period = _honeycomb_frame(r, pitch)
    k0, k1 = int(math.floor((lo - r.offset) / pitch)) - 1, int(math.ceil((hi - r.offset) / pitch)) + 1
    m0 = int(math.floor((za - r.origin_z) / period)) - 2
    m1 = int(math.ceil((zb - r.origin_z) / period)) + 2
    walls = []
    for k in range(k0, k1 + 1):
        x, xn = r.offset + k * pitch, r.offset + (k + 1) * pitch
        for m in range(m0, m1 + 1):
            z = _honeycomb_column(r, pitch, k) + m * period
            walls += [[x, z, x, z + wall], [x, z + wall, xn, z + wall + h], [xn, z - h, x, z]]
    return walls


def pillar_bands(wing: Wing, za: float, zb: float) -> list:
    """Chordwise bands where the ribs run full depth (the guide's "pillars")."""
    x0, x1 = _extent(wing, za, zb)
    out = []
    for a, b in wing.spec.ribs.pillar_bands:
        if b is None:
            out += _te_band(wing, a, za, zb)
            continue
        a, b = max(a, x0 - 10), min(x1 + 10, b)
        if b > a:
            out.append(Box((b - a, BIG * 2, (zb - za) + 2), placement((a + b) / 2, 0, (za + zb) / 2), f"band {a:.0f}-{b:.0f}"))
    return out


def _te_band(wing: Wing, a: float, za: float, zb: float) -> list:
    """A band from `a` to the trailing edge, as deep all along the span as at the root: its front edge runs
    parallel to the TE, through every planform kink (a box turned to the TE per straight stretch, cut to
    that stretch)."""
    def te(z):
        return wing.outline(z).bounds[2]
    depth = te(0.0) - a
    if depth <= 0:
        return []
    zs = [za, *sorted(k for k in wing.kinks() if za < k < zb), zb]
    out = []
    for i, (s0, s1) in enumerate(zip(zs, zs[1:])):
        t0, t1 = te(s0), te(s1)
        turn = math.atan2(t1 - t0, s1 - s0)
        width = depth + 10  # on 10 mm past the TE
        length = math.hypot(t1 - t0, s1 - s0) + 2 * width * abs(math.tan(turn)) + 4
        xc, zc = (t0 + t1) / 2 - depth + width / 2, (s0 + s1) / 2
        turned = Box((width * math.cos(turn), BIG * 2, length), placement(xc, 0, zc, math.degrees(turn)), "TE band")
        lo, hi = s0 - (1 if i == 0 else 0), s1 + (1 if s1 == zb else 0)  # on 1 mm past the zone like the others
        stretch = Box((BIG * 2, BIG * 2, hi - lo), placement(xc, 0, (lo + hi) / 2), "TE band stretch")
        out.append(Intersection([turned, stretch], f"band {a:.0f}-TE"))
    return out


def rib_slabs(wing: Wing, za: float, zb: float) -> object:
    """Every rib of the zone as one cutter, before rib height and the camber split are applied."""
    clipped = [_clip(slabs, lo, hi, za, zb, name) for slabs, lo, hi, name in rib_groups(wing, za, zb) if slabs]
    return clipped[0] if len(clipped) == 1 else Union(clipped, "ribs")


def full_depth_zones(wing: Wing, za: float, zb: float) -> list:
    return pillar_nodes(wing, za, zb) + pillar_bands(wing, za, zb)


def _clip(slabs: list, x_lo: float, x_hi: float, za: float, zb: float, name: str):
    half = Box((x_hi - x_lo, BIG * 2, (zb - za) + 2), placement((x_lo + x_hi) / 2, 0, (za + zb) / 2), name + " clip")
    return Intersection([Union(slabs, name), half], name)


def pillar_nodes(wing: Wing, za: float, zb: float) -> list:
    """Full depth in discs: for a grid, pillar_node_radius around every node on the pillar_lines; for
    freehand ribs, the pillar_discs."""
    r = wing.spec.ribs
    if r.pattern in ("freehand", "imported"):
        discs = r.pillar_discs if r.pattern == "freehand" else place(r)[1]
        return [Cylinder((x, -BIG, z), (x, BIG, z), rad, f"disc {x:.0f} {z:.0f}")
                for x, z, rad in discs if za - rad <= z <= zb + rad]
    if r.pattern == "honeycomb":
        return _honeycomb_nodes(wing, za, zb)
    slope = math.tan(math.radians(r.angle))
    nodes = []
    for line in r.pillar_lines:
        d = line - r.offset
        pitches = [r.front_pitch, r.rear_pitch] if d == 0 else [r.rear_pitch if d > 0 else r.front_pitch]
        zs = set()
        for p in pitches:
            spacing = 2 * p / slope
            base = d / slope
            m0 = math.floor((za - r.origin_z - base) / spacing) - 1
            m1 = math.ceil((zb - r.origin_z - base) / spacing) + 1
            zs.update(round(r.origin_z + base + m * spacing, 6) for m in range(m0, m1 + 1))
        for z in sorted(zs):
            if za - r.pillar_node_radius <= z <= zb + r.pillar_node_radius:
                nodes.append(Cylinder((line, -BIG, z), (line, BIG, z), r.pillar_node_radius, f"node {line} {z:.0f}"))
    return nodes


def _honeycomb_nodes(wing: Wing, za: float, zb: float) -> list:
    """A honeycomb's full-depth discs: around every cell corner on the node column nearest each pillar line
    (on both sides' columns where the two pitches meet)."""
    r = wing.spec.ribs
    rad = r.pillar_node_radius
    nodes = []
    for line in r.pillar_lines:
        d = line - r.offset
        pitches = [r.front_pitch, r.rear_pitch] if abs(d) < 1e-9 else [r.rear_pitch if d > 0 else r.front_pitch]
        seen = set()
        for p in pitches:
            _, wall, period = _honeycomb_frame(r, p)
            k = round(d / p)
            x = r.offset + k * p
            start = _honeycomb_column(r, p, k)
            m0, m1 = int(math.floor((za - rad - start) / period)), int(math.ceil((zb + rad - start) / period))
            for m in range(m0 - 1, m1 + 1):
                for z in (start + m * period, start + m * period + wall):
                    key = (round(x, 6), round(z, 6))
                    if za - rad <= z <= zb + rad and key not in seen:
                        seen.add(key)
                        nodes.append(Cylinder((x, -BIG, z), (x, BIG, z), rad, f"node {x:g} {z:.0f}"))
    return nodes


def piece_recipe(wing: Wing, p: PieceLayout, smooth: bool = False) -> Piece:
    spec = wing.spec
    res = spec.resolution
    spacing = res.step_station_spacing if smooth else res.station_spacing
    thin = spec.thin
    adj = spec.pieces.adjoining_length

    # ---- body: outer loft, plus the 1 mm shrunk plug at the base end (guide 1.2) -------------
    z_main = p.z0 + adj if p.plug else p.z0
    main = Loft([(z, wing.outline(z)) for z in _stations(z_main, p.z1, spacing, wing.kinks())], smooth, "outer")
    parts = [main]
    if p.plug:
        plug_z = _stations(p.z0, z_main + 0.2, spacing, wing.kinks())
        parts.append(Loft([(z, wing.outline(z).buffer(-spec.pieces.sleeve_offset, join_style=2)) for z in plug_z],
                          smooth, "plug"))
        parts.append(_te_fin(wing, p.z0, z_main))
    body = Union(parts, "body") if len(parts) > 1 else main

    cutters = notch_cutters(wing, p, spacing) + servo_cutters(wing, p)
    for za, zb in _zones(wing, p):
        zm = (za + zb) / 2
        holes = wing.holes(zm, p.index)
        notched = wing.notched(zm)
        servo = wing.has_servo(zm)
        zs = _stations(za, zb, spacing, [*wing.kinks(), z_main])  # a station where the plug ends
        # the split follows each hole centre station by station (dihedral moves the holes along the span)
        moved = [[Hole(h.name, tuple(wing.hole_center(h.name, z)), h.diameter) for h in holes]
                 + ([_cove(wing, z)] if notched else []) for z in zs]
        columns = []
        if servo:
            moved = [servo_split(wing, zm, m)[0] for m in moved]
            columns = [Box((hi - lo, BIG * 2, (zb - za) + 2), placement((lo + hi) / 2, 0, zm), "servo column")
                       for lo, hi in servo_split(wing, zm, holes)[1]]
        sides = [wing.sides(z, m) for z, m in zip(zs, moved)]
        shrink = spec.pieces.sleeve_offset
        poke = _plug_loft(zs, z_main, lambda z, d: wing.outline(z, notched).buffer(thin.poke - d, join_style=2),
                          shrink, "outer + poke")
        inner = _plug_loft(zs, z_main, lambda z, d: _shrunk(wing.inset(z, notched), d), shrink, "inset by rib height")
        up = Loft([(z, s[0]) for z, s in zip(zs, sides)], False, "upper side", points=SIDE_POINTS, corners=True)
        lo = Loft([(z, s[1]) for z, s in zip(zs, sides)], False, "lower side", points=SIDE_POINTS, corners=True)

        lat = rib_slabs(wing, za, zb)

        rings, hole_cuts = [], []
        for h in holes:
            c0, c1 = wing.hole_center(h.name, za - 1), wing.hole_center(h.name, zb + 1)
            rings.append(Cylinder((*c0, za - 1), (*c1, zb + 1), h.diameter / 2 + thin.spar_clearance, h.name + " clearance"))
            hole = Cylinder((*wing.hole_center(h.name, za), za), (*wing.hole_center(h.name, zb), zb), h.diameter / 2, h.name)
            if not np.allclose(c0, c1):
                # a tilted cylinder's end caps are tilted too: cut a longer one level with the zone ends
                hole = Intersection([Cylinder((*c0, za - 1), (*c1, zb + 1), h.diameter / 2, h.name),
                                     Box((BIG * 2, BIG * 2, zb - za), placement(0, 0, (za + zb) / 2))], h.name)
            hole_cuts.append(hole)
            # thin cut from the hole centre straight up through the upper skin (guide 1.4)
            slit = [(z, _slit_rect(wing.hole_center(h.name, z), thin.slit)) for z in zs]
            hole_cuts.append(Loft(slit, False, h.name + " slit"))
        if servo:
            keep = wing.servo_at(zm).servo_keepout(zm)
            rings.append(Loft([(za - 1, keep), (zb + 1, keep)], False, "servo clearance", points=SIDE_POINTS, corners=True))
        if notched:
            # no ribs around the cove: a rib there would join the skin to the cove and cut off the edge
            rings.append(Loft([(z, wing.notch(z, (shrink if p.plug and z <= z_main else 0.0) + spec.rib_height(z) + COVE_CLEAR))
                               for z in zs], False, "cove",
                              points=SIDE_POINTS))
        cutters.append(RibBody(lat, poke, up, lo, inner, full_depth_zones(wing, za, zb), columns, rings,
                               f"ribs {za:.0f}-{zb:.0f}"))
        cutters += hole_cuts

    name = f"{spec.name}_{wing.part}{p.index + 1}"
    tilt = spec.root_dihedral / 2 if p.index == 0 and wing.part == "piece" else 0.0
    return Piece(p.index, name, p.z0, p.z1, body, cutters, root_tilt=tilt)


def _te_fin(wing: Wing, z0: float, z1: float) -> Loft:
    """A thin fin under the full section's trailing edge, which overhangs the plug's by about 10 mm (the
    shrink pulls a sharp TE well forward): a triangle from the plug's TE at its base up to the plug's TE at
    its top and 1 mm short of the full section's TE there, so the step prints without support."""
    shrink = wing.spec.pieces.sleeve_offset

    def te(poly):
        pts = np.asarray(poly.exterior.coords)
        return pts[np.argmax(pts[:, 0])]

    base = te(wing.outline(z0).buffer(-shrink, join_style=2))
    top, full = te(wing.outline(z1).buffer(-shrink, join_style=2)), te(wing.outline(z1))
    d = (full - top) / np.linalg.norm(full - top)  # along the TE bisector
    n = np.array([-d[1], d[0]]) * TE_FIN / 2

    def strip(a, b):  # from a to b, TE_FIN wide
        return Polygon([a - n, b - n, b + n, a + n])
    # 1 mm into the plug at both ends, so the fin is one with it; on 0.2 mm into the full section like the plug
    return Loft([(z0, strip(base - d, base)), (z1 + 0.2, strip(top - d, full - d))], False, "plug TE fin")


def _plug_loft(zs, z_main: float, section, shrink: float, name: str):
    """A loft through the zone's stations of section(z, shrink): in the plug (below z_main) the section is
    shrunk, so there it is a loft of its own, on 0.2 mm into the rest like the body's plug."""
    plug, rest = [z for z in zs if z < z_main - 1e-6], [z for z in zs if z > z_main - 1e-6]
    if not plug:
        return Loft([(z, section(z, 0.0)) for z in zs], False, name)
    if len(rest) < 2:  # the zone ends where the plug does
        return Loft([(z, section(z, shrink)) for z in plug + rest], False, name)
    plug_loft = Loft([(z, section(z, shrink)) for z in [*plug, z_main, z_main + 0.2]], False, name + " (plug)")
    return Union([plug_loft, Loft([(z, section(z, 0.0)) for z in rest], False, name)], name)


def _shrunk(poly, d: float):
    return _largest(poly.buffer(-d, join_style=2)) if d else poly


def _cove(wing: Wing, z: float) -> Hole:
    """The rib-free zone around the cove, as a hole for the camber split to run level through: every
    rib crossing the zone then has the split inside the zone, and both its ends stay on the skin."""
    s = wing.surface_at(z)
    x, y, r = s.nose(z)
    return Hole("cove", (x, y), 2 * (r + s.aileron.gap + wing.spec.rib_height(z) + COVE_CLEAR))


def _slit_rect(center, width):
    from shapely.geometry import box
    cx, cy = center
    return box(cx - width / 2, cy, cx + width / 2, cy + BIG / 2)


def wing_recipe(wing: Wing, smooth: bool = False) -> list[Piece]:
    return [piece_recipe(wing, p, smooth) for p in layout(wing.spec)]


def aileron_recipe(wing: Wing) -> list[Piece]:
    """The aileron's parts."""
    return [piece_recipe(Aileron(wing), p) for p in aileron_layout(wing.spec)]
