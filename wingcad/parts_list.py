"""The parts list a build writes into its folder (<name>_parts.txt) and ends its log with: what to buy or cut
for each wing half (spar rods, axles, servos, screws, the joiner), and every printed part with its height,
footprint and whether it fits the printer."""
from __future__ import annotations

from .fit import bed_fit
from .geometry import Wing
from .spec import printer_set

HALVES = {"right": "the right half", "left": "the left half", "both": "both halves"}


def hardware(wing: Wing) -> list[tuple[str, str]]:
    """(item, what) for one wing half."""
    spec = wing.spec
    sp = spec.spar
    out = [("Front spar rod", f"{sp.rod:g} mm, {spec.span:.0f} mm long (root to tip)")]
    if spec.pieces.sides == "both" and not spec.root_dihedral and not spec.dihedral:
        out[-1] = (out[-1][0], out[-1][1] + f", or one {2 * spec.span:.0f} mm rod through both halves")
    if sp.rear is not None:
        rod = sp.rear.rod or sp.rod
        out.append(("Rear spar rod", f"{rod:g} mm, {sp.rear.depth:g} mm into piece 1 (plus what the fuselage takes)"))
    for s in wing.surfaces:
        a = s.aileron
        ends = s.sockets() or [(a.start, a.end)]
        z0, z1 = min(ends[0][0], a.start), max(ends[-1][1], a.end)
        out.append((f"{s.kind.capitalize()} axle", f"{a.axle:g} mm, {z1 - z0:.0f} mm long ({z0:.0f} to {z1:.0f} mm "
                                                    "from the root, through both sockets)"))
    for s in wing.servos():
        v = s.servo
        mk3 = " (as MK3's EMAX ES08MA II)" if (v.width, v.height, v.depth) == (24.0, 13.0, 25.0) else ""
        out.append((f"{s.kind.capitalize()} servo", f"fits a {v.width:g} x {v.height:g} mm pocket, {v.depth:g} mm deep, "
                                                     f"at the {v.end} end of the {s.kind}{mk3}"))
    if spec.caps.enabled:
        caps = ["wing cap"] + [f"{s.kind} cap" for s in wing.surfaces]
        out.append(("End caps", f"{', '.join(caps)}; one screw through the wing cap's {spec.caps.screw_hole:g} mm hole "
                                "into the spar's insert"))
    if spec.root_dihedral:
        out.append(("Spar joiner", f"bent to {spec.root_dihedral:g} deg (dihedral at the root), joins the two front "
                                   "spars"))
    return out


def parts_list(wing: Wing, printed: list) -> str:
    """printed: (what, footprint or None) for each part this build wrote or kept."""
    spec = wing.spec
    p = spec.pieces
    lines = [f"Parts list for {spec.name}: {HALVES[p.sides]}", ""]
    count = " (twice: once for each half)" if p.sides == "both" else ""
    lines.append(f"For each wing half{count}:")
    items = hardware(wing)
    width = max(len(item) for item, _ in items)
    lines += [f"  {item:<{width}}  {what}" for item, what in items]
    lines += ["", "Printed parts" + (f" (bed {p.bed_x:g} x {p.bed_y:g} mm)" if p.bed_x and p.bed_y else "") + ":"]
    rows = []
    sides = "both halves" if p.sides == "both" else p.sides
    for what, fp in printed:
        if fp is None:
            rows.append((what, sides, "", "", "no STL: not measured"))
            continue
        fits = ""
        if printer_set(p):  # off by default: no fit column without a printer
            ok, how = bed_fit(fp, p.bed_x, p.bed_y, p.max_print_height)
            fits = how[:1].upper() + how[1:] if ok else f"DOES NOT FIT: {how}"
            if ok and not (p.bed_x and p.bed_y):
                fits = "Fits the height (no bed size set)"
        rows.append((what, sides, f"{fp.height:.0f} mm tall", fp.text(), fits))
    if rows:
        w = [max(len(r[i]) for r in rows) for i in range(4)]
        lines += [f"  {r[0]:<{w[0]}}  {r[1]:<{w[1]}}  {r[2]:>{w[2]}}  {r[3]:>{w[3]}}  {r[4]}".rstrip() for r in rows]
    else:
        lines.append("  none written")
    return "\n".join(lines) + "\n"
