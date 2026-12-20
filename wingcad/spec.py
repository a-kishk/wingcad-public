"""Wing specification: what a wing is, as data.

Coordinates used everywhere in wingcad (millimetres, degrees):
  Z  along the span, 0 at the root face, increasing towards the tip
  X  along the chord, increasing towards the trailing edge
  Y  thickness direction, up = upper (suction) surface
The front spar centre sits on the Z axis at the root and the spar is straight.

Defaults for cut, slit and thin-feature thicknesses follow the Wing Design Guide
(docs/wing-design-guide.pdf; "guide 1.4" means its section 1.4).
"""
from __future__ import annotations

import bisect
import math
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path
from typing import Optional

import yaml


@dataclass
class RearSpar:
    offset: float = 80.0          # mm behind the front spar, along the root chord line
    depth: float = 75.0           # mm from the root face; guide: 5-10 cm, base piece only
    rod: Optional[float] = None   # the rear spar's own diameter; defaults to the front spar's


@dataclass
class Spar:
    chord_fraction: float = 0.29  # front spar position along the chord (0 = LE, 1 = TE)
    height_fraction: Optional[float] = None  # above the chord line, fraction of chord; None = on the camber line
    rod: float = 16.0             # the spar's own diameter; its hole is this plus print_thickness (guide: a
                                  # 17.0-17.15 mm hole for pre-foamed LW-PLA)
    rear: Optional[RearSpar] = field(default_factory=RearSpar)
    min_wall: float = 2.0         # thinnest skin left between a hole (spars, aileron axle) and the outside: room
                                  # for the hole's wall and the skin as two ~0.9 mm vase lines. MK3's tip has 3 mm


@dataclass
class Pieces:
    cuts: list = field(default_factory=list)  # span stations (mm from root) where the wing is split
    adjoining_length: float = 20.0  # guide 1.1: 20 mm adjoining sections at every cut
    sleeve_offset: float = 1.0      # guide 1.2.2: base-side adjoining section shrunk by 1 mm
    max_print_height: Optional[float] = None  # warn when a piece is taller than this
    bed_x: Optional[float] = None   # the printer's bed, mm: warn when a part's footprint doesn't fit it,
    bed_y: Optional[float] = None   # square or turned (both blank: no check)
    sides: str = "right"            # which wing halves to write: right, left (its mirror image) or both


SIDES = ("right", "left", "both")


def printer_set(pieces: Pieces) -> bool:
    """Any printer detail given (print height or bed)? Off by default: then no fit checks at all."""
    return any((pieces.max_print_height, pieces.bed_x, pieces.bed_y))


RIB_PATTERNS = ("diamond", "truss", "honeycomb", "freehand", "imported")
HINGE_LINES = ("chords", "te", "square")
SERVO_ENDS = ("inboard", "outboard")
MAX_RIB_ANGLE = 80.0  # degrees from the span axis
MIN_RIB_PITCH = 2.0   # mm between node columns

# Starting points for `ribs` (the GUI's "Start from" menu, and the old pattern names below).
RIB_PRESETS = {
    # guide 1.3, figure 9: spanwise lines plus diagonals, lines twice as dense ahead of the spar
    "truss": {"pattern": "truss", "angle": 45.0, "front_pitch": 20.0, "rear_pitch": 40.0, "offset": 0.0,
              "origin_z": 0.0, "pillar_lines": [0.0, 80.0, 200.0], "pillar_node_radius": 10.0, "pillar_bands": []},
    # even 20 mm squares (10 mm between node columns)
    "diamond": {"pattern": "diamond", "angle": 45.0, "front_pitch": 10.0, "rear_pitch": 10.0, "offset": 0.0,
                "origin_z": 0.0, "pillar_lines": [], "pillar_node_radius": 10.0, "pillar_bands": []},
    # measured from the MK3 base part's STL: 50 mm squares, a node column 8.2 mm behind the front spar,
    # full depth around the spar, at 70-82 mm and from 160 mm to the TE
    "wide": {"pattern": "diamond", "angle": 45.0, "front_pitch": 25.0, "rear_pitch": 25.0, "offset": 8.2,
             "origin_z": 0.0, "pillar_lines": [], "pillar_node_radius": 10.0,
             "pillar_bands": [[-12.0, 12.0], [70.0, 82.0], [160.0, None]]},
    # regular hexagons 20 mm across their spanwise walls (11.5 mm walls), full depth at the wall ends on
    # the truss's node lines (3 mm discs cover about half of each column, as the truss's do)
    "honeycomb": {"pattern": "honeycomb", "angle": 60.0, "front_pitch": 10.0, "rear_pitch": 10.0, "offset": 0.0,
                  "origin_z": 0.0, "wall": None, "pillar_lines": [0.0, 80.0, 200.0], "pillar_node_radius": 3.0,
                  "pillar_bands": []},
}


@dataclass
class Ribs:
    """Rib layout in planform (guide 1.3): diagonals at +/- `angle` from the span axis, crossing at nodes
    that sit in columns along the span. `pattern` picks:
      diamond  the diagonals only, a grid of diamonds (squares turned 45 degrees at the default angle)
      truss    the diagonals plus a spanwise rib along every node column
      honeycomb  hexagonal cells: spanwise walls `wall` long on the node columns, taking turns from column
               to column, joined by slanted walls at +/- `angle` (60 gives regular hexagons). A cell is
               2 * pitch wide across its spanwise walls; its corners are the nodes
      freehand your own straight ribs in `lines` and full-depth `pillar_discs`, usually started as a copy of a
               grid (the window's planform editor); the grid fields and pillar_lines are then not used
      imported a rib design drawn elsewhere (a DXF or SVG file, read by rib_import.read_drawing): its lines
               and circles kept in drawing_lines and drawing_discs, scaled by drawing_scale and placed with
               drawing_x and drawing_z. Its circles are full-depth discs; lines that run closer to the chord
               than MAX_RIB_ANGLE are left out
    Vase mode can't print chordwise ribs, so there is no rib across the span, and no freehand line may run
    closer to the chord than MAX_RIB_ANGLE.
    """
    pattern: str = "truss"
    angle: float = 45.0            # diagonals, degrees from the span axis
    front_pitch: float = 20.0      # mm between node columns ahead of `offset` (a diamond is twice this wide)
    rear_pitch: float = 40.0       # mm between node columns behind `offset`; guide: a multiple of front_pitch
    offset: float = 0.0            # a node column sits this far behind the front spar; the pitches change here
    origin_z: float = 0.0          # shifts the pattern along the span
    wall: Optional[float] = None   # honeycomb: length of the spanwise walls; None = as long as the slanted ones
    height_root: float = 5.0       # guide 1.4: rib length from the skin at the root
    height_tip: float = 2.5        # ... tapering to this at the tip
    pillar_lines: list = field(default_factory=lambda: [0.0, 80.0, 200.0])  # full depth at the nodes on these
                                                                            # chord stations (mm behind the spar)
    pillar_node_radius: float = 10.0  # ... in a disc of this radius around each node
    pillar_bands: list = field(default_factory=list)  # [from, to] mm behind the front spar where ribs go full
                                                      # depth; to = null runs to the TE, as deep all
                                                      # along the span as at the root
    pillar_discs: list = field(default_factory=list)  # freehand: full depth in discs [x, z, radius]
    lines: list = field(default_factory=list)         # freehand ribs: [x0, z0, x1, z1], X behind the front
                                                      # spar, Z from the root
    drawing_file: str = ""         # imported: the file the design was read from (a note only)
    drawing_lines: list = field(default_factory=list)  # imported: [x0, y0, x1, y1] mm, x along the span from the
                                                       # drawing's left edge, y down from its top edge
    drawing_discs: list = field(default_factory=list)  # imported: circles [x, y, radius], the same frame
    drawing_scale: float = 1.0     # imported: drawing size multiplier
    drawing_x: float = 0.0         # imported: its top edge sits this far behind the front spar (mm) ...
    drawing_z: float = 0.0         # ... and its left edge this far from the root


MIN_LINE = 1.0  # mm: shortest freehand rib


def honeycomb_wall(ribs: Ribs, pitch: float) -> float:
    """Length of a honeycomb's spanwise walls where the node columns are `pitch` apart."""
    return ribs.wall if ribs.wall is not None else pitch / math.sin(math.radians(ribs.angle))


def line_angle(line) -> float:
    """Degrees between a freehand rib [x0, z0, x1, z1] and the span axis (0 = along the span)."""
    x0, z0, x1, z1 = line
    return math.degrees(math.atan2(abs(x1 - x0), abs(z1 - z0)))


def line_problem(line) -> str:
    """Why a freehand rib can't be printed in vase mode, or "" when it can."""
    if len(line) != 4 or any(v is None for v in line):
        return "must be [x0, z0, x1, z1]"
    if math.hypot(line[2] - line[0], line[3] - line[1]) < MIN_LINE:
        return f"shorter than {MIN_LINE:g} mm"
    if line_angle(line) > MAX_RIB_ANGLE + 0.05:  # coordinates are rounded to 0.01 mm
        return (f"runs {line_angle(line):.0f} degrees from the span, more than {MAX_RIB_ANGLE:g} (vase mode can't print "
                "ribs that run along the chord)")
    return ""


def upgrade_ribs(ribs: dict) -> dict:
    """Ribs data written before the patterns were renamed, as the same layout in today's fields:
    lattice -> truss, squares -> diamond (square_pitch was the diamond's width), mk3 -> the "wide" preset."""
    ribs = dict(ribs)
    pitch, offset = ribs.pop("square_pitch", 20.0), ribs.pop("square_offset", 0.0)
    old = ribs.get("pattern")
    if old == "lattice":
        ribs.update(pattern="truss", pillar_bands=[])  # the lattice had no bands
    elif old == "squares":
        ribs.update(pattern="diamond", angle=45.0, front_pitch=pitch / 2, rear_pitch=pitch / 2, offset=offset,
                    pillar_lines=[])
    elif old == "mk3":
        ribs.update({k: (list(map(list, v)) if k == "pillar_bands" else v) for k, v in RIB_PRESETS["wide"].items()})
    return ribs


@dataclass
class Aileron:
    """An aileron along the trailing edge (guide 1.6), measured on the MK3 aileron and middle part.

    The aileron is the wing section behind a straight hinge line, with a semicircular nose on the hinge line
    (centred mid-thickness, radius half the thickness there). The wing keeps a cove around the nose `gap` mm
    wider, and the cut-out runs `end_gap` mm past each end of the aileron. A straight axle runs through the
    nose and `socket` mm into the wing past each end. The aileron is split at the wing's cuts, with the same
    adjoining sections as the wing."""
    enabled: bool = False
    hinge_line: str = "chords"    # chords: through chord_start and chord_end; te: parallel to the TE (chord_start
                                  # all along); square: straight along the span, square to the chord direction
    start: float = 0.0            # mm from the root: inboard end of the aileron
    span: float = 0.0             # mm, inboard end to outboard end
    chord_start: float = 0.0      # mm from the hinge line to the TE at the inboard end
    chord_end: float = 0.0        # ... and at the outboard end (taper); only used with hinge_line "chords"
    gap: float = 2.0              # MK3: wing cove 2 mm wider than the aileron's nose, all round
    end_gap: float = 5.0          # MK3: 5 mm between each end of the aileron and the wing
    axle: float = 3.0             # the hinge axle's diameter; its hole (MK3: 4 mm) is this plus print_thickness,
                                  # slit to the top skin like a spar hole
    socket: float = 30.0          # axle hole this far into the wing past each end of the cut-out

    @property
    def end(self) -> float:
        return self.start + self.span


@dataclass
class Servo:
    """A servo pocket (guide 1.7), measured on the MK3 middle part: a straight pocket along the span in the
    full-chord stretch past one end of the aileron cut-out, behind the hinge axle and open at the cut-out
    face, so the servo's output shaft points at the aileron. The cross-section is the servo plus a cable
    notch on the hinge side, square to the chord line. Ribs stop short of it and one thin slit joins it to
    the top skin, so every layer stays one outline. Sizes are the CAD sizes of the hole."""
    enabled: bool = False
    end: str = "outboard"         # which end of the aileron cut-out the pocket opens at (MK3: outboard)
    width: float = 24.0           # MK3: along the chord
    height: float = 13.0          # MK3: across the chord
    depth: float = 25.0           # MK3: along the span, from the cut-out face
    cable_width: float = 4.0      # MK3: cable notch on the hinge-side edge, centred on it; 0 = no notch
    cable_height: float = 3.9
    axle_gap: float = 4.0         # MK3: the pocket's front edge is this far behind the axle centre
    axle_drop: float = 0.2        # MK3: ... and its top edge this far below the axle centre


@dataclass
class Caps:
    """End caps, measured on MK3's wing end cap and aileron end cap (parts 07 and 06). Each is an end plate
    the size of the part's end plus `clearance` + `wall` all round, with a rim `depth` mm long that slides
    over the part's end, `clearance` clear of it. The wing cap closes the tip and takes a screw through the
    spar centre into an insert in the spar's end. The aileron cap sits on the aileron's end
    at the servo (inboard without a servo pocket, as on MK3), with the axle through it and a horn under it
    for the push rod. Caps print solid, plate down, not in vase mode (the wing cap on the tip: plain PLA)."""
    enabled: bool = False         # build them with the wing
    clearance: float = 1.0        # MK3: rim 1 mm clear of the part all round
    wall: float = 1.0             # MK3: 1 mm rim wall
    depth: float = 4.0            # MK3: rim 4 mm over the part
    wing_plate: float = 2.0       # MK3: wing cap end plate 2 mm
    screw_hole: float = 4.0       # MK3: 4 mm hole on the spar centre
    aileron_plate: float = 1.0    # MK3: aileron cap end plate 1 mm
    horn_from_te: float = 17.4    # MK3: horn tip 17.4 mm ahead of the aileron's trailing edge
    horn_depth: float = 8.0       # MK3: reaches 8 mm below the cap's lower edge
    horn_width: float = 12.5      # MK3: 12.5 mm along the chord where it meets the cap
    horn_tip: float = 2.1         # MK3: rounded tip 2.1 mm wide
    horn_thickness: float = 2.0   # MK3: 2 mm, the plate and the first mm of the rim


@dataclass
class Thin:
    """Thicknesses from the guide. These are CAD thicknesses, not printed wall widths."""
    rib: float = 0.1             # guide 1.3: Thin Feature 0.1 mm, mid-plane
    slit: float = 0.1            # thin cut joining each hole to the skin (guide 1.4)
    camber_split: float = 0.05   # guide 1.5: thickened cut 0.05 mm
    spar_clearance: float = 0.05 # guide 1.4: rib cut circle offset outwards by 0.05 mm
    poke: float = 0.5            # cutters extend this far past the skin so slits open cleanly


@dataclass
class Resolution:
    section_points: int = 400    # points around each airfoil section
    station_spacing: float = 10.0  # mm between loft stations along the span (STL)
    step_station_spacing: float = 100.0  # STEP: fewer, longer ruled faces keep files small and booleans fast
    stl_tolerance: float = 0.01  # STEP backend tessellation tolerance


@dataclass
class Section:
    """A span station between the root and the tip where the planform may bend: the chord, the leading edge,
    the airfoil or the incidence change slope here. The front spar still runs straight through it."""
    z: float                          # mm from the root face
    chord: float
    le: Optional[float] = None        # mm the leading edge sits behind the root's (before incidence);
                                      # None: on the taper towards scale_center
    airfoil: Optional[str] = None     # None: blends on between the airfoils either side
    incidence: Optional[float] = None  # degrees; None: carries on linearly between the stations either side


def _interp(z: float, knots: list) -> float:
    """Piecewise linear through (z, value) knots, carried on straight past either end."""
    zs = [k[0] for k in knots]
    i = min(max(bisect.bisect_right(zs, z) - 1, 0), len(knots) - 2)
    (z0, v0), (z1, v1) = knots[i], knots[i + 1]
    return v0 + (v1 - v0) * (z - z0) / (z1 - z0)


@dataclass
class WingSpec:
    name: str
    airfoil: str                  # Selig or Lednicer .dat relative to the spec file, a library name
                                  # (clarky, see airfoil.BUILTIN, or an imported one) or naca2412 / naca23012
    span: float                   # root face to tip, mm
    root_chord: float
    tip_chord: float
    tip_airfoil: Optional[str] = None
    incidence_root: float = 0.0   # degrees, nose up
    incidence_tip: Optional[float] = None  # None: as the last station that sets one (or the root)
    dihedral: float = 0.0         # degrees; tilts the spar holes, the spar itself stays straight
    root_dihedral: float = 0.0    # degrees between the two halves, made at the root: each root face is cut at half
                                  # of it, and each half keeps its own straight spar (joined by a bent joiner)
    scale_center: list = field(default_factory=lambda: [0.0, 0.0])  # taper origin (x, y) relative to the spar, mm
    tip_le: Optional[float] = None  # mm the tip's leading edge sits behind the root's (before incidence);
                                    # None: set by the taper towards scale_center
    sections: list = field(default_factory=list)  # Section stations where the planform bends (multi-panel wings)
    weight: Optional[float] = None  # g, the aircraft's all-up weight: no longer used (older specs still load)
    print_thickness: float = 1.0  # printed line thickness: each spar and axle hole is its rod's diameter plus this
    spar: Spar = field(default_factory=Spar)
    pieces: Pieces = field(default_factory=Pieces)
    ribs: Ribs = field(default_factory=Ribs)
    aileron: Aileron = field(default_factory=Aileron)
    servo: Servo = field(default_factory=Servo)
    caps: Caps = field(default_factory=Caps)
    thin: Thin = field(default_factory=Thin)
    resolution: Resolution = field(default_factory=Resolution)
    base_dir: Path = Path(".")

    def chord(self, z: float) -> float:
        return _interp(z, [(0.0, self.root_chord)] + [(s.z, s.chord) for s in self.sections]
                       + [(self.span, self.tip_chord)])

    def incidence(self, z: float) -> float:
        knots = [(0.0, self.incidence_root)] + [(s.z, s.incidence) for s in self.sections if s.incidence is not None]
        return _interp(z, knots + [(self.span, knots[-1][1] if self.incidence_tip is None else self.incidence_tip)])

    def outer_taper(self) -> float:
        """Chord lost per mm of span on the outermost panel."""
        z0 = self.sections[-1].z if self.sections else 0.0
        return (self.chord(z0) - self.tip_chord) / (self.span - z0)

    @property
    def spar_hole(self) -> float:
        return self.spar.rod + self.print_thickness

    @property
    def rear_hole(self) -> float:
        rear = self.spar.rear
        return (rear.rod if rear and rear.rod else self.spar.rod) + self.print_thickness

    @property
    def axle_hole(self) -> float:
        return self.aileron.axle + self.print_thickness

    def rib_height(self, z: float) -> float:
        r = self.ribs
        return r.height_root + (r.height_tip - r.height_root) * z / self.span


FORMAT = 5  # spec file format, saved first in every spec; raise it (and upgrade in load_spec) when fields change.
            # 2: `weight`. 3: `root_dihedral`. 4: `flap` (removed again: dropped on load). 5: `pieces.bed_x`, `bed_y`
NUMBER_LISTS = {"cuts", "pillar_lines", "scale_center"}
NAME_BAD = set('\\/:*?"<>|')  # characters a Windows file name can't hold (the name names the output files)


class SpecError(ValueError):
    """A spec the user has to fix: the message says what and where (spar.rod, sections[2].chord...)."""


_NESTED = {"spar": Spar, "rear": RearSpar, "pieces": Pieces, "ribs": Ribs, "aileron": Aileron, "servo": Servo,
           "caps": Caps, "thin": Thin, "resolution": Resolution}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _value(where: str, kind: str, value):
    """`value` checked against a field's annotation (float, Optional[int], list, Spar...), with a message a
    user can act on when it doesn't fit. Ints stay ints in float fields (the YAML is written back as given)."""
    optional = kind.startswith("Optional[")
    kind = kind[9:-1] if optional else kind
    if value is None:
        if optional:
            return None
        raise SpecError(f"{where} needs a value")
    if kind in ("float", "int"):
        if not _is_number(value) or (kind == "int" and value != int(value)):
            hint = " (remove the quotes)" if isinstance(value, str) and _parses(value) else ""
            raise SpecError(f"{where} must be {'a whole number' if kind == 'int' else 'a number'}, got "
                            f"{value!r}{hint}")
        return int(value) if kind == "int" else value
    if kind == "bool":
        if not isinstance(value, bool):
            raise SpecError(f"{where} must be true or false, got {value!r}")
        return value
    if kind == "str":
        if _is_number(value):
            return str(value)
        if not isinstance(value, str):
            raise SpecError(f"{where} must be text, got {value!r}")
        return value
    if kind == "list":
        if not isinstance(value, (list, tuple)):
            raise SpecError(f"{where} must be a list, like [{value!r}], got {value!r}")
        if where.rsplit(".", 1)[-1] in NUMBER_LISTS:
            for i, item in enumerate(value):
                if not _is_number(item):
                    raise SpecError(f"{where}[{i}] must be a number, got {item!r}")
        return list(value)
    if kind in _CLASSES:
        if not isinstance(value, dict):
            raise SpecError(f"{where} must be a block of fields (each on its own indented line below "
                            f"'{where.rsplit('.', 1)[-1]}:'), got {value!r}")
        return _build(_CLASSES[kind], value, where + ".")
    return value


def _parses(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _build(cls, data: dict, where: str = ""):
    """`cls` from a YAML mapping, every value checked (SpecError says which field is wrong and how)."""
    import difflib
    if not isinstance(data, dict):
        raise SpecError(f"{where.rstrip('.') or 'the spec'} must be a block of fields, got {data!r}")
    known = {f.name: f for f in fields(cls) if f.name != "base_dir"}
    kwargs = {}
    for key, value in data.items():
        if key not in known:
            close = difflib.get_close_matches(str(key), known, n=1)
            raise SpecError(f"unknown field '{where}{key}'" + (f": did you mean '{close[0]}'?" if close else ""))
        f = known[key]
        if key == "sections":
            if not isinstance(value, list):
                raise SpecError(f"{where}sections must be a list of stations, got {value!r}")
            value = [_value(f"{where}sections[{i}]", "Section", v) for i, v in enumerate(value)]
        else:
            value = _value(where + key, f.type, value)
        kwargs[key] = value
    missing = [f.name for f in known.values() if f.name not in kwargs
               and f.default is MISSING and f.default_factory is MISSING]
    if missing:
        raise SpecError(f"{where.rstrip('.') or 'the spec'} needs {', '.join(where + m for m in missing)}")
    return cls(**kwargs)


_CLASSES = {c.__name__: c for c in (Spar, RearSpar, Pieces, Ribs, Aileron, Servo, Caps, Thin, Resolution, Section)}


def upgrade_holes(data: dict) -> dict:
    """Specs from before print_thickness gave the hole diameters themselves: keep those holes exactly,
    as the rod diameter that gives them."""
    pt = data.get("print_thickness", WingSpec.__dataclass_fields__["print_thickness"].default)
    for part, old, new in (("spar", "diameter", "rod"), ("aileron", "axle_diameter", "axle")):
        d = data.get(part)
        if isinstance(d, dict) and old in d:
            d[new] = round(d.pop(old) - pt, 6)
    rear = data["spar"].get("rear") if isinstance(data.get("spar"), dict) else None
    if isinstance(rear, dict) and "diameter" in rear:
        hole = rear.pop("diameter")
        rear["rod"] = None if hole is None else round(hole - pt, 6)
    return data


def load_spec(path) -> WingSpec:
    """Read and check a spec file. A file that isn't there raises FileNotFoundError; anything wrong in it
    raises SpecError (a ValueError) saying what to change."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"{path}: no such spec file")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise SpecError("not a text file (a wing spec is YAML text)") from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark else ""
        raise SpecError(f"not valid YAML: {where}{getattr(exc, 'problem', None) or exc} (check the indentation "
                        "and the colons)") from None
    if data is None:
        raise SpecError("the file is empty")
    if not isinstance(data, dict):
        raise SpecError("not a wing spec: expected fields like 'name: my_wing' and 'span: 600', one per line")
    fmt = data.pop("format", 0)
    if not _is_number(fmt) or fmt < 0:
        raise SpecError(f"format must be a whole number, got {fmt!r}")
    if fmt > FORMAT:
        raise SpecError(f"this spec was saved by a newer wingcad (spec format {fmt}; this copy reads up to "
                        f"{FORMAT}): update wingcad")
    try:
        data.pop("flap", None)  # format 4 and 5 specs may carry a flap: flaps were removed, ailerons stay
        if fmt < 1:  # written before specs carried a format: old rib and hole fields
            if isinstance(data.get("ribs"), dict):
                data["ribs"] = upgrade_ribs(data["ribs"])
            upgrade_holes(data)
        spec = _build(WingSpec, data)
        spec.base_dir = path.parent
        validate(spec)
    except (TypeError, AttributeError, KeyError) as exc:  # a value of the wrong kind the checks above missed
        raise SpecError(f"a field has a value of the wrong kind ({exc})") from None
    return spec


def dump_spec(data: dict, header: str = "") -> str:
    """Spec data (spec_to_dict) as the YAML text of a spec file, `format` first."""
    return ((f"# {header}\n" if header else "")
            + yaml.safe_dump({"format": FORMAT, **data}, sort_keys=False, default_flow_style=None))


def spec_to_dict(spec: WingSpec) -> dict:
    """Every field of the spec as plain YAML-ready data (base_dir left out)."""
    data = asdict(spec)
    data.pop("base_dir")
    return data


def save_spec(spec: WingSpec, path) -> None:
    validate(spec)
    Path(path).write_text(dump_spec(spec_to_dict(spec)), encoding="utf-8")


def snapshot_spec(spec: WingSpec, folder) -> Path:
    """Write the spec into `folder` as <name>.yaml with copies of its airfoil files beside it, so a
    build folder keeps a complete record of what it was built from. Returns the YAML's path."""
    import copy
    import shutil
    from .airfoil import find_airfoil
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    snap = copy.deepcopy(spec)
    copied = {}  # file name in the build folder -> the file it was copied from
    for obj, key in [(snap, "airfoil"), (snap, "tip_airfoil")] + [(s, "airfoil") for s in snap.sections]:
        ref = getattr(obj, key)
        source = find_airfoil(ref, spec.base_dir) if ref else None  # a file or a library airfoil
        if source is None:  # none, or a generated NACA section
            continue
        name = source.name
        if name in copied and copied[name].read_bytes() != source.read_bytes():  # two files, one name
            name = f"{source.stem}_tip{source.suffix}"
        target = folder / name
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        copied[name] = source
        setattr(obj, key, name)
    path = folder / f"{spec.name}.yaml"
    path.write_text(dump_spec(spec_to_dict(snap), "wing spec this build was made from (written by wingcad)"),
                    encoding="utf-8")
    return path


def _check_surface(spec, name: str, a, cuts: list, adj: float):
    """The aileron: inside the wing, a valid hinge line and chords, every part long enough."""
    if a.start < 0 or a.span <= 0 or a.end > spec.span:
        raise SpecError(f"{name}: start and span must put it inside the wing (0 to span)")
    if a.hinge_line not in HINGE_LINES:
        raise SpecError(f"{name}.hinge_line must be one of {', '.join(HINGE_LINES)}")
    ends = [(a.start, a.chord_start, "chord_start")]
    if a.hinge_line == "chords":
        ends.append((a.end, a.chord_end, "chord_end"))
    for z, c, key in ends:
        if not 0 < c < 0.8 * spec.chord(z):
            raise SpecError(f"{name}.{key} must be above 0 and below 80% of the wing chord there "
                             f"({0.8 * spec.chord(z):.0f} mm)")
    if a.gap <= 0 or a.end_gap <= 0 or a.axle <= 0 or a.socket < 0:
        raise SpecError(f"{name}: gap, end gap and axle diameter must be positive, socket can't be negative")
    # split at the wing's cuts: every part needs room for its adjoining sections
    inner = [c for c in cuts if a.start < c < a.end]
    for lo, hi in zip([a.start] + inner, inner + [a.end]):
        if hi - lo <= 2 * adj:
            raise SpecError(f"{name} part {lo:g}-{hi:g} mm is too short for its adjoining sections: "
                             f"move the {name} ends or the cuts")


def validate(spec: WingSpec):
    name = spec.name.strip()
    if not name or name != spec.name or name.startswith(".") or NAME_BAD & set(name) or any(ord(c) < 32 for c in name):
        raise SpecError(f"name {spec.name!r} names the output files: use letters, digits, spaces, - and _ "
                        f"(not {' '.join(sorted(NAME_BAD))}, no leading dot or spaces)")
    res = spec.resolution
    if not 60 <= res.section_points <= 4000:
        raise SpecError("resolution.section_points must be 60 to 4000 (default 400)")
    if not (0.5 <= res.station_spacing and 0.5 <= res.step_station_spacing):
        raise SpecError("resolution: station spacings must be at least 0.5 mm")
    if not 0 < res.stl_tolerance <= 1:
        raise SpecError("resolution.stl_tolerance must be above 0 and at most 1 mm")
    if abs(spec.root_dihedral) > 20:
        raise SpecError("root_dihedral must be between -20 and 20 degrees")
    if spec.weight is not None and spec.weight <= 0:
        raise SpecError("weight (the aircraft's all-up weight in g) must be positive, or left out")
    if spec.span <= 0 or spec.root_chord <= 0 or spec.tip_chord <= 0:
        raise SpecError("span and chords must be positive")
    edges = [0.0] + [s.z for s in spec.sections] + [spec.span]
    if any(b - a < 1.0 for a, b in zip(edges, edges[1:])):
        raise SpecError("sections must be at increasing span stations, at least 1 mm apart and inside (0, span)")
    if any(s.chord <= 0 for s in spec.sections):
        raise SpecError("section chords must be positive")
    cuts = list(spec.pieces.cuts)
    if cuts != sorted(cuts) or any(c <= 0 or c >= spec.span for c in cuts):
        raise SpecError("pieces.cuts must be increasing and inside (0, span)")
    adj = spec.pieces.adjoining_length
    for key in ("max_print_height", "bed_x", "bed_y"):
        value = getattr(spec.pieces, key)
        if value is not None and value <= 0:
            raise SpecError(f"pieces.{key} must be positive (or blank for no limit)")
    if (spec.pieces.bed_x is None) != (spec.pieces.bed_y is None):
        raise SpecError("pieces.bed_x and bed_y go together: give both, or neither for no bed check")
    edges = [0.0] + cuts + [spec.span]
    for a, b in zip(edges, edges[1:]):
        if b - a <= 2 * adj:
            raise SpecError(f"piece {a}-{b} mm is too short for its adjoining sections")
    if spec.spar.rod <= 0 or (spec.spar.rear and spec.spar.rear.rod is not None and spec.spar.rear.rod <= 0):
        raise SpecError("spar diameters must be positive")
    if spec.print_thickness < 0:
        raise SpecError("print thickness can't be negative")
    if spec.spar.min_wall < 0:
        raise SpecError("spar.min_wall can't be negative")
    if spec.pieces.sides not in SIDES:
        raise SpecError(f"pieces.sides must be one of {', '.join(SIDES)}")
    r = spec.ribs
    if r.pattern not in RIB_PATTERNS:
        raise SpecError(f"ribs.pattern must be one of {', '.join(RIB_PATTERNS)}")
    if not 0 < r.angle <= MAX_RIB_ANGLE:
        raise SpecError(f"ribs.angle must be above 0 and at most {MAX_RIB_ANGLE:g} degrees from the span "
                         "(vase mode can't print ribs that run along the chord)")
    if min(r.front_pitch, r.rear_pitch) < MIN_RIB_PITCH:
        raise SpecError(f"ribs.front_pitch and rear_pitch must be at least {MIN_RIB_PITCH:g} mm")
    if r.wall is not None and r.wall < MIN_LINE:
        raise SpecError(f"ribs.wall must be at least {MIN_LINE:g} mm (blank: as long as the slanted walls)")
    if r.pillar_node_radius < 0 or r.height_root <= 0 or r.height_tip <= 0:
        raise SpecError("ribs.pillar_node_radius can't be negative and the rib heights must be positive")
    for band in r.pillar_bands:
        if len(band) != 2 or band[0] is None or (band[1] is not None and band[1] <= band[0]):
            raise SpecError(f"ribs.pillar_bands entry {band} must be [from, to] with to > from (to may be null)")
    for disc in r.pillar_discs:
        if len(disc) != 3 or any(v is None for v in disc) or disc[2] <= 0:
            raise SpecError(f"ribs.pillar_discs entry {disc} must be [x, z, radius] with a positive radius")
    if r.pattern == "imported":
        if not r.drawing_lines and not r.drawing_discs:
            raise SpecError("ribs: the imported pattern has no drawing: import a DXF or SVG rib design first")
        if r.drawing_scale <= 0:
            raise SpecError("ribs.drawing_scale must be positive")
        for name, size in (("drawing_lines", 4), ("drawing_discs", 3)):
            for item in getattr(r, name):
                if not isinstance(item, (list, tuple)) or len(item) != size or not all(map(_is_number, item)):
                    raise SpecError(f"ribs.{name} entry {item} must be {size} numbers")
    for line in r.lines:
        problem = line_problem(line)
        if problem:
            raise SpecError(f"ribs.lines entry {line}: {problem}")
    a = spec.aileron
    if a.enabled:
        _check_surface(spec, "aileron", a, cuts, adj)
    s = spec.servo
    if s.enabled:
        if not a.enabled:
            raise SpecError("servo: the servo pocket drives the aileron: turn the aileron on too")
        if s.end not in SERVO_ENDS:
            raise SpecError(f"servo.end must be one of {', '.join(SERVO_ENDS)}")
        if min(s.width, s.height, s.depth) <= 0:
            raise SpecError("servo: width, height and depth must be positive")
        if s.cable_width < 0 or s.cable_height < 0 or (s.cable_width > 0 and not 0 < s.cable_height < s.height):
            raise SpecError("servo: the cable notch can't be negative and must be less tall than the pocket")
        if s.axle_gap < 0:
            raise SpecError("servo: axle gap can't be negative")
    c = spec.caps
    if c.enabled:
        if c.clearance < 0 or min(c.wall, c.depth, c.wing_plate, c.aileron_plate) <= 0:
            raise SpecError("caps: wall, rim depth and plates must be positive, clearance can't be negative")
        if not 0 < c.screw_hole < spec.spar.rod:
            raise SpecError("caps: the screw hole must be positive and smaller than the spar")
        if min(c.horn_depth, c.horn_width, c.horn_tip, c.horn_thickness) <= 0 or c.horn_tip > c.horn_width:
            raise SpecError("caps: horn sizes must be positive, its tip no wider than its base")
        if c.horn_from_te < 0:
            raise SpecError("caps: horn_from_te can't be negative")
