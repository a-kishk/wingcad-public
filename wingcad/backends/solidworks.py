"""SolidWorks backend: builds a wing piece as a native SolidWorks part (SLDPRT) with a feature tree,
following the design guide's recipe. Windows only, through SolidWorks' COM API (pywin32); `wingcad build
--sldprt` and the window's "STL and SolidWorks" output use it, tools/sw_build.py runs it on its own.

It replays the piece's recipe (wingcad.recipe, the same tree the STEP backend builds) as SolidWorks
features, so the part has a feature tree to edit. Every loft and cylinder is made once, in the wing base
part (build_base: the guide's 1.1 wing before it is cut up), which each piece inserts, linked:
  body       the wing loft through the piece's stations (guide 1.1)
  per zone   the rib lattice as one extrude of its 2D outline (1.3), combined with the poked wing copy
             cut to rib height outside the full-depth zones and clear of the holes (1.3, 1.4), split at
             the camber line (1.5: it and a copy of it kept to the upper and lower side lofts, which
             leave the 0.05 mm gap between them), then combined (Common) with the rib lattice. The
             plug is part of the zone above it. The guide's thickened cut of a lofted surface does the
             split by hand, but its Combine Subtract fails on some wings (NACA 2412 at 0.05 mm).
  holes      spar holes and slits, one cutter each through the piece, cut from the body (1.4)
  ribs       the rib bodies subtracted last (1.5, Combine Subtract)
Each step's features go in a folder of their own in the feature tree. The Top-plane outlines (rib
lattice, full-depth zones) come in as DXF imports, one call each; each loft gets sketches of its own.
SolidWorks works in metres: wingcad's mm are converted on the way in.

Thin-extruding the rib lines directly (the guide's way by hand) fails whenever three lines share an
end point, which a rib lattice has wherever two rib groups meet; the closed outline of the lattice
extrudes in one feature instead.
"""
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import numpy as np
import pythoncom
import win32com.client
from win32com.client import VARIANT

from ..csg import Cylinder, Difference, Intersection, Loft, Piece, RibBody, Union
from .sections import (CORNER_ANGLE, RUN_POINTS, STEP_POINTS, _corner_runs, _corners, _cutters, _leaves,
                       _simple_rings, _spline_ring, base_bodies, planform)

M = 1e-3  # mm -> m
NOTHING = None  # an empty dispatch argument (early-bound calls type it themselves)
INTERSECT, CUT, ADD = 15901, 15902, 15903  # swBodyOperationType_e
PRISM = 400.0  # mm: how far the rib lattice and full-depth prisms reach either side of the Top plane


def doubles(values):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(v) for v in values])


def dispatches(objs):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(objs))


def call(obj, name, *args):
    """Call a SolidWorks method: pywin32's late binding takes those without arguments for properties
    (early-bound objects know their methods)."""
    if hasattr(obj, "_FlagAsMethod"):
        obj._FlagAsMethod(name)
    return getattr(obj, name)(*args)


class Builder:
    def __init__(self, app, part, verbose=False):
        self.app, self.part, self.verbose = app, part, verbose
        sw = _early_bound()  # the managers take nearly every call: early bound, they skip the name lookups
        self.fm = sw.IFeatureManager(part.FeatureManager._oleobj_)
        self.sm = sw.ISketchManager(part.SketchManager._oleobj_)
        self.ext = sw.IModelDocExtension(part.Extension._oleobj_)
        self.mu = call(app, "GetMathUtility")
        self.planes = {0.0: "Front Plane"}
        self.sketches = {}  # (kind, key) -> sketch name, so a sketch is drawn once and shared
        self.t0 = time.time()
        self.times = []
        self.sketch_time, self.sketch_count, self.import_time = 0.0, 0, 0.0  # drawn sketches, DXF imports
        self.top = None
        self.stock, self.leaf_index = None, {}  # from the base part: leaf index -> body; id(node) -> index
        self.tmp = Path(tempfile.mkdtemp(prefix="sw_build_"))

    def log(self, what):
        if self.verbose:
            print(f"    {what} ({time.time() - self.t0:.0f} s)", flush=True)

    def step(self, what, t):
        """Log one feature's time (verbose), and keep the slowest for the summary."""
        dt = time.time() - t
        self.times.append((dt, what))
        if self.verbose:
            print(f"      {what}: {dt:.1f} s", flush=True)

    # ---- selection and bodies --------------------------------------------------------------
    def select(self, name, kind, append=False, mark=0):
        return self.ext.SelectByID2(name, kind, 0, 0, 0, append, mark, NOTHING, 0)

    def bodies(self):
        got = self.part.GetBodies2(0, True)  # swSolidBody, visible only (combined tools are gone)
        return list(got) if got else []

    def new_body(self, make, what, many=False):
        """Run `make` (one feature, no merge) and return the single body it added (all of them if `many`)."""
        before = {b.Name for b in self.bodies()}
        self.part.ClearSelection2(True)
        t = time.time()
        feat = make()
        self.step(what, t)
        made = [b for b in self.bodies() if b.Name not in before]
        if feat is None or not made or (len(made) != 1 and not many):
            raise RuntimeError(f"{what}: SolidWorks made {len(made)} bodies (feature {'none' if feat is None else 'ok'})")
        return made if many else made[0]

    def combine(self, op, main, tools, what):
        """Combine `tools` into `main`: the bodies that come out (a cut or a common can split it)."""
        if not tools:
            return [main]
        others = {b.Name for b in self.bodies()} - {main.Name} - {t.Name for t in tools}
        self.part.ClearSelection2(True)
        t = time.time()
        if op == CUT:
            feat = self.fm.InsertCombineFeature(op, main, dispatches(tools))
        else:  # add and common take no main body: every body goes in the array
            feat = self.fm.InsertCombineFeature(op, NOTHING, dispatches([main, *tools]))
        self.step(what, t)
        if feat is None:
            raise RuntimeError(f"{what}: Combine failed")
        out = [b for b in self.bodies() if b.Name not in others]
        if not out:
            raise RuntimeError(f"{what}: Combine left nothing")
        return out

    def one(self, bodies, what):
        if len(bodies) != 1:
            raise RuntimeError(f"{what}: {len(bodies)} bodies where one was expected")
        return bodies[0]

    # ---- sketches ------------------------------------------------------------------------------
    def plane(self, z):
        z = round(float(z), 6)
        if z not in self.planes:
            self.part.ClearSelection2(True)
            self.select("Front Plane", "PLANE")
            plane = self.fm.InsertRefPlane(8, abs(z) * M, 0, 0, 0, 0)  # 8: offset distance
            if plane is None:
                raise RuntimeError(f"no plane at z={z}")
            if z < 0:
                raise RuntimeError("planes behind the root face are not needed")
            self.planes[z] = plane.Name
        return self.planes[z]

    def _sketch(self, plane, draw):
        t = time.time()
        self.part.ClearSelection2(True)
        self.select(plane, "PLANE")
        self.sm.AddToDB = True  # no snapping or inferencing while drawing (a DXF import turns it back off)
        self.sm.DisplayWhenAdded = False
        self.sm.InsertSketch(True)
        draw(self._to2d(call(self.part, "GetActiveSketch2").ModelToSketchTransform))
        self.sm.InsertSketch(False)  # out of the sketch without a rebuild: the feature that takes it rebuilds
        self.sketch_time += time.time() - t
        self.sketch_count += 1
        return self.part.FeatureByPositionReverse(0).Name

    def _to2d(self, xform):
        """Model (mm) -> sketch (m) from the transform's matrix, in numpy: one COM call per sketch, not two
        per point. The first point is checked against SolidWorks' own MultiplyTransform."""
        a = np.asarray(xform.ArrayData)
        rot, shift, scale = a[:9].reshape(3, 3), a[9:12], a[12]
        checked = []

        def to2d(x, y, z):
            got = (np.array([x, y, z], float) * M @ rot) * scale + shift
            if not checked:
                p = call(call(self.mu, "CreatePoint", doubles((x * M, y * M, z * M))), "MultiplyTransform", xform)
                if not np.allclose(got, p.ArrayData[:3], atol=1e-9):
                    raise RuntimeError(f"sketch transform: {got} here, {p.ArrayData[:3]} in SolidWorks")
                if abs(got[2]) > 1e-7:  # the sketch went on another plane than the one selected
                    raise RuntimeError(f"sketch point {np.round(got * 1e3, 3)} mm is off the sketch plane")
                checked.append(True)
            return got[:2]
        return to2d

    def _line(self, a, b):
        self.sm.CreateLine(a[0], a[1], 0, b[0], b[1], 0)

    def _spline(self, pts):
        self.sm.CreateSpline2(doubles([c for p in pts for c in (p[0], p[1], 0.0)]), False)

    def section(self, z, runs):
        """A closed section at span station z from runs of (x, y) points: two-point runs are lines,
        longer ones splines through every point."""
        def draw(to2d):
            for run in runs:
                pts = [to2d(x, y, z) for x, y in run]
                self._line(*pts) if len(pts) == 2 else self._spline(pts)
        return self._sketch(self.plane(z), draw)

    def planform_sketch(self, key, shape):
        """Closed (X, Z) outlines on the Top plane (its holes too), imported once per key."""
        if key not in self.sketches:
            lines = []
            for poly in getattr(shape, "geoms", [shape]):
                if poly.area < 1e-9:
                    continue
                poly = poly.simplify(1e-4)
                for ring in [poly.exterior, *poly.interiors]:
                    pts = np.asarray(ring.coords)
                    lines += zip(pts, pts[1:])
            self.sketches[key] = self.import_sketch("Top Plane", lines)
        return self.sketches[key]

    def import_sketch(self, plane, lines):
        """A sketch of (x, z) model-mm lines on the Top plane, imported from a DXF in one call: drawing
        thousands of lines one COM call at a time takes minutes."""
        to2d = self._top_to2d()
        path = self.tmp / f"sketch{len(self.sketches)}.dxf"
        tags = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009", "9", "$INSUNITS", "70", "4",
                "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
        for a, b in lines:  # R12 LINE entities in sketch mm
            (x0, y0), (x1, y1) = (to2d(p[0], 0.0, p[1]) / M for p in (a, b))
            tags += ["0", "LINE", "8", "0", "10", f"{x0:.6f}", "20", f"{y0:.6f}", "30", "0.0",
                     "11", f"{x1:.6f}", "21", f"{y1:.6f}", "31", "0.0"]
        path.write_text("\n".join(tags + ["0", "ENDSEC", "0", "EOF", ""]))
        t = time.time()
        self.part.ClearSelection2(True)
        self.select(plane, "PLANE")
        data = self.app.GetImportFileData(str(path))
        for dispid, value in ((1, 4), (2, 0)):  # ImportMethod: into this part; LengthUnit: mm
            data._oleobj_.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, "", value)
        data.SetPosition("", 2, 0.0, 0.0)  # keep the DXF origin at the sketch origin, not centred
        feat = self.fm.InsertDwgOrDxfFile2(str(path), data)
        self.import_time += time.time() - t
        if feat is None:
            raise RuntimeError(f"DXF import of {path.name} failed")
        return feat.Name

    def _top_to2d(self):
        """The Top plane's model -> sketch mapping, read once from an empty sketch."""
        if self.top is None:
            self.part.ClearSelection2(True)
            self.select("Top Plane", "PLANE")
            self.sm.InsertSketch(True)
            self.top = self._to2d(call(self.part, "GetActiveSketch2").ModelToSketchTransform)
            self.sm.InsertSketch(True)
            last = self.part.FeatureByPositionReverse(0)
            if (call(last, "GetTypeName2") == "ProfileFeature"
                    and not call(call(last, "GetSpecificFeature2"), "GetSketchSegments")):
                self.select(last.Name, "SKETCH")
                self.part.EditDelete()  # the empty sketch was only for its transform
        return self.top

    # ---- bodies from recipe nodes -----------------------------------------------------------------
    def loft_sections(self, node: Loft):
        """One sketch per station, as the STEP backend shapes its sections: polygons for slits, exact
        corners for the camber-split sides, splines otherwise. Drawn again for every loft: a loft cannot
        reuse sketches another loft has taken."""
        simple = _simple_rings(node)
        if simple is not None:
            runs = [[(r[i], r[(i + 1) % len(r)]) for i in range(len(r))] for r in simple]
        elif node.corners:
            sections = [_corners(poly) for _, poly in node.stations]
            k = min(int((turn > CORNER_ANGLE).sum()) for _, turn in sections)
            if k < 2:
                raise RuntimeError(f"'{node.name}': fewer than two corners")
            runs = [[_run_points(r) for r in _corner_runs(c, t, k)] for c, t in sections]
        else:
            n = min(node.points or STEP_POINTS, STEP_POINTS)
            runs = []
            for _, poly in node.stations:
                ring = _spline_ring(poly, n)
                runs.append([np.vstack([ring, ring[:1]])])  # ring[0] is the TE: a closed spline, sharp there
        return [self.section(z, r) for (z, _), r in zip(node.stations, runs)]

    def take(self, node):
        """A loft or cylinder the base part made: the inserted body (each is used once)."""
        try:
            return self.stock.pop(self.leaf_index[id(node)])
        except KeyError:
            raise RuntimeError(f"'{node.name}' is not in the base part (or taken twice): build the base part again")

    def loft(self, node: Loft):
        if self.stock is not None:
            return self.take(node)
        body = self._loft(node)
        if body.Check3.Count and not node.corners and _simple_rings(node) is None:
            # a spline loft can come out faulty, depending on what the part holds already (new_wing piece 1:
            # the next Combine fails): once more through fewer points
            self.delete([body], f"faulty loft '{node.name}'")
            body = self._loft(replace(node, points=min(node.points or STEP_POINTS, STEP_POINTS) * 4 // 5))
        return body

    def _loft(self, node: Loft):
        names = self.loft_sections(node)

        def make():
            for i, s in enumerate(names):
                self.select(s, "SKETCH", append=i > 0, mark=1)
            return self.fm.InsertProtrusionBlend2(False, True, False, 1, 0, 0, 1, 1, True, True, False, 0, 0, 0,
                                                  False, True, True, 0)
        return self.new_body(make, f"loft '{node.name}'")

    def extrude_planform(self, key, shape, what, many=False):
        sketch = self.planform_sketch(key, shape)

        def make():
            self.select(sketch, "SKETCH")
            return self.fm.FeatureExtrusion2(True, False, False, 6, 0, 2 * PRISM * M, 0,  # mid plane
                                             False, False, False, False, 0, 0, False, False, False, False,
                                             False, False, True, 0, 0, False)
        made = self.new_body(make, what, many)
        box = np.array([call(b, "GetBodyBox") for b in (made if many else [made])]) / M
        got = (box[:, 0].min(), box[:, 2].min(), box[:, 3].max(), box[:, 5].max())
        if not np.allclose(got, shape.bounds, atol=0.05):  # the DXF came in turned or scaled
            raise RuntimeError(f"{what}: extruded over {np.round(got, 2)}, planform is {np.round(shape.bounds, 2)}")
        return made

    def cylinder(self, node: Cylinder):
        if self.stock is not None:
            return self.take(node)
        (x0, y0, z0), (x1, y1, z1) = node.p0, node.p1
        if not np.allclose((x0, y0), (x1, y1)):
            raise RuntimeError(f"'{node.name}': tilted cylinders (dihedral) are not built yet")
        zc = (z0 + z1) / 2
        key = ("circle", x0, y0, round(node.radius, 6), round(zc, 6))
        if key not in self.sketches:
            def draw(to2d):
                c = to2d(x0, y0, zc)
                self.sm.CreateCircleByRadius(c[0], c[1], 0, node.radius * M)
            self.sketches[key] = self._sketch(self.plane(zc), draw)

        def make():
            self.select(self.sketches[key], "SKETCH")
            return self.fm.FeatureExtrusion2(True, False, False, 6, 0, abs(z1 - z0) * M, 0,  # mid plane
                                             False, False, False, False, 0, 0, False, False, False, False,
                                             False, False, True, 0, 0, False)
        return self.new_body(make, f"cylinder '{node.name}'")

    def solid(self, node):
        """A fresh body for a plain node (each call builds it again: combines use their tools up)."""
        if isinstance(node, Loft):
            return self.loft(node)
        if isinstance(node, Cylinder):
            return self.cylinder(node)
        if isinstance(node, Union):
            bodies = [self.solid(c) for c in node.children]
            return self.one(self.combine(ADD, bodies[0], bodies[1:], f"union '{node.name}'"), node.name)
        if isinstance(node, Intersection):
            bodies = [self.solid(c) for c in node.children]
            return self.one(self.combine(INTERSECT, bodies[0], bodies[1:], f"intersection '{node.name}'"), node.name)
        if isinstance(node, Difference):
            base = self.solid(node.base)
            return self.one(self.combine(CUT, base, [self.solid(c) for c in node.cutters], f"difference '{node.name}'"),
                            node.name)
        raise RuntimeError(f"no SolidWorks build for {type(node).__name__} '{getattr(node, 'name', '')}'")

    def rib_body(self, node: RibBody):
        """Guide 1.3-1.5 for one zone: the rib bodies, either side of the camber split."""
        lattice_shape = planform(node.ribs)
        full = None
        if node.full_depth:
            full = planform(Union(node.full_depth))
            for c in node.columns:
                full = full.difference(planform(c))
            # 1 um in: SolidWorks' Combine fails where a pillar only touches the zone's end face
            full = full.buffer(-1e-3, join_style=2)
        # (lattice & wing) - hollow - rings, cut in the order that keeps one body until the last step: the
        # wing's skin band first, then the lattice into it (the ribs come out as several bodies)
        hollow = [self.solid(node.inner)]
        if full is not None:  # a pillar band across the zone splits the hollow
            hollow = self.combine(CUT, hollow[0], self.extrude_planform(("full", id(node)), full,
                                                                        f"{node.name}: full depth", many=True),
                                  f"{node.name}: rib height outside the full-depth zones")
        bands = self.combine(CUT, self.solid(node.wing), hollow + [self.solid(c) for c in node.clear],
                             f"{node.name}: rib height")
        # guide 1.5, the camber split: each band and a copy of it kept to the upper and lower side lofts (the
        # 0.05 mm gap lies between them), then the lattice into each half
        out = []
        ups, lows = self.many(node.upper, len(bands)), self.many(node.lower, len(bands))
        for band, up, low in zip(bands, ups, lows):
            copy = self.new_body(lambda: self.copy_body(band), f"{node.name}: copy of the band")
            halves = (self.combine(INTERSECT, band, [up], f"{node.name}: upper half")
                      + self.combine(INTERSECT, copy, [low], f"{node.name}: lower half"))
            for half in halves:
                # the lattice can come in pieces (a short zone such as the plug cuts the diagonals apart): a
                # Common takes one, so the half is copied for each piece it meets, and dropped if it meets none
                pieces = self.extrude_planform(("ribs", id(node)), lattice_shape, f"{node.name}: lattice", many=True)
                hit = [x for x in pieces if self.meets(x, half)]
                spare = [x for x in pieces if x.Name not in {h.Name for h in hit}] + ([] if hit else [half])
                if spare:
                    self.delete(spare, f"{node.name}: lattice pieces off the band")
                targets = [half] + [self.new_body(lambda: self.copy_body(half), f"{node.name}: copy of the half")
                                    for _ in hit[1:]]
                for x, target in zip(hit, targets):
                    out += self.combine(INTERSECT, x, [target], f"{node.name}: lattice in the half")
        self.log(f"{node.name}: {len(out)} rib bodies")
        return out

    def features(self) -> list:
        """The part's top-level features, in tree order."""
        out, f = [], call(self.part, "FirstFeature")
        while f is not None:
            out.append(f)
            f = call(f, "GetNextFeature")
        return out

    def folders(self, steps):
        """Each step's features in a folder of its own (steps: (title, features before it))."""
        feats = self.features()
        ends = [n for _, n in steps[1:]] + [len(feats)]
        for (title, start), end in zip(steps, ends):
            if end <= start:
                continue
            self.part.ClearSelection2(True)
            for f in feats[start:end]:
                f.Select2(True, 0)
            folder = self.fm.InsertFeatureTreeFolder2(2)  # swFeatureTreeFolder_Containing
            if folder is not None:
                folder.Name = title

    def meets(self, a, b) -> bool:
        """Whether two bodies overlap, from a Common of temporary copies (no feature)."""
        got, _ = call(a, "Copy").Operations2(INTERSECT, call(b, "Copy"), 0)
        return bool(got)

    def mirror(self):
        """The right wing half: every body mirrored about the Right Plane (x = 0, wingcad's X runs towards the TE),
        then the built bodies (the left half) deleted, so the part holds the mirror image alone."""
        bodies = self.bodies()
        names = {x.Name for x in bodies}
        self.part.ClearSelection2(True)
        if not self.select("Right Plane", "PLANE", mark=2):
            raise RuntimeError("right half: no Right Plane to mirror about (a part template with other plane names?)")
        for x in bodies:
            self.select(x.Name, "SOLIDBODY", append=True, mark=256)
        t = time.time()
        feat = self.fm.InsertMirrorFeature2(True, False, False, False, 0)  # bodies, not merged
        self.step("mirror: right wing half", t)
        made = [x for x in self.bodies() if x.Name not in names]
        if feat is None or len(made) != len(bodies):
            raise RuntimeError(f"right half: the Mirror made {len(made)} bodies from {len(bodies)}")
        self.delete(bodies, "the left half's bodies")
        self.log("mirrored: right wing half")

    def delete(self, bodies, what):
        self.part.ClearSelection2(True)
        for i, x in enumerate(bodies):
            self.select(x.Name, "SOLIDBODY", append=i > 0)
        if self.fm.InsertDeleteBody2(False) is None:
            raise RuntimeError(f"{what}: could not delete {len(bodies)} bodies")

    def insert_base(self, base: Path, piece: Piece, cutters: list):
        """Insert the base part (linked) and keep only this piece's bodies of it."""
        base = Path(base).resolve()  # SolidWorks can't find a relative path (`--out out`)
        if call(self.part, "InsertPart3", str(base), 1 | 0x40000, "") is None:  # solids, no zoom
            raise RuntimeError(f"could not insert the base part {base}")
        prefix = f"<{base.stem}>-<{piece.name} "
        others = [x for x in self.bodies() if not x.Name.startswith(prefix)]
        if others:
            self.delete(others, "other pieces' base bodies")
        mine = {int(x.Name[len(prefix):-1]): x for x in self.bodies() if x.Name.startswith(prefix)}
        leaves = _leaves(piece, cutters)
        if sorted(mine) != list(range(len(leaves))):
            raise RuntimeError(f"the base part {base.name} has {len(mine)} bodies for {piece.name}, the build takes "
                               f"{len(leaves)}: build the base part again")
        self.stock, self.leaf_index = mine, {id(n): i for i, n in enumerate(leaves)}

    def many(self, node, n: int) -> list:
        """n bodies of one node: made (or taken from the base part) once, then copied."""
        first = self.solid(node)
        return [first] + [self.new_body(lambda: self.copy_body(first), f"copy of '{node.name}'") for _ in range(n - 1)]

    def copy_body(self, body):
        self.select(body.Name, "SOLIDBODY", mark=1)
        return self.fm.InsertMoveCopyBody2(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, True, 1)


def _run_points(run):
    """A corner-to-corner run as _run_edge shapes it: a straight line by its ends, else RUN_POINTS points."""
    from shapely.geometry import LineString
    line = LineString(run)
    if len(run) == 2 or line.length - np.linalg.norm(run[-1] - run[0]) < 1e-6:
        return [tuple(run[0]), tuple(run[-1])]
    return [line.interpolate(line.length * k / (RUN_POINTS - 1)).coords[0] for k in range(RUN_POINTS)]


def _early_bound():
    """pywin32's wrappers for the newest registered SolidWorks type library: calls skip the name lookups."""
    import winreg
    guid = "{83A33D31-27C5-11CE-BFD4-00400513BB57}"  # SldWorks type library
    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"TypeLib\{guid}") as key:
        versions = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    major, minor = max(tuple(int(v, 16) for v in ver.split(".")) for ver in versions)
    return win32com.client.gencache.EnsureModule(guid, 0, major, minor)




def app_of(pid: int, timeout: float = 0.0):
    """The SolidWorks session running as process `pid`, or None if it hasn't registered (within `timeout`
    seconds). A SolidWorks session started as a program (by hand, start_session, main_app) puts itself in
    Windows' running object table as "SolidWorks_PID_<pid>" once it has started; one COM started
    (Dispatch with none open) never does. Dispatch("SldWorks.Application") only ever reaches one."""
    name = f"SolidWorks_PID_{pid}"
    end = time.time() + timeout
    while True:
        rot = pythoncom.GetRunningObjectTable()
        ctx = pythoncom.CreateBindCtx(0)
        found = rot.EnumRunning()
        while True:
            got = found.Next(1)
            if not got:
                break
            try:
                if got[0].GetDisplayName(ctx, None).lstrip("!") == name:
                    obj = rot.GetObject(got[0]).QueryInterface(pythoncom.IID_IDispatch)
                    return win32com.client.Dispatch(obj)
            except pythoncom.com_error:  # another program's entry, gone meanwhile
                continue
        if time.time() >= end:
            return None
        time.sleep(1)


def main_app(timeout: float = 180.0):
    """The SolidWorks session builds use and its process id: the one open, else one started here as a program,
    as if by hand, so the build's worker processes reach it too (app_of). Dispatch would start it as a COM
    server, which never registers in the running object table."""
    import subprocess
    if not _running():
        proc = subprocess.Popen([str(_exe())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)  # it stays open after the build: none of its handles
        app = app_of(proc.pid, timeout)
        if app is None:
            raise RuntimeError(f"SolidWorks (process {proc.pid}) didn't start within {timeout:g} s")
        dismiss_dialogs(proc.pid)
        return app, proc.pid
    app = win32com.client.Dispatch("SldWorks.Application")
    return app, int(call(app, "GetProcessID"))


def _running() -> bool:
    """Some SolidWorks session runs on this machine."""
    import subprocess
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/NH", "/FO", "CSV"],
                         capture_output=True, text=True).stdout
    return "sldworks.exe" in out.lower()


def _exe() -> Path:
    """SLDWORKS.exe of the install Dispatch starts (its COM registration, without quotes and switches)."""
    import winreg
    clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, r"SldWorks.Application\CLSID")
    cmd = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32")
    return Path(cmd[:cmd.lower().index(".exe") + 4].strip().strip('"'))


def start_session(app):
    """Start one more SolidWorks session (a process of its own, from the install `app` runs from); app_of
    reaches it once it is up. Several sessions build several parts at once: SolidWorks makes one feature
    at a time, on one core."""
    import subprocess
    exe = Path(call(app, "GetExecutablePath"))
    if exe.is_dir() or exe.suffix.lower() != ".exe":
        exe = exe / "SLDWORKS.exe"
    return subprocess.Popen([str(exe)])


def _alive(pid: int, wait: float = 0.0) -> bool:
    """Process `pid` still runs (after waiting up to `wait` seconds for it to end)."""
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return False
    try:
        return k32.WaitForSingleObject(h, int(wait * 1000)) != 0  # 0: it ended
    finally:
        k32.CloseHandle(h)


def end_session(pid: int):
    """Close a session start_session started: SolidWorks quits (every part in it is saved and closed by
    then), and is stopped if it hasn't within half a minute."""
    if not _alive(pid):
        return
    try:
        app = app_of(pid)
        if app is not None:
            app.ExitApp()
    except pythoncom.com_error:
        app = None
    if app is None or _alive(pid, 30):
        kill_session(pid)


def kill_session(pid: int):
    import subprocess
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)


_JOB = None  # the Windows job object this build process is in (end_with_build)


def end_with_build() -> bool:
    """Put this build process in a Windows job object that ends every process in it when the build process
    ends, however it ends (Task Manager too): the SolidWorks sessions it starts from now on, and the worker
    processes, are in it as its children. SolidWorks you started yourself isn't (it never is a child of the
    build). False if Windows refused (the build then relies on the workers stopping their sessions)."""
    global _JOB
    if _JOB is not None:
        return True
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t),
                    ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                    ("peak_job", ctypes.c_size_t)]
    k32 = ctypes.windll.kernel32
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)  # its handle isn't inherited: it closes when this process ends
    if not job:
        return False
    info = Extended()
    info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # extended limits
            and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())):
        k32.CloseHandle(job)
        return False
    _JOB = job
    return True


def dismiss_dialogs(pid: int) -> int:
    """Close the message boxes a SolidWorks session started for the build shows on its own, such as "A journal
    file could not be created ... Another session of SOLIDWORKS may already be running" (every session after
    the first). The number closed."""
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and u32.IsWindowVisible(hwnd):
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(hwnd, cls, 64)
            if cls.value == "#32770":  # a dialog box
                found.append(hwnd)
        return True
    u32.EnumWindows(each, 0)
    for hwnd in found:
        u32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: a message box takes it as its OK
    return len(found)


def new_part(app=None):
    """Reach SolidWorks (starting it if it isn't open, unless `app` is the session to use) and open a new
    part from the default template."""
    if app is None:
        app = win32com.client.Dispatch("SldWorks.Application")
    app.Visible = True
    part = app.NewDocument(app.GetUserPreferenceStringValue(8), 0, 0, 0)  # 8: default part template
    if part is None:
        raise RuntimeError("SolidWorks opened no new part: check the default part template "
                           "(Tools > Options > System Options > Default Templates)")
    return app, part


def build_base(pieces: list, path, verbose=False, app=None) -> Path:
    """The wing base part (guide 1.1, the wing before it is cut up): every loft and cylinder of every piece,
    each body named '<piece> <n>', a folder per piece. The pieces start from it (build(..., base=path)),
    linked, so they have no lofts, section sketches or planes of their own. `app` is the SolidWorks session
    to build in, else the one Dispatch reaches."""
    path = Path(path).resolve()
    if app is None:
        app = win32com.client.Dispatch("SldWorks.Application")
    _close(app, path)
    app, part = new_part(app)
    b = Builder(app, part, verbose)
    t, steps = time.time(), []
    with _quiet(app, part, b):
        for name, leaves in base_bodies(pieces):
            steps.append((name, len(b.features())))
            for i, leaf in enumerate(leaves):
                body = b.loft(leaf) if isinstance(leaf, Loft) else b.cylinder(leaf)
                body.Name = f"{name} {i}"
            b.log(f"{name}: base bodies made")
        b.folders(steps)
    print(f"  base part: {len(b.bodies())} bodies in {time.time() - t:.0f} s")
    _save(app, part, path)
    app.CloseDoc(call(part, "GetTitle"))
    return path


VIEW_ANIMATION = 38  # swViewAnimationSpeed, a user preference: seconds a view takes to turn (0.5 as installed)
ANIMATION_NOTE = Path(tempfile.gettempdir()) / "wingcad-sw-view-animation.txt"


@contextmanager
def still_views(app, own=False):
    """SolidWorks' view animation off for a while, then back at the user's speed. Entering a sketch waits for
    the view to turn to the sketch plane: 65 of the 106 s the MK3 base part took, and some of every piece.
    The speed is a setting of the user's and SolidWorks keeps it, so it is noted in a file while it is off:
    after a build that was killed, the next one finds the note and still puts the user's speed back. Whoever
    made the note removes it, and so does the build that started the sessions (`own`), last of all."""
    try:
        noted = float(ANIMATION_NOTE.read_text())
    except (OSError, ValueError):
        noted = None
    speed = float(app.GetUserPreferenceDoubleValue(VIEW_ANIMATION))
    if speed == 0 and noted is not None:  # left off by a build that was killed
        speed = noted
    elif speed != noted:
        try:
            ANIMATION_NOTE.write_text(repr(speed))
        except OSError:  # no note: a killed build then leaves the views still, nothing worse
            pass
    app.SetUserPreferenceDoubleValue(VIEW_ANIMATION, 0.0)
    try:
        yield
    finally:
        app.SetUserPreferenceDoubleValue(VIEW_ANIMATION, speed)
        if own or noted is None:
            try:
                ANIMATION_NOTE.unlink()
            except OSError:
                pass


@contextmanager
def _quiet(app, part, b: Builder):
    """No graphics, tree redraw, view animation or interactive bookkeeping between the API calls of a build."""
    view = part.ActiveView
    if view is not None:
        view.EnableGraphicsUpdate = False
    app.CommandInProgress = True
    b.fm.EnableFeatureTree = b.fm.EnableFeatureTreeWindow = False
    try:
        with still_views(app):
            yield
    finally:
        b.fm.EnableFeatureTree = b.fm.EnableFeatureTreeWindow = True
        app.CommandInProgress = False
        shutil.rmtree(b.tmp, ignore_errors=True)
        if view is not None:
            view.EnableGraphicsUpdate = True


SLIVER = 1e-4  # a body under this share of the largest one's volume is too small to see


def _box_mm3(body) -> float:
    box = np.array(call(body, "GetBodyBox")) / M
    return float(np.prod(box[3:] - box[:3]))


def _slivers(boxes: list, volume) -> list:
    """(index, mm3, measured) for the bodies under SLIVER of the largest body's volume. `boxes` are the
    bodies' bounding boxes in mm3 and `volume(i)` reads a body's own volume, which takes SolidWorks a second or
    more (4-5 s for a sliver; 6 s of MK3 piece 2). A body never holds more than its box, so one whose box is
    under the limit set by the body with the largest box is a sliver without being measured: its mm3 is
    then the box, an upper bound. The bodies found are the same as with every volume read.
    Every body that stays is still measured, a lone one too: reading the mass properties is not a pure read
    in SolidWorks (without it MK3 piece 3 was saved 9e-8 larger in volume)."""
    if not boxes:
        return []
    big = max(range(len(boxes)), key=boxes.__getitem__)
    vols = {big: volume(big)}
    for i, box in enumerate(boxes):
        if i != big and box >= SLIVER * vols[big]:
            vols[i] = volume(i)
    top = max(vols.values())
    return [(i, vols.get(i, box), i in vols) for i, box in enumerate(boxes) if vols.get(i, box) < SLIVER * top]


def build(app, part, piece: Piece, verbose=False, tick=None, base=None) -> Builder:
    """Replay the piece's recipe into `part`: the body, its holes and slits cut first, the rib bodies
    last. `base` is the wing base part (build_base) to start from: its lofts and cylinders are inserted
    instead of made here. `tick(done, total)` follows the cutters. Returns the builder: b.bodies() is
    what is left."""
    b = Builder(app, part, verbose)
    done = 0
    t = time.time()
    steps = []  # (folder title, features before it)

    def step(title):
        steps.append((title, len(b.features())))
    with _quiet(app, part, b):
        cutters = _cutters(piece)
        if base is not None:
            step("Wing base")
            b.insert_base(Path(base), piece, cutters)
        step("Wing body")
        body = b.solid(piece.body)
        b.log("body")
        holes, ribs = [], []
        total = len(cutters) + 2
        for c in cutters:
            done += 1
            if tick:
                tick(done, total)
            if isinstance(c, RibBody):
                step(f"Ribs {c.name.removeprefix('ribs ')} mm")
                ribs += b.rib_body(c)
            else:
                if not holes:
                    step("Holes, slits and cut-outs")
                holes.append(b.solid(c))
                b.log(f"cutter '{c.name}'")
        body = b.one(b.combine(CUT, body, holes, "holes and slits"), "body after the holes")
        b.log(f"cut {len(holes)} holes and slits")
        if tick:
            tick(total - 1, total)
        step("Ribs subtracted")
        left = b.combine(CUT, body, ribs, "rib bodies")
        b.log(f"cut {len(ribs)} rib bodies: {len(left)} bodies left")
        crumbs = _slivers([_box_mm3(x) for x in left], lambda i: left[i].GetMassProperties(1.0)[3] / M ** 3)
        if crumbs:  # guide 1.5: bodies too small to see (slivers where ribs meet a cut-out) are deleted
            sizes = ", ".join(f"{mm3:.2f}" if measured else f"under {mm3:.2f}" for _, mm3, measured in crumbs)
            b.delete([left[i] for i, _, _ in crumbs], "slivers")
            print(f"  deleted {len(crumbs)} slivers: {sizes} mm3")
        b.folders(steps)
        if tick:
            tick(total, total)
    left = b.bodies()
    feats = sum(dt for dt, _ in b.times)
    print(f"  time: {feats:.0f} s in {len(b.times)} features, {b.sketch_time:.0f} s in {b.sketch_count} sketches, "
          f"{b.import_time:.0f} s in DXF imports, "
          f"{time.time() - t - feats - b.sketch_time - b.import_time:.0f} s other")
    print("  slowest:", ", ".join(f"{w} {dt:.0f} s" for dt, w in sorted(b.times, reverse=True)[:5]))
    print(f"  built in {time.time() - t:.0f} s: {len(left)} bodies left ({', '.join(x.Name for x in left)})")
    return b


def _close(app, path: Path):
    """Close any part SolidWorks has open under `path`'s file name: it won't save over an open file, nor
    open two parts of the same name from different folders. One from another folder with unsaved changes
    is left alone (an error says which). CloseDoc doesn't always take at once, so it is checked again."""
    for _ in range(10):
        docs = [d for d in (call(app, "GetDocuments") or ())
                if Path(call(d, "GetPathName") or "x").name.lower() == path.name.lower()]
        if not docs:
            return
        for d in docs:
            other = Path(call(d, "GetPathName"))
            if other != path and call(d, "GetSaveFlag"):
                raise RuntimeError(f"SolidWorks has {other} open with unsaved changes, and it can't open two parts "
                                   f"named {path.name}: save or close it there and build again")
            app.CloseDoc(call(d, "GetTitle"))
        time.sleep(0.5)
    raise RuntimeError(f"SolidWorks keeps {path.name} open: close it there and build again")


def _save(app, part, path: Path):
    _close(app, path)  # in case it was opened again meanwhile
    err = part.SaveAs3(str(path), 0, 1)  # silent: the open part becomes the saved file
    if err != 0:  # once more after a moment: SolidWorks can still be busy closing the old file
        time.sleep(2)
        err = part.SaveAs3(str(path), 0, 1)
    if err != 0 or not path.exists():
        raise RuntimeError(f"SolidWorks could not save {path} (error {err}); the part is still open there, "
                           f"unsaved as {call(part, 'GetTitle')}: save it by hand")


def build_to_file(piece: Piece, path, verbose=False, tick=None, keep_open=False, base=None, mirrored=None,
                  app=None) -> int:
    """Build the piece in a new part and save it as `path` (.SLDPRT, the part as built: the left wing half), and
    with `mirrored`, mirror it (Builder.mirror) and save that as `mirrored` (the right half). Either may be None.
    `keep_open` leaves the last one open in SolidWorks (every part left open slows the next builds down).
    `app` is the SolidWorks session to build in (app_of), else the one Dispatch reaches.
    Returns the number of bodies left (one when the build went right)."""
    paths = [Path(f).resolve() for f in (path, mirrored) if f]
    if app is None:
        app = win32com.client.Dispatch("SldWorks.Application")
    for f in paths:
        _close(app, f)  # before the build, so the close has settled by the time the part is saved
    app, part = new_part(app)
    b = build(app, part, piece, verbose, tick, base)
    left = len(b.bodies())
    if path:
        _save(app, part, Path(path).resolve())
    if mirrored:
        with _quiet(app, part, b):
            b.mirror()
        left = len(b.bodies())
        _save(app, part, Path(mirrored).resolve())
    if not keep_open:
        app.CloseDoc(call(part, "GetTitle"))
    return left
