"""End caps (MK3 parts 06 and 07): the wing cap on the tip and the aileron cap with the push-rod horn.

Each cap is a plate the size of the part's end plus clearance and wall, and a rim that slides over the
part's end. Both are prisms of the part's largest section under the rim, so they are built in their own
frame: the plate on the bed from z = 0, the rim above it, X and Y as in the wing's section plane at that
end. They print solid in an ordinary slicer, so the vase layer check does not apply to them.
"""
from __future__ import annotations

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from .csg import Cylinder, Loft, Piece, Union
from .geometry import Aileron, Wing

CAP_POINTS = 600  # points around a cap's outline: the round trailing edge is small
CAPS = {"WC": "wing end cap", "AC": "aileron end cap"}  # piece ids for --piece, the window and the log


def _under_rim(outline, z0: float, z1: float):
    """Everything the rim must clear between z0 and z1: the part's sections there, together."""
    return unary_union([outline(z) for z in (z0, (z0 + z1) / 2, z1)]).buffer(0)


def _prism(poly, z0: float, z1: float, name: str, points: int = CAP_POINTS) -> Loft:
    return Loft([(z0, poly), (z1, poly)], False, name, points=points)


def cap_end(surface) -> str:
    """Which end of the aileron gets the cap: its servo's, else inboard (MK3)."""
    return surface.servo.end if surface.servo else "inboard"


def wing_cap(wing: Wing) -> Piece:
    """The tip cap: plate with the screw hole on the spar centre, rim over the last `depth` mm of the wing."""
    spec, c = wing.spec, wing.spec.caps
    tip = spec.span
    part = _under_rim(lambda z: wing.outline(z, wing.notched(min(z, tip - 1e-3))), tip - c.depth, tip)
    top = c.wing_plate + c.depth
    body = _prism(part.buffer(c.clearance + c.wall, 32), 0.0, top, "wing cap")
    inner = _prism(part.buffer(c.clearance, 32), c.wing_plate, top + 1.0, "wing cap rim")
    x, y = wing.hole_center("front_spar", tip)
    screw = Cylinder((x, y, -1.0), (x, y, c.wing_plate + 1.0), c.screw_hole / 2, "screw hole")
    return Piece(0, f"{spec.name}_wing_cap", 0.0, top, body, [inner, screw])


def aileron_cap(wing: Wing, surface=None) -> Piece:
    """The aileron cap: plate with the axle hole on the nose centre, rim over `depth` mm of the
    surface, and the push-rod horn hanging below the lower edge `horn_from_te` ahead of the trailing edge."""
    s = surface or wing.ail
    spec, c, a = wing.spec, wing.spec.caps, s.aileron
    ail = Aileron(wing, s)
    inboard = cap_end(s) == "inboard"
    z_end = a.start if inboard else a.end
    za, zb = (a.start, a.start + c.depth) if inboard else (a.end - c.depth, a.end)
    part = _under_rim(ail.outline, za, zb)
    outer = part.buffer(c.clearance + c.wall, 32)
    top = c.aileron_plate + c.depth

    # horn: from a base inside the plate down to a round tip, straight down (-Y) from the lower edge
    te = ail.outline(z_end).bounds[2]
    xc = te - c.horn_from_te
    b = outer.bounds
    edge = outer.intersection(LineString([(xc, b[1] - 1), (xc, b[3] + 1)])).bounds[1]
    r = c.horn_tip / 2
    base = box(xc - c.horn_width / 2, edge, xc + c.horn_width / 2, edge + 1.0).intersection(outer.buffer(-0.01))
    horn = unary_union([base, Point(xc, edge - c.horn_depth + r).buffer(r, 32)]).convex_hull
    body = Union([_prism(outer, 0.0, top, f"{s.kind} cap"),
                  _prism(horn, 0.0, c.horn_thickness, "horn", points=200)], f"{s.kind} cap")
    # the rim's inside is cut after the horn joins: the horn never reaches into the clearance
    inner = _prism(part.buffer(c.clearance, 32), c.aileron_plate, top + 1.0, f"{s.kind} cap rim")
    x, y = s.axle_center(z_end)
    axle = Cylinder((x, y, -1.0), (x, y, c.aileron_plate + 1.0), s.axle_hole / 2, "axle hole")
    return Piece(0, f"{spec.name}_{s.kind}_cap", 0.0, top, body, [inner, axle])


def cap_parts(wing: Wing) -> list[tuple[str, Piece]]:
    """(piece id, recipe) for every cap this wing gets: none with caps off, the aileron cap only with
    an aileron."""
    if not wing.spec.caps.enabled:
        return []
    return [("WC", wing_cap(wing))] + [("AC", aileron_cap(wing, s)) for s in wing.surfaces]


def cap_notes(wing: Wing) -> list[str]:
    """Things worth knowing before printing or fitting the caps (build log)."""
    c = wing.spec.caps
    notes = ["end caps print solid, plate down, in an ordinary slicer (not vase mode; the wing cap on the tip in "
             "plain PLA). The layer check does not apply to them."]
    for s in wing.surfaces:
        a, k = s.aileron, s.kind
        if c.clearance + c.wall > a.gap - 1e-9:
            notes.append(f"the {k} cap's rim ({c.clearance:g} + {c.wall:g} mm) fills the {a.gap:g} mm cove gap "
                         f"round the {k}'s nose, as on MK3")
        if c.aileron_plate >= a.end_gap:
            notes.append(f"the {k} cap's plate ({c.aileron_plate:g} mm) is as thick as the {a.end_gap:g} mm end gap")
    return notes
