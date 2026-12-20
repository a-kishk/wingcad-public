"""Preview a generated (or reference) STL: a few print layers plus a planform map of where slits reach in.

    python tools/preview.py part.stl preview.png [--axis z] [--layers 10,60,150]
"""
import argparse

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import trimesh
from shapely.geometry import Polygon


def layer(mesh, z, axis):
    n = np.eye(3)[axis]
    sec = mesh.section(plane_origin=n * z, plane_normal=n)
    if sec is None:
        return []
    perm = [i for i in range(3) if i != axis]
    to2d = np.zeros((4, 4))
    to2d[0, perm[0]] = 1
    to2d[1, perm[1]] = 1
    to2d[2, axis] = 1
    to2d[2, 3] = -z
    to2d[3, 3] = 1
    p, _ = sec.to_2D(to_2D=to2d)
    return p.polygons_full


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stl")
    ap.add_argument("png")
    ap.add_argument("--axis", default="z", choices="xyz")
    ap.add_argument("--layers", default="")
    ap.add_argument("--step", type=float, default=1.0)
    a = ap.parse_args()
    axis = "xyz".index(a.axis)
    m = trimesh.load(a.stl, force="mesh")
    lo, hi = m.bounds[:, axis]
    zs = [float(v) for v in a.layers.split(",")] if a.layers else list(np.linspace(lo + 3, hi - 3, 4))
    fig = plt.figure(figsize=(13, 3.2 * len(zs) + 7))
    gs = fig.add_gridspec(len(zs) + 1, 1, height_ratios=[1] * len(zs) + [2.4])
    for i, z in enumerate(zs):
        ax = fig.add_subplot(gs[i])
        for q in layer(m, z, axis):
            x, y = q.exterior.xy
            ax.fill(x, y, color="#dfe6ef", ec="#1f3b63", lw=0.5)
            for h in q.interiors:
                ax.plot(*h.xy, color="r", lw=0.8)
        ax.set_aspect("equal")
        ax.set_title(f"layer at {z - lo:.1f} mm", fontsize=10)
    ax = fig.add_subplot(gs[-1])
    for z in np.arange(lo + 0.25, hi, a.step):
        polys = layer(m, z, axis)
        if not polys:
            continue
        q = max(polys, key=lambda g: g.area)
        filled = Polygon(q.exterior).buffer(0.3, join_style=2).buffer(-0.3, join_style=2)
        slits = filled.difference(Polygon(q.exterior))
        for g in getattr(slits, "geoms", [slits]):
            if g.area < 0.01:
                continue
            b = g.bounds
            depth = b[3] - b[1]
            ax.plot([(b[0] + b[2]) / 2], [z - lo], ".", ms=1.2, color=plt.cm.viridis(min(depth, 12) / 12))
    ax.set_aspect("equal")
    ax.set_xlabel("chord (mm)")
    ax.set_ylabel("height above bed (mm)")
    ax.set_title("planform: where slits reach in (colour = slit depth, yellow = 12 mm or more)", fontsize=10)
    plt.tight_layout()
    plt.savefig(a.png, dpi=75)


if __name__ == "__main__":
    main()
