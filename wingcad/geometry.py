"""Planform and section geometry: where the skin, spars and camber split are at every span station.

All 2D work happens here with shapely, in the section plane (X chordwise, Y up) at a span station Z.
"""
from __future__ import annotations

import bisect
import copy
import math
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .airfoil import Airfoil, load_airfoil
from .spec import WingSpec


@dataclass
class Hole:
    name: str
    center: tuple          # (x, y) in the section plane at this station
    diameter: float


def _rot(pts: np.ndarray, deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return pts @ np.array([[c, -s], [s, c]])  # clockwise by deg: positive incidence lifts the LE


MIN_SERVO_WALL = 0.5  # mm of wing between the servo pocket and the skin
MIN_CORE = 0.2  # mm: what is left of a section shrunk by more than its half thickness (see Wing._inset)
NOSE_RAMP = 0.1  # chord fraction over which the camber split eases from a straight nose into the camber line


def _largest(geom) -> Polygon:
    return max(getattr(geom, "geoms", [geom]), key=lambda g: g.area)


class Wing:
    """Evaluates the spec at any span station."""

    part = "piece"  # output names: <name>_piece1, ...

    def __init__(self, spec: WingSpec):
        self.spec = spec
        loaded = {}  # one Airfoil per name: the sections between two stations with the same airfoil don't blend

        def load(ref):
            if ref not in loaded:
                loaded[ref] = load_airfoil(ref, spec.base_dir)
            return loaded[ref]

        self.root_foil = load(spec.airfoil)
        self.tip_foil = load(spec.tip_airfoil) if spec.tip_airfoil else None
        self.section_foils = {s.z: load(s.airfoil) for s in spec.sections if s.airfoil}
        self._cache = {}  # (what, z) -> geometry: the same stations are asked for over and over
        self.aileron = spec.aileron if spec.aileron.enabled else None
        self.surfaces = [Surface(self, spec.aileron)] if spec.aileron.enabled else []
        self.ail = self.surfaces[0] if self.surfaces else None
        for s in self.servos():
            s.check_servo()

    # ---- airfoil and placement -------------------------------------------------------------
    def foil(self, z: float) -> Airfoil:
        """The section blends linearly between the stations that set an airfoil. A blank tip airfoil keeps
        the last one set."""
        knots = [(0.0, self.root_foil)] + [(s.z, self.section_foils[s.z]) for s in self.spec.sections
                                           if s.z in self.section_foils]
        knots.append((self.spec.span, self.tip_foil or knots[-1][1]))
        i = min(max(bisect.bisect_right([k[0] for k in knots], z) - 1, 0), len(knots) - 2)
        (z0, a), (z1, b) = knots[i], knots[i + 1]
        return a if a is b else a.blend(b, (z - z0) / (z1 - z0))

    def spar_point(self, foil: Airfoil) -> np.ndarray:
        """Front spar centre in unit-chord airfoil coordinates."""
        sp = self.spec.spar
        h = foil.camber_at(sp.chord_fraction) if sp.height_fraction is None else sp.height_fraction
        return np.array([sp.chord_fraction, h])

    def _place(self, pts: np.ndarray, z: float, foil: Airfoil) -> np.ndarray:
        """Unit-chord airfoil points -> section plane at station z (spar centre at the origin at the root)."""
        spec = self.spec
        root = _rot((pts - self.spar_point(foil)) * spec.root_chord, spec.incidence(z))
        return self.offset(z) + spec.chord(z) / spec.root_chord * root

    def offset(self, z: float) -> np.ndarray:
        """Where the root section, scaled to the chord at z, is moved to. Each station either sits on the
        taper towards scale_center (k * root + (1 - k) * c) or has its leading edge set `le` mm behind the
        root's; in between the offset is linear, so every panel is a straight taper of its own."""
        spec = self.spec
        c = np.asarray(spec.scale_center, float)
        sx = spec.spar.chord_fraction * spec.root_chord  # LE to spar, unrotated, at the root chord

        def knot(zz, le):
            k = spec.chord(zz) / spec.root_chord
            off = (1 - k) * c
            if le is not None:  # LE (unrotated) at -k * sx + off_x
                off[0] = le - (1 - k) * sx
            return zz, off

        knots = [(0.0, np.zeros(2))] + [knot(s.z, s.le) for s in spec.sections] + [knot(spec.span, spec.tip_le)]
        i = min(max(bisect.bisect_right([k[0] for k in knots], z) - 1, 0), len(knots) - 2)
        (z0, a), (z1, b) = knots[i], knots[i + 1]
        return a + (b - a) * (z - z0) / (z1 - z0)

    def kinks(self) -> list[float]:
        """Span stations where the planform bends: lofts need a station on each."""
        return [s.z for s in self.spec.sections]

    def _cached(self, what: str, z: float, make):
        """The window's preview thread and its own thread can share one cache (planform.keep_sections): the
        value is kept in hand, so the other clearing the cache meanwhile can't lose it."""
        key = (what, float(z))
        value = self._cache.get(key)
        if value is None:
            if len(self._cache) > 20000:  # a long build asks for many stations once each
                self._cache.clear()
            value = self._cache[key] = make(z)
        return value

    def airfoil_outline(self, z: float) -> Polygon:
        return self._cached("airfoil", z, self._airfoil_outline)

    def _airfoil_outline(self, z: float) -> Polygon:
        foil = self.foil(z)
        return Polygon(self._place(foil.outline(), z, foil))

    def outline(self, z: float, notched: bool = False) -> Polygon:
        """The section at z; `notched` takes out the aileron and the cove around its nose."""
        full = self.airfoil_outline(z)
        if not notched:
            return full
        return self._cached("notched", z, lambda z: _largest(full.difference(self.notch(z))))

    def camber_line(self, z: float, extend: float = 100.0) -> np.ndarray:
        """Camber line at station z, extended straight past the LE and TE so it always crosses the skin.

        Right at the LE the mean of the two surfaces can hook sharply up or down (where the nose is
        asymmetric, as on many Selig sections), and the camber split would kink there. The whole nose is
        full depth, so a rib crossing that kink cut the nose off as an island. Over the first NOSE_RAMP of
        the chord the line eases from the straight line LE -> NOSE_RAMP into the camber line instead."""
        foil = self.foil(z)
        cam, end = foil.camber, foil.camber_at(NOSE_RAMP)
        w = np.where(foil.x >= NOSE_RAMP, 0.0, 0.5 + 0.5 * np.cos(np.pi * np.clip(foil.x / NOSE_RAMP, 0, 1)))
        cam = w * (cam[0] + (end - cam[0]) * foil.x / NOSE_RAMP) + (1 - w) * cam
        pts = self._place(np.c_[foil.x, cam], z, foil)
        near = self._place(np.array([[NOSE_RAMP, end], [0.97, foil.camber_at(0.97)]]), z, foil)
        t0 = (pts[0] - near[0]) / np.linalg.norm(pts[0] - near[0])
        t1 = (pts[-1] - near[1]) / np.linalg.norm(pts[-1] - near[1])
        return np.r_[[pts[0] + extend * t0], pts, [pts[-1] + extend * t1]]

    # ---- spars -----------------------------------------------------------------------------
    def spar_axis(self, z: float) -> np.ndarray:
        """Front spar centre at station z. Dihedral tilts the hole; the spar line itself is straight."""
        return np.array([0.0, -z * math.tan(math.radians(self.spec.dihedral))])

    def spar_moved(self, z: float, shift) -> tuple[float, float]:
        """The front spar's (chord_fraction, height_fraction) that move its hole by `shift` (mm, section plane)
        relative to the airfoil at station z. The spar is straight, so its place in each section depends on the
        taper; a station with its leading edge set (`le`, tip_le) also moves with chord_fraction: both are
        allowed for, so the hole lands on `shift` exactly."""
        spec = self.spec
        k, c_r, inc = spec.chord(z) / spec.root_chord, spec.root_chord, spec.incidence(z)
        du = _rot(np.asarray(shift, float)[None], -inc)[0] / (k * c_r)  # wanted move, unit chord of this section
        moved = copy.deepcopy(spec)
        moved.spar.chord_fraction += 1e-3
        doff = (Wing.offset(SimpleNamespace(spec=moved), z) - self.offset(z)) / 1e-3
        v = _rot(doff[None], -inc)[0] / (k * c_r)  # the section moving under the hole per unit of chord_fraction
        dx = du[0] / (1 - v[0])
        s = self.spar_point(self.foil(z))
        return spec.spar.chord_fraction + dx, s[1] + du[1] + dx * v[1]

    def root_wedge(self) -> float:
        """How far from the root a root face cut for root_dihedral reaches (its slant across the root section's
        depth), plus 1 mm. The base piece has no ribs there: in those last layers (it prints tip end down) the
        cut removes one skin, and ribs running up to it would split a layer into several outlines."""
        a = self.spec.root_dihedral
        if not a or self.part != "piece":
            return 0.0
        _, y0, _, y1 = self.airfoil_outline(0.0).bounds
        return (y1 - y0) * math.tan(math.radians(abs(a) / 2)) + 1.0

    def hole_center(self, name: str, z: float) -> np.ndarray:
        if name == "rear_spar":
            return self.spar_axis(z) + self.rear_spar_center()
        for s in self.surfaces:
            if name == s.axle_name:
                return s.axle_center(z)
        return self.spar_axis(z)

    def holes(self, z: float, piece_index: int) -> list[Hole]:
        """Holes present at station z. The rear spar only enters the base piece, `depth` mm deep.
        Past each end of the aileron cut-out its axle runs `socket` mm into the wing."""
        sp = self.spec.spar
        out = [Hole("front_spar", tuple(self.hole_center("front_spar", z)), self.spec.spar_hole)]
        rear = sp.rear
        if rear is not None and piece_index == 0 and z <= rear.depth + 1e-9:
            out.append(Hole("rear_spar", tuple(self.hole_center("rear_spar", z)), self.spec.rear_hole))
        for s in self.surfaces:
            if any(a <= z <= b for a, b in s.sockets()):
                out.append(Hole(s.axle_name, tuple(s.axle_center(z)), s.axle_hole))
        return out

    def breaks(self) -> list[float]:
        """Span stations where the holes or the section shape change: rib zones are split here."""
        out = []
        rear = self.spec.spar.rear
        if rear is not None:
            out.append(rear.depth)
        for s in self.surfaces:
            out += list(s.notch_span()) + [z for x in s.sockets() for z in x]
            if s.servo:
                out += list(s.servo_span())
        return out

    # ---- control surfaces (guide 1.6); the aileron's helpers are kept for callers that know only it ----
    def notch_span(self) -> tuple[float, float]:
        return self.ail.notch_span()

    def nose(self, z: float) -> tuple[float, float, float]:
        return self.ail.nose(z)

    def aileron_chords(self) -> tuple[float, float]:
        return self.ail.chords()

    def pocket(self) -> Polygon:
        return self.ail.pocket()

    def has_notch(self) -> bool:
        return bool(self.surfaces)

    def notched(self, z: float) -> bool:
        return any(s.notched(z) for s in self.surfaces)

    def notch(self, z: float, grow: float = 0.0) -> Polygon:
        """What the wing loses at z: the cut-out of every surface there."""
        cut = [s.notch(z, grow) for s in self.surfaces if s.notch_span()[0] <= z <= s.notch_span()[1]]
        return unary_union(cut) if cut else Polygon()

    def sockets(self) -> list[tuple[float, float]]:
        return [x for s in self.surfaces for x in s.sockets()]

    def surface_at(self, z: float):
        """The surface whose cut-out is at z (ends included), if any."""
        return next((s for s in self.surfaces if s.notch_span()[0] - 1e-6 <= z <= s.notch_span()[1] + 1e-6), None)

    def has_servo(self, z: float) -> bool:
        return self.servo_at(z) is not None

    def servo_at(self, z: float):
        """The surface whose servo pocket is at z, if any."""
        return next((s for s in self.surfaces if s.has_servo(z)), None)

    def servos(self) -> list:
        return [s for s in self.surfaces if s.servo]

    def _thickness_at(self, z: float, pocket: Polygon) -> float:
        """Thinnest the wing gets across the pocket's chord range at z."""
        full = self.airfoil_outline(z)
        x0, _, x1, _ = pocket.bounds
        y0, y1 = full.bounds[1] - 1, full.bounds[3] + 1
        return min(full.intersection(LineString([(x, y0), (x, y1)])).length for x in np.linspace(x0, x1, 9))

    def rear_spar_center(self) -> np.ndarray:
        """Rear spar centre relative to the front spar, `offset` mm aft along the root chord line."""
        rear = self.spec.spar.rear
        return _rot(np.array([[rear.offset, 0.0]]), self.spec.incidence(0.0))[0]

    # ---- the camber split (guide 1.5) --------------------------------------------------------
    def split_line(self, z: float, holes: list[Hole]) -> LineString:
        """Camber line bent to pass through the centre of every hole, so a full-depth slit above a hole
        stays connected to the upper skin and one below it to the lower skin.

        Around each hole the line runs level until just past the clearance ring, so a full-depth rib
        passing close to the hole never leaves a sliver that reaches neither skin, then eases back to
        the camber line along a cosine ramp. The ramp has no kinks: the side lofts resample the split
        evenly, and at a kink the two resampled sides could close the 0.05 mm gap between them."""
        cam = self.camber_line(z)
        inner = (cam[1:-1, 0].min(), cam[1:-1, 0].max())
        x = np.r_[cam[0, 0], np.arange(inner[0], inner[1], 0.5), inner[1], cam[-1, 0]]
        y = np.interp(x, cam[:, 0], cam[:, 1])
        flats = sorted((h.center[0], h.center[1], h.diameter / 2 + self.spec.thin.spar_clearance + 0.5)
                       for h in holes)
        for i, (cx, cy, half) in enumerate(flats):
            # ramp up to 25 mm long, but never into the next hole's level stretch
            room = [cx - half - (flats[i - 1][0] + flats[i - 1][2]) if i else np.inf,
                    flats[i + 1][0] - flats[i + 1][2] - (cx + half) if i + 1 < len(flats) else np.inf]
            ramp = max(1.0, min(25.0, *(r / 2 for r in room)))
            d = np.abs(x - cx) - half
            w = np.where(d <= 0, 1.0, np.where(d >= ramp, 0.0, 0.5 + 0.5 * np.cos(np.pi * np.clip(d, 0, ramp) / ramp)))
            y = y + w * (cy - y)
        return LineString(np.c_[x, y])

    def sides(self, z: float, holes: list[Hole], margin: float = 30.0) -> tuple[Polygon, Polygon]:
        """Everything above / below the camber split, as two polygons separated by the 0.05 mm gap.
        Intersecting a cutter with one side keeps it from ever reaching the other skin."""
        from shapely.geometry import box
        gap = self.split_line(z, holes).buffer(self.spec.thin.camber_split / 2, cap_style=2, join_style=2)
        x0, y0, x1, y1 = self.outline(z).bounds
        frame = box(x0 - margin / 2, y0 - margin, x1 + margin / 2, y1 + margin)
        parts = frame.difference(gap)
        parts = sorted(getattr(parts, "geoms", [parts]), key=lambda g: -g.area)[:2]
        if len(parts) != 2:
            raise RuntimeError(f"camber split did not divide the section at z={z:.1f}")
        upper, lower = sorted(parts, key=lambda g: -g.centroid.y)
        return upper, lower

    def inset(self, z: float, notched: bool = False) -> Polygon:
        """The section shrunk by the rib height: the inner end of every normal rib (guide 1.4)."""
        return self._cached(f"inset {notched}", z, lambda z: self._inset(self.outline(z, notched), z))

    def _inset(self, section: Polygon, z: float) -> Polygon:
        inner = section.buffer(-self.spec.rib_height(z), join_style=2)
        if inner.is_empty:
            # thinner than two rib heights all over (a thin aileron or elevator): the ribs reach in to a sliver
            # at the thickest point, nearly full depth
            from shapely.ops import polylabel
            deep = polylabel(section, 0.05).distance(section.exterior)
            inner = section.buffer(-max(deep - MIN_CORE, deep / 2), join_style=2)
        return _largest(inner)


class Surface:
    """The control surface (guide 1.6), the aileron: where the wing is cut back for it, its hinge line, round
    nose and axle, and its servo pocket (guide 1.7), if it has one."""

    kind = "aileron"        # output names (<name>_aileron1...), piece ids (A1...) and messages
    axle_name = "axle"
    servo_name = "servo"

    def __init__(self, wing: Wing, a):
        self.wing, self.aileron = wing, a
        spec = wing.spec
        self.axle_hole = a.axle + spec.print_thickness
        self.servo = spec.servo if spec.servo.enabled else None
        self._hinge = self._hinge_ends()

    @property
    def spec(self):
        return self.wing.spec

    def notch_span(self) -> tuple[float, float]:
        """Where the wing is cut back to the cove: the aileron plus end_gap at each end."""
        a = self.aileron
        return max(0.0, a.start - a.end_gap), min(self.spec.span, a.end + a.end_gap)

    def notched(self, z: float) -> bool:
        n0, n1 = self.notch_span()
        return n0 < z < n1

    def sockets(self) -> list[tuple[float, float]]:
        """Stretches of wing past each end of the cut-out that carry the axle."""
        if not self.aileron.socket:
            return []
        n0, n1 = self.notch_span()
        out = [(max(0.0, n0 - self.aileron.socket), n0), (n1, min(self.spec.span, n1 + self.aileron.socket))]
        return [(a, b) for a, b in out if b - a > 1e-6]

    def _hinge_ends(self) -> tuple[float, float]:
        """Hinge line X at the inboard and outboard ends. `hinge_line` picks how the outboard end is set:
        chords: chord_end ahead of the TE; te: chord_start ahead of it (parallel to the TE); square: level
        with the inboard end (straight along the span)."""
        a = self.aileron
        x0 = self.wing.airfoil_outline(a.start).bounds[2] - a.chord_start
        te = self.wing.airfoil_outline(a.end).bounds[2]
        x1 = {"chords": te - a.chord_end, "te": te - a.chord_start, "square": x0}[a.hinge_line]
        if not 0 < te - x1 < 0.8 * self.spec.chord(a.end):
            raise ValueError(f"{self.kind}: with this hinge line the {self.kind} chord at the outboard end would be "
                             f"{te - x1:.0f} mm, outside 0 to 80% of the wing chord there")
        return x0, x1

    def chords(self) -> tuple[float, float]:
        """Its chord (hinge line to TE) at the inboard and outboard ends, as built."""
        a = self.aileron
        return tuple(self.wing.airfoil_outline(z).bounds[2] - x for z, x in zip((a.start, a.end), self._hinge))

    def _hinge_x(self, z: float) -> float:
        """Hinge line X: straight between the inboard and outboard ends."""
        x0, x1 = self._hinge
        a = self.aileron
        return x0 + (z - a.start) / a.span * (x1 - x0)

    def nose(self, z: float) -> tuple[float, float, float]:
        """(x, y, r): the aileron's nose circle at z, centred mid-thickness on the hinge line and touching
        both skins there (MK3)."""
        return self.wing._cached(f"{self.kind} nose", z, self._nose)

    def _nose(self, z: float) -> tuple[float, float, float]:
        x = self._hinge_x(z)
        full = self.wing.airfoil_outline(z)
        y0, y1 = full.bounds[1] - 1, full.bounds[3] + 1
        cut = full.intersection(LineString([(x, y0), (x, y1)]))
        lo, hi = cut.bounds[1], cut.bounds[3]
        return x, (lo + hi) / 2, (hi - lo) / 2

    def notch(self, z: float, grow: float = 0.0) -> Polygon:
        """What the wing loses at z: everything behind the hinge line plus the cove, `gap` (+ grow) mm
        clear of the aileron's nose."""
        x, y, r = self.nose(z)
        b = self.wing.airfoil_outline(z).bounds
        rest = box(x, b[1] - 5, b[2] + 5, b[3] + 5)
        return rest.union(Point(x, y).buffer(r + self.aileron.gap + grow, 64))

    def axle_center(self, z: float) -> np.ndarray:
        """Straight, through the nose centres at its two ends."""
        a = self.aileron
        p0, p1 = (np.array(self.nose(zz)[:2]) for zz in (a.start, a.end))
        return p0 + (z - a.start) / a.span * (p1 - p0)

    # ---- servo pocket (guide 1.7) ---------------------------------------------------------------
    def servo_span(self) -> tuple[float, float]:
        """Span stations of the pocket: `depth` mm into the full-chord wing from the cut-out face."""
        n0, n1 = self.notch_span()
        d = self.servo.depth
        return (n1, n1 + d) if self.servo.end == "outboard" else (n0 - d, n0)

    def servo_face(self) -> float:
        """The cut-out face the pocket opens at."""
        n0, n1 = self.notch_span()
        return n1 if self.servo.end == "outboard" else n0

    def has_servo(self, z: float) -> bool:
        if not self.servo:
            return False
        s0, s1 = self.servo_span()
        return s0 < z < s1

    def _servo_frame(self):
        """(axle centre, chord direction, up direction) at the cut-out face: the pocket is square to the
        chord line and placed from the axle, the same all along its depth."""
        face = self.servo_face()
        a = math.radians(self.spec.incidence(face))
        u = np.array([math.cos(a), -math.sin(a)])
        return self.axle_center(face), u, np.array([-u[1], u[0]])

    def _servo_local(self, pts) -> np.ndarray:
        c, u, v = self._servo_frame()
        pts = np.atleast_2d(np.asarray(pts, float))
        return c + pts[:, :1] * u + pts[:, 1:] * v

    def pocket(self) -> Polygon:
        """The servo pocket's section: the servo box plus the cable notch on its front (hinge side) edge."""
        s = self.servo
        x0, top = s.axle_gap, -s.axle_drop
        mid = top - s.height / 2
        shape = box(x0, top - s.height, x0 + s.width, top)
        if s.cable_width > 0:
            shape = shape.union(box(x0 - s.cable_width, mid - s.cable_height / 2, x0, mid + s.cable_height / 2))
        return Polygon(self._servo_local(np.array(shape.exterior.coords)))

    def servo_level(self) -> float:
        """Height at which the camber split runs through the pocket: through the middle of its front edge,
        so the split passes through the cable notch as well as the servo box."""
        s = self.servo
        return float(self._servo_local([s.axle_gap, -s.axle_drop - s.height / 2])[0, 1])

    def servo_slit(self) -> tuple:
        """Where the pocket's slit leaves it: the middle of the top edge (MK3), a little inside the pocket."""
        s = self.servo
        return tuple(self._servo_local([s.axle_gap + s.width / 2, -s.axle_drop - min(0.3, s.height / 2)])[0])

    def servo_keepout(self, z: float) -> Polygon:
        """Ribs stay out of this: the pocket and, while the axle is there, everything between the axle hole
        and the pocket (a rib between the two would give the pocket a second way out to the skin)."""
        shape = self.pocket()
        if any(a <= z <= b for a, b in self.sockets()):
            axle = Point(self.axle_center(z)).buffer(self.axle_hole / 2, 64)
            shape = unary_union([shape, unary_union([axle, self._servo_front()]).convex_hull])
        return shape.buffer(self.spec.thin.spar_clearance, join_style=2)

    def _servo_front(self) -> Polygon:
        """The front of the pocket: the cable notch, or the front edge of the box when there is none."""
        s = self.servo
        x0, top = s.axle_gap, -s.axle_drop
        mid = top - s.height / 2
        w, h = (s.cable_width, s.cable_height) if s.cable_width > 0 else (0.0, s.height)
        local = box(x0 - w, mid - h / 2, x0 + 0.5, mid + h / 2)
        return Polygon(self._servo_local(np.array(local.exterior.coords)))

    def check_servo(self):
        """The pocket must sit in one piece's ribbed part, inside the skin and wholly behind the cove."""
        s0, s1 = self.servo_span()
        w, what = self.wing, self.servo_name
        if s0 < 0 or s1 > self.spec.span:
            raise ValueError(f"{what}: the pocket ({s0:.0f}-{s1:.0f} mm) runs past the "
                             f"{'root' if s0 < 0 else 'tip'}: put it at the other end of the {self.kind}")
        if not any(a - 1e-6 <= s0 and s1 <= b + 1e-6
                   for a, b in (ribbed_zone(self.spec, p, w.root_wedge()) for p in layout(self.spec))):
            raise ValueError(f"{what}: the pocket ({s0:.0f}-{s1:.0f} mm) must fit inside one piece, clear of its "
                             f"adjoining sections: move a cut or the {self.kind}, or make it shallower")
        pocket = self.pocket()
        for z in (s0, s1):
            skin = self.wing.airfoil_outline(z).exterior
            if not self.wing.airfoil_outline(z).contains(pocket):
                raise ValueError(f"{what}: the pocket breaks through the skin at {z:.0f} mm (the wing is "
                                 f"{w._thickness_at(z, pocket):.1f} mm thick there): make it smaller or move it")
            wall = skin.distance(pocket)
            if wall < MIN_SERVO_WALL:
                raise ValueError(f"{what}: the pocket comes within {wall:.1f} mm of the skin at {z:.0f} mm: "
                                 "make it smaller or move it")
        face = self.servo_face()
        axle = Point(self.axle_center(face)).buffer(self.axle_hole / 2, 64)
        if pocket.distance(axle) < MIN_SERVO_WALL:
            raise ValueError(f"{what}: the pocket runs into the axle hole: move it further behind or below the axle")
        side = face - 0.5 if self.servo.end == "outboard" else face + 0.5
        if pocket.intersection(w.outline(side, True)).area > 1e-3:
            raise ValueError(f"{what}: the pocket reaches into the wing ahead of the {self.kind} cove: "
                             "move it back (a larger axle gap) or make it smaller")


class Aileron(Wing):
    """The aileron as a part of its own: the wing section behind the hinge line plus
    the round nose, with the axle through it. Ribs, camber split and adjoining sections work as on the wing."""

    def __init__(self, wing: Wing, surface: Surface = None):
        self.__dict__.update(wing.__dict__)
        self.surface = surface or wing.ail
        self.part = self.surface.kind  # output names: <name>_aileron1, ...
        self._cache = {}  # its own: the outline (and so the inset) is the aileron's, not the wing's
        self.surfaces = []  # the cut-out and the servo pocket are in the wing

    def nose(self, z: float) -> tuple[float, float, float]:
        return self.surface.nose(z)

    def hole_center(self, name: str, z: float) -> np.ndarray:
        return self.surface.axle_center(z)

    def outline(self, z: float, notched: bool = False) -> Polygon:
        x, y, r = self.nose(z)
        full = self.airfoil_outline(z)
        b = full.bounds
        aft = full.intersection(box(x, b[1] - 5, b[2] + 5, b[3] + 5))
        front = Point(x, y).buffer(r, 64).intersection(box(x - r - 5, y - r - 5, x, y + r + 5))
        return _largest(unary_union([aft, front]).buffer(0))

    def holes(self, z: float, piece_index: int) -> list[Hole]:
        s = self.surface
        return [Hole(s.axle_name, tuple(s.axle_center(z)), s.axle_hole)]

    def breaks(self) -> list[float]:
        return []


@dataclass
class PieceLayout:
    index: int
    z0: float              # base end (towards the root)
    z1: float              # tip end
    plug: bool             # base-side adjoining section, shrunk by sleeve_offset
    sleeve: bool           # tip-side adjoining section, plain solid

    @property
    def ribbed(self) -> tuple[float, float]:
        return self.z0, self.z1


def layout(spec: WingSpec) -> list[PieceLayout]:
    """Guide 1.1: pieces meet at the cuts, and the 20 mm adjoining section past each cut belongs to both
    neighbours: the base-side piece keeps it as a solid sleeve, the tip-side piece as a shrunk plug."""
    return _split(0.0, spec.span, list(spec.pieces.cuts), spec.pieces.adjoining_length)


def aileron_layout(spec: WingSpec) -> list[PieceLayout]:
    """The aileron's parts: split at the wing's cuts, joined the same way as the wing pieces (MK3)."""
    a = spec.aileron
    if not a.enabled:
        return []
    return _split(a.start, a.end, [c for c in spec.pieces.cuts if a.start < c < a.end], spec.pieces.adjoining_length)


def _split(z0: float, z1: float, cuts: list, adj: float) -> list[PieceLayout]:
    starts = [z0] + cuts
    ends = cuts + [z1]
    out = []
    for i, (a, b) in enumerate(zip(starts, ends)):
        has_sleeve = i < len(cuts)
        out.append(PieceLayout(i, a, b + adj if has_sleeve else b, plug=i > 0, sleeve=has_sleeve))
    return out


def ribbed_zone(spec: WingSpec, p: PieceLayout, wedge: float = 0.0) -> tuple[float, float]:
    """Where a piece has ribs: not in its adjoining sections, nor in the root's slanted end (`wedge`, see
    Wing.root_wedge)."""
    adj = spec.pieces.adjoining_length
    return (p.z0 + adj if p.plug else p.z0 + wedge, p.z1 - adj if p.sleeve else p.z1)
