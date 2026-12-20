"""Read a rib design drawn in another program: a 2D DXF or SVG file, as straight lines and circles in mm.

The drawing is the rib layout seen from above, as the planform preview shows it: the span runs to the right
(root on the left) and the chord runs down (leading edge at the top). Every line, polyline, arc, spline and
path becomes straight ribs (curves are split into short straight pieces); every circle becomes a full-depth
disc. The result is moved so the drawing's top left corner sits at (0, 0); `place()` then scales it and puts
it on the wing (spec fields ribs.drawing_scale, drawing_x and drawing_z).

Vase mode can't print ribs that run along the chord, so pieces of the drawing more than MAX_RIB_ANGLE from the
span are left out; place() counts them.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from shapely.geometry import LineString

from .spec import MAX_RIB_ANGLE, line_angle

FORMATS = (".dxf", ".svg")
CURVE_STEP = 2.0    # mm: curves are split into straight pieces about this long ...
TOLERANCE = 0.1     # ... and straight runs merged while they stay this close to the curve
DXF_UNITS = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 8: 25.4e-6, 9: 25.4e-3, 10: 914.4, 14: 100.0}


class DrawingError(ValueError):
    """The file can't be read as a rib design."""


def read_drawing(path) -> dict:
    """The rib design in `path` as {"file", "lines": [[x0, y0, x1, y1]], "discs": [[x, y, r]], "skipped"}:
    mm, x along the span from the drawing's left edge, y down from its top edge. `skipped` names the
    drawing elements that were not read (text, blocks...)."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in FORMATS:
        raise DrawingError(f"{path.name}: pick a .dxf or .svg file")
    text = path.read_text(encoding="utf-8", errors="replace")
    polylines, circles, skipped = (_read_dxf if suffix == ".dxf" else _read_svg)(text)
    lines = []
    for pts in polylines:
        pts = np.asarray(pts, float)
        if len(pts) < 2:
            continue
        g = LineString(pts)
        if len(pts) > 2:
            g = g.simplify(TOLERANCE)
        c = np.asarray(g.coords)
        lines += [[*a, *b] for a, b in zip(c, c[1:]) if math.dist(a, b) > 1e-6]
    if not lines and not circles:
        raise DrawingError(f"{path.name}: no lines, curves or circles found")
    xs = [v for l in lines for v in (l[0], l[2])] + [c[0] - c[2] for c in circles]
    ys = [v for l in lines for v in (l[1], l[3])] + [c[1] + c[2] for c in circles]
    x0, top = min(xs), max(ys)  # drawings are y up: the top edge is the leading edge
    r = lambda v: round(float(v), 3)  # noqa: E731
    return {"file": path.name,
            "lines": [[r(a - x0), r(top - b), r(c - x0), r(top - d)] for a, b, c, d in lines],
            "discs": [[r(x - x0), r(top - y), r(rad)] for x, y, rad in circles],
            "skipped": skipped}


def size(lines: list, discs: list) -> tuple[float, float]:
    """Width (along the span) and depth (along the chord) of a drawing, unscaled."""
    xs = [v for l in lines for v in (l[0], l[2])] + [x + r for x, _, r in discs] + [0.0]
    ys = [v for l in lines for v in (l[1], l[3])] + [y + r for _, y, r in discs] + [0.0]
    return max(xs), max(ys)


def place(ribs) -> tuple[list, list, int]:
    """The spec's imported drawing on the wing: (lines [x0, z0, x1, z1], discs [x, z, r], left out), scaled by
    drawing_scale about its top left corner, which goes drawing_x behind the front spar and drawing_z from
    the root."""
    s, x, z = ribs.drawing_scale, ribs.drawing_x, ribs.drawing_z
    lines, dropped = [], 0
    for a, b, c, d in ribs.drawing_lines:
        line = [z + s * a, x + s * b, z + s * c, x + s * d]
        line = [round(v, 3) for v in (line[1], line[0], line[3], line[2])]  # as freehand ribs: [x0, z0, x1, z1]
        if line[1] > line[3]:
            line = line[2:] + line[:2]
        if math.hypot(line[2] - line[0], line[3] - line[1]) < 0.01 or line_angle(line) > MAX_RIB_ANGLE:
            dropped += 1
        else:
            lines.append(line)
    discs = [[round(x + s * b, 3), round(z + s * a, 3), round(s * r, 3)] for a, b, r in ribs.drawing_discs]
    return lines, discs, dropped


# ---- DXF -----------------------------------------------------------------------------------------------------

def _pairs(text: str) -> list[tuple[int, str]]:
    rows = text.splitlines()
    out = []
    for i in range(0, len(rows) - 1, 2):
        try:
            out.append((int(rows[i].strip()), rows[i + 1].strip()))
        except ValueError:
            raise DrawingError(f"not a text DXF file (line {i + 1}); save it as ASCII DXF") from None
    return out


def _arc(cx, cy, r, a0, a1) -> list:
    """Points along a counter-clockwise arc from a0 to a1 (degrees)."""
    sweep = (a1 - a0) % 360 or 360
    n = max(2, int(math.ceil(math.radians(sweep) * r / CURVE_STEP)) + 1)
    t = np.radians(a0 + np.linspace(0, sweep, n))
    return list(zip(cx + r * np.cos(t), cy + r * np.sin(t)))


def _bulge(p, q, bulge) -> list:
    """Points from p to q along a polyline segment with a DXF bulge (tan of a quarter of the arc's angle)."""
    if abs(bulge) < 1e-9:
        return [p, q]
    angle = 4 * math.atan(bulge)
    chord = math.dist(p, q)
    r = chord / (2 * math.sin(abs(angle) / 2))
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    h = math.sqrt(max(r * r - chord * chord / 4, 0.0)) * (1 if abs(angle) < math.pi else -1) * math.copysign(1, bulge)
    nx, ny = -(q[1] - p[1]) / chord, (q[0] - p[0]) / chord
    cx, cy = mx + nx * h, my + ny * h
    a0, a1 = math.degrees(math.atan2(p[1] - cy, p[0] - cx)), math.degrees(math.atan2(q[1] - cy, q[0] - cx))
    pts = _arc(cx, cy, r, a0, a1) if bulge > 0 else _arc(cx, cy, r, a1, a0)[::-1]
    return [p] + pts[1:-1] + [q]


def _bspline(ctrl, knots, degree, weights=None) -> list:
    """Points along a (rational) B-spline, by de Boor's algorithm."""
    ctrl = np.asarray(ctrl, float)
    w = np.ones(len(ctrl)) if not weights or len(weights) != len(ctrl) else np.asarray(weights, float)
    if len(knots) != len(ctrl) + degree + 1:  # no usable knots: clamped and uniform
        inner = max(len(ctrl) - degree - 1, 0)
        knots = [0.0] * (degree + 1) + [i / (inner + 1) for i in range(1, inner + 1)] + [1.0] * (degree + 1)
    k = np.asarray(knots, float)
    hom = np.c_[ctrl * w[:, None], w]
    length = float(np.sum(np.linalg.norm(np.diff(ctrl, axis=0), axis=1)))
    ts = np.linspace(k[degree], k[len(ctrl)], max(8, int(length / CURVE_STEP) + 2))
    out = []
    for t in ts:
        span = min(max(np.searchsorted(k, t, side="right") - 1, degree), len(ctrl) - 1)
        d = [hom[j + span - degree].copy() for j in range(degree + 1)]
        for r in range(1, degree + 1):
            for j in range(degree, r - 1, -1):
                i = j + span - degree
                den = k[i + degree + 1 - r] - k[i]
                a = 0.0 if den == 0 else (t - k[i]) / den
                d[j] = (1 - a) * d[j - 1] + a * d[j]
        out.append(tuple(d[degree][:2] / d[degree][2]))
    return out


def _entities(pairs: list) -> tuple[list, float]:
    """The ENTITIES section as (type, [(code, value)]) records, and the drawing unit in mm."""
    unit = 1.0
    for i, (code, value) in enumerate(pairs):
        if code == 9 and value == "$INSUNITS" and i + 1 < len(pairs):
            unit = DXF_UNITS.get(int(float(pairs[i + 1][1])), 1.0)
            break
    ents, inside, current = [], False, None
    for code, value in pairs:
        if code == 0:
            if current:
                ents.append(current)
                current = None
            if value == "ENDSEC":
                inside = False
            elif inside:
                current = (value, [])
        elif code == 2 and value == "ENTITIES":
            inside = True
        elif current:
            current[1].append((code, value))
    return ents, unit


def _read_dxf(text: str):
    ents, unit = _entities(_pairs(text))
    polylines, circles, skipped = [], [], set()
    poly = None  # an old-style POLYLINE being read: [points, bulges, closed]
    for kind, rec in ents:
        f = {}
        for code, value in rec:
            f.setdefault(code, []).append(value)
        g = lambda c, d=0.0: float(f[c][0]) if c in f else d  # noqa: E731
        if kind == "LINE":
            polylines.append([(g(10), g(20)), (g(11), g(21))])
        elif kind == "CIRCLE":
            circles.append((g(10), g(20), g(40)))
        elif kind == "ARC":
            polylines.append(_arc(g(10), g(20), g(40), g(50), g(51)))
        elif kind == "LWPOLYLINE":
            pts, bulges = [], []
            for code, value in rec:
                if code == 10:
                    pts.append([float(value), 0.0])
                    bulges.append(0.0)
                elif code == 20 and pts:
                    pts[-1][1] = float(value)
                elif code == 42 and bulges:
                    bulges[-1] = float(value)
            polylines.append(_with_bulges([tuple(p) for p in pts], bulges, int(g(70)) & 1))
        elif kind == "POLYLINE":
            poly = [[], [], int(g(70)) & 1]
        elif kind == "VERTEX" and poly is not None:
            poly[0].append((g(10), g(20)))
            poly[1].append(g(42))
        elif kind == "SEQEND" and poly is not None:
            polylines.append(_with_bulges(*poly))
            poly = None
        elif kind == "SPLINE":
            degree = int(g(71, 3))
            ctrl = list(zip(map(float, f.get(10, [])), map(float, f.get(20, []))))
            fit = list(zip(map(float, f.get(11, [])), map(float, f.get(21, []))))
            if len(ctrl) > degree:
                polylines.append(_bspline(ctrl, [float(v) for v in f.get(40, [])], degree,
                                          [float(v) for v in f.get(41, [])]))
            elif len(fit) > 1:
                polylines.append(fit)
        elif kind == "ELLIPSE":
            cx, cy, mx, my, ratio = g(10), g(20), g(11), g(21), g(40, 1.0)
            t0, t1 = g(41), g(42, 2 * math.pi)
            if t1 <= t0:
                t1 += 2 * math.pi
            a = math.hypot(mx, my)
            n = max(8, int((t1 - t0) * a / CURVE_STEP) + 2)
            t = np.linspace(t0, t1, n)
            ux, uy, vx, vy = mx, my, -my * ratio, mx * ratio
            polylines.append(list(zip(cx + ux * np.cos(t) + vx * np.sin(t), cy + uy * np.cos(t) + vy * np.sin(t))))
        elif kind not in ("SEQEND", "VERTEX"):
            skipped.add(kind)
    polylines = [[(x * unit, y * unit) for x, y in pts] for pts in polylines]
    circles = [(x * unit, y * unit, r * unit) for x, y, r in circles]
    return polylines, circles, sorted(skipped)


def _with_bulges(pts: list, bulges: list, closed: int) -> list:
    if closed and pts:
        pts, bulges = pts + [pts[0]], bulges + [0.0]
    out = pts[:1]
    for i in range(len(pts) - 1):
        out += _bulge(pts[i], pts[i + 1], bulges[i])[1:]
    return out


# ---- SVG -----------------------------------------------------------------------------------------------------

SVG_UNITS = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": 25.4 / 96, "": 25.4 / 96}
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _length(text, default=None):
    m = re.fullmatch(rf"\s*({_NUM})\s*([a-z%]*)\s*", text or "")
    if not m or m.group(2) == "%":
        return default
    return float(m.group(1)) * SVG_UNITS.get(m.group(2), 25.4 / 96)


def _transform(text: str) -> np.ndarray:
    m = np.eye(3)
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        v = [float(a) for a in re.findall(_NUM, args)]
        t = np.eye(3)
        if name == "matrix" and len(v) == 6:
            t[:2] = [[v[0], v[2], v[4]], [v[1], v[3], v[5]]]
        elif name == "translate" and v:
            t[0, 2], t[1, 2] = v[0], v[1] if len(v) > 1 else 0.0
        elif name == "scale" and v:
            t[0, 0], t[1, 1] = v[0], v[1] if len(v) > 1 else v[0]
        elif name == "rotate" and v:
            a = math.radians(v[0])
            r = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
            if len(v) == 3:
                r = np.array([[1, 0, v[1]], [0, 1, v[2]], [0, 0, 1]]) @ r @ np.array([[1, 0, -v[1]], [0, 1, -v[2]], [0, 0, 1]])
            t = r
        elif name in ("skewX", "skewY") and v:
            t[0 if name == "skewX" else 1, 1 if name == "skewX" else 0] = math.tan(math.radians(v[0]))
        m = m @ t
    return m


def _cubic(p0, p1, p2, p3) -> list:
    n = max(4, int((math.dist(p0, p1) + math.dist(p1, p2) + math.dist(p2, p3)) / CURVE_STEP) + 1)
    t = np.linspace(0, 1, n)[1:, None]
    pts = (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3
    return [tuple(p) for p in pts]


def _svg_arc(p0, rx, ry, phi, large, sweep, p1) -> list:
    """SVG elliptical arc (endpoint form) as points after p0 (SVG spec, appendix B.2.4)."""
    if rx == 0 or ry == 0 or np.allclose(p0, p1):
        return [tuple(p1)]
    c, s = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (p0[0] - p1[0]) / 2, (p0[1] - p1[1]) / 2
    x1, y1 = c * dx + s * dy, -s * dx + c * dy
    rx, ry = abs(rx), abs(ry)
    lam = x1 ** 2 / rx ** 2 + y1 ** 2 / ry ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx ** 2 * ry ** 2 - rx ** 2 * y1 ** 2 - ry ** 2 * x1 ** 2
    k = math.sqrt(max(num, 0) / (rx ** 2 * y1 ** 2 + ry ** 2 * x1 ** 2)) * (-1 if large == sweep else 1)
    cx1, cy1 = k * rx * y1 / ry, -k * ry * x1 / rx
    cx, cy = c * cx1 - s * cy1 + (p0[0] + p1[0]) / 2, s * cx1 + c * cy1 + (p0[1] + p1[1]) / 2
    ang = lambda ux, uy: math.atan2(uy, ux)  # noqa: E731
    t0 = ang((x1 - cx1) / rx, (y1 - cy1) / ry)
    dt = ang((-x1 - cx1) / rx, (-y1 - cy1) / ry) - t0
    if sweep and dt < 0:
        dt += 2 * math.pi
    elif not sweep and dt > 0:
        dt -= 2 * math.pi
    n = max(4, int(abs(dt) * max(rx, ry) / CURVE_STEP) + 1)
    t = t0 + dt * np.linspace(0, 1, n)[1:]
    return [(cx + c * rx * math.cos(a) - s * ry * math.sin(a), cy + s * rx * math.cos(a) + c * ry * math.sin(a))
            for a in t]


def _path(d: str) -> list:
    """An SVG path's subpaths as point lists."""
    tokens = re.findall(rf"[MmLlHhVvCcSsQqTtAaZz]|{_NUM}", d or "")
    out, pts = [], []
    cur = start = np.zeros(2)
    last_ctrl, cmd, i = None, None, 0

    def nums(n):
        nonlocal i
        v = [float(t) for t in tokens[i:i + n]]
        i += n
        return v

    while i < len(tokens):
        if re.fullmatch(r"[A-Za-z]", tokens[i]):
            cmd = tokens[i]
            i += 1
        elif cmd is None:
            break
        rel = cmd.islower()
        base = cur if rel else np.zeros(2)
        c = cmd.upper()
        ctrl = None
        if c == "Z":
            pts.append(tuple(start))
            cur = start
            out.append(pts)
            pts = []
            cmd = None
            continue
        if c == "M":
            if len(pts) > 1:
                out.append(pts)
            cur = start = base + nums(2)
            pts = [tuple(cur)]
            cmd = "l" if rel else "L"
        elif c == "L":
            cur = base + nums(2)
            pts.append(tuple(cur))
        elif c == "H":
            cur = np.array([nums(1)[0] + (cur[0] if rel else 0), cur[1]])
            pts.append(tuple(cur))
        elif c == "V":
            cur = np.array([cur[0], nums(1)[0] + (cur[1] if rel else 0)])
            pts.append(tuple(cur))
        elif c in "CS":
            v = nums(6 if c == "C" else 4)
            p1 = base + v[0:2] if c == "C" else (2 * cur - last_ctrl if last_ctrl is not None and prev in "CS" else cur)
            p2, p3 = base + v[-4:-2], base + v[-2:]
            pts += _cubic(cur, np.asarray(p1), p2, p3)
            cur, ctrl = p3, p2
        elif c in "QT":
            v = nums(4 if c == "Q" else 2)
            q = base + v[0:2] if c == "Q" else (2 * cur - last_ctrl if last_ctrl is not None and prev in "QT" else cur)
            p3 = base + v[-2:]
            pts += _cubic(cur, cur + 2 / 3 * (q - cur), p3 + 2 / 3 * (q - p3), p3)
            cur, ctrl = p3, q
        elif c == "A":
            rx, ry, phi, large, sweep, x, y = nums(7)
            p3 = base + [x, y]
            pts += _svg_arc(cur, rx, ry, phi, int(large), int(sweep), p3)
            cur = p3
        prev, last_ctrl = c, ctrl
    if len(pts) > 1:
        out.append(pts)
    return out


def _read_svg(text: str):
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise DrawingError(f"not a readable SVG file ({exc})") from None
    tag = lambda e: e.tag.rsplit("}", 1)[-1]  # noqa: E731
    # user units to mm: from width/height and the viewBox, else 96 px per inch
    vb = [float(v) for v in re.findall(_NUM, root.get("viewBox", ""))]
    width = _length(root.get("width"))
    scale = width / vb[2] if len(vb) == 4 and vb[2] > 0 and width else 25.4 / 96
    unit = np.diag([scale, scale, 1.0])
    polylines, circles, skipped = [], [], set()

    def walk(e, m):
        m = m @ _transform(e.get("transform"))
        name = tag(e)
        a = lambda k: float(e.get(k) or 0)  # noqa: E731
        shapes = []
        if name in ("svg", "g", "a", "switch"):
            for child in e:
                walk(child, m)
            return
        if name == "line":
            shapes = [[(a("x1"), a("y1")), (a("x2"), a("y2"))]]
        elif name in ("polyline", "polygon"):
            v = [float(t) for t in re.findall(_NUM, e.get("points", ""))]
            p = list(zip(v[0::2], v[1::2]))
            shapes = [p + p[:1] if name == "polygon" else p]
        elif name == "rect":
            x, y, w, h = a("x"), a("y"), a("width"), a("height")
            shapes = [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]]
        elif name == "path":
            shapes = _path(e.get("d"))
        elif name in ("circle", "ellipse"):
            rx = a("r") if name == "circle" else a("rx")
            ry = a("r") if name == "circle" else a("ry")
            c = m @ [a("cx"), a("cy"), 1]
            sx, sy = math.hypot(m[0, 0], m[1, 0]), math.hypot(m[0, 1], m[1, 1])
            if abs(rx * sx - ry * sy) < 1e-6 * max(rx * sx, 1e-9):
                circles.append((c[0], -c[1], rx * sx))
            else:
                t = np.linspace(0, 2 * math.pi, max(16, int(2 * math.pi * max(rx, ry) / CURVE_STEP)))
                shapes = [list(zip(a("cx") + rx * np.cos(t), a("cy") + ry * np.sin(t)))]
        elif name not in ("defs", "title", "desc", "metadata", "style", "namedview"):
            skipped.add(name)
        for pts in shapes:
            p = np.c_[np.asarray(pts, float), np.ones(len(pts))] @ m.T
            polylines.append([(x, -y) for x, y in p[:, :2]])  # SVG is y down; drawings here are y up

    walk(root, unit)
    return polylines, circles, sorted(skipped)


def imported_note(ribs) -> str:
    """What the build makes of the imported design, for the log and the window."""
    lines, discs, dropped = place(ribs)
    w, d = size(ribs.drawing_lines, ribs.drawing_discs)
    s = ribs.drawing_scale
    text = (f"imported rib design {ribs.drawing_file or ''} at {s:g}x: {w * s:.0f} mm along the span, "
            f"{d * s:.0f} mm along the chord, {len(lines)} straight rib piece{'s' * (len(lines) != 1)} and {len(discs)} "
            f"full-depth disc{'s' * (len(discs) != 1)}").replace("design  at", "design at")
    if dropped:
        text += (f"; {dropped} piece{'s' * (dropped != 1)} left out: more than {MAX_RIB_ANGLE:g} degrees from "
                 "the span, along the chord, where vase mode can't print ribs")
    return text
