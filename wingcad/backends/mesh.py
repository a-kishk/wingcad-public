"""Mesh backend: evaluates the CSG tree with manifold3d. Exact booleans, always watertight output."""
from __future__ import annotations

import numpy as np
import manifold3d as mf

from ..csg import Box, Cylinder, Difference, Intersection, Loft, Piece, RibBody, Union, oriented_ring, root_plane


def _loft(node: Loft, n: int) -> mf.Manifold:
    n = node.points or n
    rings = [oriented_ring(poly, n) for _, poly in node.stations]
    zs = [z for z, _ in node.stations]
    verts = np.vstack([np.c_[r, np.full(n, z)] for r, z in zip(rings, zs)])
    k = np.arange(n)
    tris = []
    for i in range(len(rings) - 1):
        a, b = i * n + k, i * n + (k + 1) % n
        c, d = a + n, b + n
        tris += [np.c_[a, b, d], np.c_[a, d, c]]
    # caps: triangulate the end rings (polygons may be non-convex, e.g. C-shaped skin bands)
    bottom = np.asarray(mf.triangulate([rings[0]]))
    top = np.asarray(mf.triangulate([rings[-1]])) + (len(rings) - 1) * n
    tris += [bottom[:, ::-1], top]
    mesh = mf.Mesh(vert_properties=verts.astype(np.float32), tri_verts=np.vstack(tris).astype(np.uint32))
    m = mf.Manifold(mesh)
    if m.status() != mf.Error.NoError:
        raise RuntimeError(f"loft '{node.name}' is not a valid solid: {m.status()}")
    return m


def _cylinder(node: Cylinder) -> mf.Manifold:
    p0, p1 = np.asarray(node.p0, float), np.asarray(node.p1, float)
    axis = p1 - p0
    h = float(np.linalg.norm(axis))
    w = axis / h
    u = np.cross(w, [1.0, 0, 0] if abs(w[0]) < 0.9 else [0, 1.0, 0])
    u /= np.linalg.norm(u)
    v = np.cross(w, u)
    m = np.c_[u, v, w, p0]
    return mf.Manifold.cylinder(h, node.radius, node.radius, 96).transform(m)


def evaluate(node, n: int = 400, cache: dict | None = None) -> mf.Manifold:
    """Nodes shared within a piece (the rib lattice, the wing and side lofts in every rib zone's parts) are
    evaluated once via `cache`. Manifolds are immutable, so sharing them is safe."""
    if cache is None:
        cache = {}
    key = id(node)
    if key not in cache:
        cache[key] = (node, _evaluate(node, n, cache))  # keep node alive so its id stays unique
    return cache[key][1]


def _evaluate(node, n: int, cache: dict) -> mf.Manifold:
    if isinstance(node, Loft):
        return _loft(node, n)
    if isinstance(node, Box):
        return mf.Manifold.cube(list(node.size), center=True).transform(np.asarray(node.matrix)[:3, :])
    if isinstance(node, Cylinder):
        return _cylinder(node)
    if isinstance(node, Union):
        parts = [evaluate(c, n, cache) for c in node.children]
        return mf.Manifold.batch_boolean(parts, mf.OpType.Add) if parts else mf.Manifold()
    if isinstance(node, Intersection):
        out = evaluate(node.children[0], n, cache)
        for c in node.children[1:]:
            out = out ^ evaluate(c, n, cache)
        return out
    if isinstance(node, Difference):
        cut = [evaluate(c, n, cache) for c in node.cutters]
        return evaluate(node.base, n, cache) - mf.Manifold.batch_boolean(cut, mf.OpType.Add)
    if isinstance(node, RibBody):
        return evaluate(Union(node.parts()), n, cache)
    raise TypeError(f"unknown node {type(node).__name__}")


def build(piece: Piece, n: int = 400) -> mf.Manifold:
    cache = {}
    body = evaluate(piece.body, n, cache)
    cutters = [evaluate(c, n, cache) for c in piece.cutters]
    part = (body - mf.Manifold.batch_boolean(cutters, mf.OpType.Add)).translate([0, 0, -piece.z0])
    if piece.root_tilt:
        b = part.bounding_box()
        normal, offset = root_plane(piece.root_tilt, b[1], b[4])
        part = part.trim_by_plane(list(normal), offset).rotate([0.0, 180.0, 0.0])
        part = part.translate([0, 0, -part.bounding_box()[2]])
    return part


def to_trimesh(m: mf.Manifold):
    import trimesh
    mesh = m.to_mesh()
    return trimesh.Trimesh(mesh.vert_properties[:, :3], mesh.tri_verts, process=False)


def saved(m: mf.Manifold) -> mf.Manifold:
    """The part as its STL file holds it: float32 corners, shared corners merged as an STL reader does.
    Edges that meet at a few thousandths of a mm can come out differently from the exact part."""
    from ..check import from_trimesh
    tm = to_trimesh(m)
    tm.merge_vertices()
    return from_trimesh(tm)


def mirrored(m: mf.Manifold) -> mf.Manifold:
    """The other wing half's part, standing on the bed the same way: mirrored across the chord (X). Parts are built
    as left halves (X to the TE, Y up, Z along the span), so this is the right half. Negating a coordinate is exact,
    so it layer-checks exactly as the part does."""
    return m.mirror([1.0, 0.0, 0.0])


def export_stl(m: mf.Manifold, path):
    to_trimesh(m).export(str(path))
