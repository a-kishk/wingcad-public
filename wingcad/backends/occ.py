"""The few OpenCascade operations the STEP backend and the STEP checks use, called directly (OCP).

These used to go through build123d, which brings about 400 MB of packages wingcad never uses (scipy,
sympy, scikit-learn, material textures...) and takes a couple of seconds to import. Each function here
makes the same OpenCascade calls build123d made, with the same settings, so the shapes come out the same:
every boolean runs in parallel and is followed by a ShapeUpgrade_UnifySameDomain clean, as build123d's
did. Shapes are plain TopoDS_Shape objects."""
from __future__ import annotations

import math

from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Splitter
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon,
                                BRepBuilderAPI_MakeWire, BRepBuilderAPI_Transform)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib_FindSurface
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.BRepTools import BRepTools
from OCP.Bnd import Bnd_Box
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_ReturnStatus
from OCP.Interface import Interface_Static
from OCP.Message import Message, Message_Gravity
from OCP.STEPControl import STEPControl_Reader, STEPControl_StepModelType, STEPControl_Writer
from OCP.ShapeFix import ShapeFix_Face, ShapeFix_Shape
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.StlAPI import StlAPI_Writer
from OCP.collections import HArray1_gp_Pnt, List_TopoDS_Shape
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Builder, TopoDS_Compound, TopoDS_Iterator, TopoDS_Shape
from OCP.gp import gp_Ax1, gp_Ax2, gp_Ax3, gp_Dir, gp_Pln, gp_Pnt, gp_Trsf, gp_Vec

TOLERANCE = 1e-6


def _quiet():
    """OpenCascade's readers and writers print progress lines on stdout: only failures are wanted."""
    for printer in Message.DefaultMessenger_s().Printers():
        printer.SetTraceLevel(Message_Gravity.Message_Fail)


# --- making shapes ---------------------------------------------------------------------------------------

def pnt(p) -> gp_Pnt:
    return gp_Pnt(float(p[0]), float(p[1]), float(p[2]))


def spline_edge(points, tol: float = 1e-6):
    """A B-spline through the points (not periodic; a closed one repeats its first point at the end)."""
    arr = HArray1_gp_Pnt(1, len(points))
    for i, p in enumerate(points):
        arr.SetValue(i + 1, pnt(p))
    builder = GeomAPI_Interpolate(arr, False, tol)
    builder.Perform()
    if not builder.IsDone():
        raise ValueError("B-spline interpolation failed")
    return BRepBuilderAPI_MakeEdge(builder.Curve()).Edge()


def line_edge(a, b):
    return BRepBuilderAPI_MakeEdge(pnt(a), pnt(b)).Edge()


def wire(edges):
    """A wire of these edges, in order."""
    builder = BRepBuilderAPI_MakeWire()
    lst = List_TopoDS_Shape()
    for e in edges:
        lst.Append(e)
    builder.Add(lst)
    builder.Build()
    if not builder.IsDone():
        raise ValueError("the edges do not make one wire")
    return builder.Wire()


def polygon_wire(points, close: bool = True):
    pts = [tuple(map(float, p)) for p in points]
    if close and math.dist(pts[0], pts[-1]) > TOLERANCE:
        pts.append(pts[0])
    builder = BRepBuilderAPI_MakePolygon()
    for p in pts:
        builder.Add(pnt(p))
    return builder.Wire()


def compound(shapes) -> TopoDS_Compound:
    comp = TopoDS_Compound()
    builder = TopoDS_Builder()
    builder.MakeCompound(comp)
    for s in shapes:
        if s is not None:
            builder.Add(comp, s)
    return comp


def face(outer, inners=()):
    """A planar face inside `outer`, with `inners` as holes. ValueError if the wires are not planar
    (a section's inner wire can be a single point)."""
    inners = list(inners)
    for w in [outer] + inners:
        if not BRep_Tool.IsClosed_s(w):
            raise ValueError("a face needs closed wires")
    if not BRepLib_FindSurface(compound([outer] + inners), OnlyPlane=True).Found():
        raise ValueError("the wires are not planar")
    fix = ShapeFix_Shape(outer)
    fix.Perform()
    builder = BRepBuilderAPI_MakeFace(TopoDS.Wire(fix.Shape()), True)
    for w in inners:
        fix = ShapeFix_Shape(w)
        fix.Perform()
        builder.Add(TopoDS.Wire(fix.Shape()))
    builder.Build()
    if not builder.IsDone():
        raise ValueError("could not make the face")
    fixf = ShapeFix_Face(builder.Face())
    fixf.FixOrientation()
    fixf.Perform()
    return TopoDS.Face(fixf.Result())


def plane_rect(z: float, size: float = 4000.0):
    """A square face `size` wide, level at height z, centred on the Z axis."""
    pln = gp_Pln(gp_Ax3(gp_Pnt(0, 0, float(z)), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0)))
    return BRepBuilderAPI_MakeFace(pln, -size / 2, size / 2, -size / 2, size / 2).Face()


def extrude(f, direction):
    return TopoDS.Solid(BRepPrimAPI_MakePrism(f, gp_Vec(*map(float, direction))).Shape())


def loft(wires, ruled: bool = True):
    builder = BRepOffsetAPI_ThruSections(True, ruled)
    for w in wires:
        builder.AddWire(w)
    builder.Build()
    return TopoDS.Solid(builder.Shape())


def box(sx: float, sy: float, sz: float):
    """A box from the origin along +X, +Y, +Z."""
    return TopoDS.Solid(BRepPrimAPI_MakeBox(gp_Ax2(), sx, sy, sz).Shape())


def cylinder(radius: float, height: float, origin, direction):
    ax = gp_Ax2(pnt(origin), gp_Dir(*map(float, direction)))
    return TopoDS.Solid(BRepPrimAPI_MakeCylinder(ax, radius, height, 2 * math.pi).Shape())


# --- moving shapes ---------------------------------------------------------------------------------------

def moved(shape, trsf: gp_Trsf):
    return shape.Moved(TopLoc_Location(trsf))


def translated(shape, dx: float, dy: float, dz: float):
    t = gp_Trsf()
    t.SetTranslationPart(gp_Vec(float(dx), float(dy), float(dz)))
    return moved(shape, t)


def rotated(shape, axis_dir, degrees: float):
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*map(float, axis_dir))), math.radians(degrees))
    return moved(shape, t)


def mirrored_x(shape):
    """Mirror image in the YZ plane (X -> -X), as a new shape."""
    t = gp_Trsf()
    t.SetMirror(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


# --- looking at shapes -----------------------------------------------------------------------------------

def _explore(shape, kind) -> list:
    out = {}  # one entry per sub-shape, even where the explorer meets it twice
    ex = TopExp_Explorer(shape, kind)
    while ex.More():
        item = ex.Current()
        out[item.__hash__()] = item
        ex.Next()
    return list(out.values())


def solids(shape) -> list:
    if shape is None or shape.IsNull():
        return []
    return [TopoDS.Solid(s) for s in _explore(shape, TopAbs_SOLID)]


def faces(shape) -> list:
    if shape is None or shape.IsNull():
        return []
    return [TopoDS.Face(f) for f in _explore(shape, TopAbs_FACE)]


def inner_wires(f) -> list:
    outer = BRepTools.OuterWire_s(f)
    return [TopoDS.Wire(w) for w in _explore(f, TopAbs_WIRE) if not w.IsSame(outer)]


def volume(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def area(shape, eps: float | None = None) -> float:
    props = GProp_GProps()
    if eps is None:
        BRepGProp.SurfaceProperties_s(shape, props)
    else:
        BRepGProp.SurfaceProperties_s(shape, props, eps)
    return props.Mass()


def is_valid(shape) -> bool:
    check = BRepCheck_Analyzer(shape)
    check.SetParallel(True)
    return check.IsValid()


def bounds(shape) -> tuple:
    """(xmin, ymin, zmin, xmax, ymax, zmax), tight to the geometry."""
    b = Bnd_Box()
    BRepTools.Clean_s(shape)  # a leftover mesh can widen the box
    BRepBndLib.AddOptimal_s(shape, b)
    if b.IsVoid():
        return (0.0,) * 6
    return b.GetXMin(), b.GetYMin(), b.GetZMin(), b.GetXMax(), b.GetYMax(), b.GetZMax()


def center_of_mass(shape) -> tuple:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    c = props.CentreOfMass()
    return c.X(), c.Y(), c.Z()


# --- booleans --------------------------------------------------------------------------------------------

def clean(shape):
    """Merge faces and edges that lie on the same surface or curve (what build123d did after every boolean)."""
    up = ShapeUpgrade_UnifySameDomain(shape, True, True, True)
    up.AllowInternalEdges(False)
    try:
        up.Build()
    except Exception:  # OCP raises OCCT failures without a common base class
        return shape
    return up.Shape()


def _unwrap(shape):
    """A compound holding one shape is that shape."""
    while shape.ShapeType() == 0:  # a compound
        if shape.NbChildren() != 1:
            return shape
        shape = TopoDS_Iterator(shape).Value()
    return shape


def boolean(op, args: list, tools: list):
    """Run a prepared BRepAlgoAPI boolean (cut, common or fuse) in parallel, then clean the result.
    Raises if OpenCascade fails."""
    a, t = List_TopoDS_Shape(), List_TopoDS_Shape()
    for s in args:
        a.Append(s)
    for s in tools:
        t.Append(s)
    op.SetArguments(a)
    op.SetTools(t)
    op.SetRunParallel(True)
    op.Build()
    if not op.IsDone():
        raise ValueError("OpenCascade boolean failed")
    return _unwrap(clean(op.Shape()))


def cut(shape, tools: list):
    return shape if not tools else boolean(BRepAlgoAPI_Cut(), [shape], list(tools))


def common(a, b):
    """a ∩ b, cleaned twice as build123d's `a & b` was."""
    return _unwrap(clean(boolean(BRepAlgoAPI_Common(), [a], [b])))


def fuse(a, b):
    return boolean(BRepAlgoAPI_Fuse(), [a], [b])


def keep_above(shape, normal, offset: float):
    """Split by the plane normal . p = offset and keep the part(s) on the normal's side."""
    n = gp_Dir(*map(float, normal))
    origin = gp_Pnt(n.X() * offset, n.Y() * offset, n.Z() * offset)
    tool = BRepBuilderAPI_MakeFace(gp_Pln(origin, n)).Face()
    a, t = List_TopoDS_Shape(), List_TopoDS_Shape()
    a.Append(shape)
    t.Append(tool)
    split = BRepAlgoAPI_Splitter()
    split.SetArguments(a)
    split.SetTools(t)
    split.Build()
    result = _unwrap(split.Shape())
    parts = _top_level(result)
    keep = [p for p in parts
            if sum(c * d for c, d in zip(center_of_mass(p), (n.X(), n.Y(), n.Z()))) - offset >= 0]
    return keep[0] if len(keep) == 1 else compound(keep)


def _top_level(shape) -> list:
    out, stack = [], [shape]
    while stack:
        s = stack.pop()
        if s.ShapeType() == 0:  # a compound: look inside
            it = TopoDS_Iterator(s)
            while it.More():
                (stack if it.Value().ShapeType() == 0 else out).append(it.Value())
                it.Next()
        else:
            out.append(s)
    return out


# --- files -----------------------------------------------------------------------------------------------

def write_step(shape, path) -> None:
    _quiet()
    writer = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    Interface_Static.SetIVal_s("write.surfacecurve.mode", 1)
    Interface_Static.SetIVal_s("write.precision.mode", 0)
    writer.Transfer(shape, STEPControl_StepModelType.STEPControl_AsIs)
    if writer.Write(str(path)) != IFSelect_ReturnStatus.IFSelect_RetDone:
        raise RuntimeError(f"could not write {path}")


def read_step(path) -> TopoDS_Shape:
    _quiet()
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_ReturnStatus.IFSelect_RetDone:
        raise ValueError(f"could not read {path} as STEP")
    reader.TransferRoots()
    return reader.OneShape()


def write_stl(shape, path, tolerance: float = 1e-3, angular_tolerance: float = 0.1, relative: bool = True) -> None:
    """Mesh the shape and write it as a binary STL. The chord error is `tolerance` mm, or with `relative` that
    fraction of each edge's size (as build123d's export_stl did)."""
    BRepMesh_IncrementalMesh(shape, tolerance, relative, angular_tolerance, True).Perform()
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    if not writer.Write(shape, str(path)):
        raise RuntimeError(f"could not write {path}")
