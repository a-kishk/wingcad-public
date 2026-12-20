"""Import a wing from XFLR5: the wing editor's or the plane's XML export (File > Export to XML).

XFLR5 describes a half wing as sections along the span, each with
  y_position   span station, measured along the panels (so with dihedral, not projected)
  Chord        chord
  xOffset      leading edge, measured back from the root's leading edge (sweep)
  Dihedral     dihedral of the panel from this section to the next one (the tip's is not used)
  Twist        degrees, nose up, about the quarter chord
  Right_Side_FoilName / Left_Side_FoilName  the airfoil, by name
in the file's length unit (<Units><length_unit_to_meter>). The wing's Tilt_angle adds to every twist.

wingcad builds panels that each taper straight, all around one straight spar. Span, chords, sweep
(the leading-edge offsets, as `le` and `tip_le`), twist (as incidence) and the airfoils come across;
every XFLR5 section where the planform bends becomes one of the spec's `sections`, and sections that lie
on a straight taper with their neighbours are merged. The dihedral must be the same on every panel: the
straight spar can't bend, so a wing whose dihedral changes partway out is refused. Spar, ribs, pieces,
ailerons and the rest keep wingcad's defaults: XFLR5 knows nothing about printing.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .airfoil import import_dat, is_naca, library_name, load_dat

# how far an XFLR5 section may sit off the straight taper through its neighbours and still be merged
TOL_MM = 0.5
TOL_DEG = 0.05


@dataclass
class Section:
    y: float          # mm along the span from the XFLR5 wing's root
    chord: float      # mm
    x_offset: float   # mm, leading edge behind the root's
    dihedral: float   # deg, of the panel outboard of this section
    twist: float      # deg, nose up
    foil: str         # right-hand side airfoil name
    left_foil: str


@dataclass
class XflrWing:
    name: str
    kind: str         # MAINWING, SECONDWING, ELEVATOR, FIN
    tilt: float       # deg
    symmetric: bool
    sections: list
    plane: str = ""   # the plane's name, for a plane export


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1].lower()


def _child(el, name: str):
    """XFLR5 writes Name / Tilt_angle but reads them in any case: do the same."""
    return next((c for c in el if _tag(c) == name.lower()), None)


def _text(el, name: str, default: str = "") -> str:
    c = _child(el, name)
    return c.text.strip() if c is not None and c.text else default


def _float(el, name: str, default: float = 0.0) -> float:
    text = _text(el, name)
    try:
        return float(text) if text else default
    except ValueError:
        raise ValueError(f"XFLR5 file: <{name}> holds '{text}', not a number") from None


def read_xflr5(path) -> list[XflrWing]:
    """Every wing in an XFLR5 XML export (one for a wing export; the main wing, elevator, fin... for a plane)."""
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError(f"{path.name} is not an XML file ({exc})") from None
    if _tag(root) != "explane":
        raise ValueError(f"{path.name} is not an XFLR5 XML export (it starts with <{root.tag}>, not <explane>). "
                         "In XFLR5, use the wing editor's or the plane's Export to XML.")
    units = _child(root, "units")
    to_mm = 1000.0 * (_float(units, "length_unit_to_meter", 1.0) if units is not None else 1.0)
    plane = _child(root, "plane")
    plane_name = _text(plane, "name") if plane is not None else ""
    wings = []
    for w in (plane if plane is not None else root):
        if _tag(w) != "wing":
            continue
        secs = _child(w, "sections")
        sections = []
        for s in (secs if secs is not None else []):
            if _tag(s) != "section":
                continue
            right = _text(s, "Right_Side_FoilName")
            sections.append(Section(
                y=_float(s, "y_position") * to_mm, chord=_float(s, "Chord") * to_mm,
                x_offset=_float(s, "xOffset") * to_mm, dihedral=_float(s, "Dihedral"), twist=_float(s, "Twist"),
                foil=right, left_foil=_text(s, "Left_Side_FoilName", right)))
        wings.append(XflrWing(name=_text(w, "Name", "wing"), kind=_text(w, "Type", "MAINWING").upper(),
                              tilt=_float(w, "Tilt_angle"), symmetric=_text(w, "Symetric", "true").lower() != "false",
                              sections=sorted(sections, key=lambda s: s.y), plane=plane_name))
    if not wings:
        raise ValueError(f"{path.name} has no <wing> in it")
    return wings


def pick_wing(wings: list[XflrWing], which: str = None) -> XflrWing:
    """The wing named or typed `which` (Main Wing, ELEVATOR...); by default the main wing."""
    if which:
        for w in wings:
            if which.strip().lower() in (w.name.lower(), w.kind.lower()):
                return w
        raise ValueError(f"no wing '{which}' in the file; it has: "
                         + ", ".join(f"{w.name} ({w.kind})" for w in wings))
    return next((w for w in wings if w.kind == "MAINWING"), wings[0])


def _on_line(a: Section, m: Section, b: Section) -> bool:
    """Whether section m lies on the straight taper from a to b (chord, leading edge, twist and airfoil)."""
    t = (m.y - a.y) / (b.y - a.y)
    line = lambda u, v: u + t * (v - u)  # noqa: E731
    return (abs(m.chord - line(a.chord, b.chord)) <= TOL_MM and abs(m.x_offset - line(a.x_offset, b.x_offset)) <= TOL_MM
            and abs(m.twist - line(a.twist, b.twist)) <= TOL_DEG and a.foil == m.foil == b.foil)


def _panels(wing: XflrWing) -> list[Section]:
    """The sections where the planform bends, root and tip included: sections on a straight taper with their
    neighbours are left out. ValueError if the dihedral changes, which the straight spar can't follow."""
    secs = wing.sections
    if len(secs) < 2:
        raise ValueError(f"XFLR5 wing '{wing.name}' has {len(secs)} section(s); it needs a root and a tip")
    if secs[-1].y - secs[0].y <= 0:
        raise ValueError(f"XFLR5 wing '{wing.name}' has no span")
    breaks = [f"at {s.y:g} mm it changes from {secs[0].dihedral:g} to {s.dihedral:g} deg"
              for s in secs[1:-1] if abs(s.dihedral - secs[0].dihedral) > 0.01]
    if breaks:
        raise ValueError(
            f"XFLR5 wing '{wing.name}' changes dihedral partway out: " + "; ".join(breaks) + ". wingcad runs one "
            "straight spar through the whole wing, so the dihedral must be the same on every panel. Import "
            "the panels as separate XFLR5 wings, or give every panel the same dihedral.")
    kept, i = [secs[0]], 0
    while i < len(secs) - 1:
        j = i + 1
        while j + 1 < len(secs) and all(_on_line(secs[i], m, secs[j + 1]) for m in secs[i + 1:j + 1]):
            j += 1
        kept.append(secs[j])
        i = j
    return kept


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def find_foil(name: str, dat_files) -> str | None:
    """A spec airfoil reference for XFLR5's airfoil `name`: one of `dat_files` (matched on the name in the
    file's first line or on the file name) imported into My airfoils, a NACA section, or a library airfoil."""
    want = _slug(name)
    for path in dat_files:
        try:
            title = load_dat(path).name
        except (OSError, ValueError):
            continue
        if want and want in (_slug(title), _slug(Path(path).stem)):
            return import_dat(path)
    compact = name.replace(" ", "").replace("-", "")
    if is_naca(compact):
        return compact.lower()
    lead = re.match(r"[a-z]+\d+", _slug(name))  # SD7037-092-88 -> sd7037
    for ref in (name, _slug(name), compact, lead.group(0) if lead else ""):
        key = library_name(ref)
        if key:
            return key
    return None


def spec_from_xflr5(path, dat_files=(), which: str = None, base: dict = None) -> tuple[dict, list[str]]:
    """Spec data (as spec_to_dict gives it) for the wing in an XFLR5 XML export, and notes for the user.
    `dat_files` are the airfoils' .dat files (those next to the XML are looked at too); each one used is
    copied into My airfoils. `base` gives the structure settings (default: wingcad's defaults)."""
    from .geometry import Wing
    from .spec import WingSpec, _build, spec_to_dict, validate

    path = Path(path)
    wing = pick_wing(read_xflr5(path), which)
    kept = _panels(wing)
    root, tip, mids = kept[0], kept[-1], kept[1:-1]
    notes = []
    dats = list(dat_files) + sorted(p for p in path.parent.glob("*") if p.suffix.lower() == ".dat")
    refs, missing = {}, []
    for name in dict.fromkeys(s.foil for s in kept):
        refs[name] = find_foil(name, dats)
        if refs[name] is None:
            missing.append(name)
    if missing:
        raise FileNotFoundError("no .dat file for the airfoil(s) " + ", ".join(f"'{m}'" for m in missing)
                                + ". In XFLR5, export them (File > Export foil, in the airfoil design view) and "
                                "give them to the import, or put them next to the XML file.")
    data = spec_to_dict(WingSpec(name="wing", airfoil="naca2412", span=1, root_chord=1, tip_chord=1)) \
        if base is None else dict(base)
    span = tip.y - root.y
    sections = []
    for n, s in enumerate(mids, 1):
        # XFLR5 blends the airfoil between neighbouring sections: a station sets its own where it isn't
        # just the same airfoil carried on
        foil = refs[s.foil] if s.foil != kept[n - 1].foil or s.foil != kept[n + 1].foil else None
        sections.append(dict(z=round(s.y - root.y, 2), chord=round(s.chord, 2), le=round(s.x_offset - root.x_offset, 2),
                             airfoil=foil, incidence=round(wing.tilt + s.twist, 3)))
    incidence_tip = round(wing.tilt + tip.twist, 3)
    last_incidence = sections[-1]["incidence"] if sections else round(wing.tilt + root.twist, 3)
    sweep = round(tip.x_offset - root.x_offset, 2)
    data.update(
        name=_slug(f"{wing.plane} {wing.name}" if wing.plane else wing.name) or _slug(path.stem) or "wing",
        airfoil=refs[root.foil], tip_airfoil=refs[tip.foil] if tip.foil != kept[-2].foil else None,
        span=round(span, 2), root_chord=round(root.chord, 2), tip_chord=round(tip.chord, 2),
        incidence_root=round(wing.tilt + root.twist, 3),
        incidence_tip=incidence_tip if abs(incidence_tip - last_incidence) > 1e-9 else None,
        dihedral=round(root.dihedral, 3), scale_center=[0.0, 0.0], tip_le=sweep if sweep or sections else None,
        sections=sections)
    data["pieces"] = dict(data["pieces"], cuts=[])
    spec = _build(WingSpec, data)
    spec.base_dir = path.parent
    validate(spec)
    data = spec_to_dict(spec)

    notes.append(f"Imported XFLR5 wing '{wing.name}' ({wing.kind}) from {path.name}: span {span:g} mm, chord "
                 f"{root.chord:g} to {tip.chord:g} mm, sweep {tip.x_offset - root.x_offset:g} mm at the tip, "
                 f"dihedral {root.dihedral:g} deg, incidence {spec.incidence(0):g} to {spec.incidence(span):g} deg.")
    if mids:
        notes.append(f"{len(kept) - 1} panels: the planform bends at " + ", ".join(f"{s['z']:g}" for s in sections)
                     + " mm (the spec's panel breaks). The front spar runs straight through all of them.")
    if len(wing.sections) > len(kept):
        notes.append(f"{len(wing.sections) - len(kept)} XFLR5 section(s) lay on a straight taper with their "
                     "neighbours and were merged.")
    if abs(root.dihedral) > 1e-9:
        notes.append("Dihedral: wingcad's dihedral keeps one straight spar across both halves and tilts the spar "
                     "holes through the sections, so only a small angle fits. If each half gets its own spar, "
                     "joined at an angle at the root, set the dihedral to 0.")
    if root.y > 1e-6:
        notes.append(f"The XFLR5 wing starts {root.y:g} mm out from the centre line; wingcad's span starts there.")
    if not wing.symmetric and any(s.left_foil != s.foil for s in wing.sections):
        notes.append("The left side has other airfoils; the right side was imported.")
    for name, ref in refs.items():
        notes.append(f"Airfoil {name}: {ref}")
    notes.append("Spar, ribs, pieces, ailerons, servo and caps are wingcad's defaults: set them on their tabs. "
                 "The wing is one piece until you add cuts.")
    from .room import spar_room
    notes.append(spar_room(Wing(spec)).describe(spec))
    return data, notes
