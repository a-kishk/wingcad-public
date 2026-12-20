"""Compare the outer shape of a generated piece with a reference STL (e.g. a SolidWorks export).

Slits and holes are closed before comparing, so this measures the skin only.

    python tools/compare_reference.py generated.stl reference.stl --ref-axis z --ref-offset 138.62,383.77,935.2 --ref-flip
"""
import argparse

import numpy as np
import trimesh
from shapely.geometry import Polygon


def outline(mesh, z):
    sec = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
    if sec is None:
        return None
    p, _ = sec.to_2D(to_2D=np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, -z], [0, 0, 0, 1.0]]))
    q = max(p.polygons_full, key=lambda g: g.area)
    return Polygon(q.exterior).buffer(0.3, join_style=2).buffer(-0.3, join_style=2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("generated")
    ap.add_argument("reference")
    ap.add_argument("--ref-offset", default="0,0,0", help="reference coordinates of the generated origin")
    ap.add_argument("--ref-flip", action="store_true", help="reference span runs towards -Z from the offset")
    ap.add_argument("--stations", default="5,40,80,120,160,200,240,280,310")
    a = ap.parse_args()
    gen = trimesh.load(a.generated, force="mesh")
    ref = trimesh.load(a.reference, force="mesh")
    off = np.array([float(v) for v in a.ref_offset.split(",")])
    v = ref.vertices - off
    if a.ref_flip:
        v[:, 2] = -v[:, 2]
        ref = trimesh.Trimesh(v, ref.faces[:, ::-1], process=False)
    else:
        ref = trimesh.Trimesh(v, ref.faces, process=False)
    print(f"{'station':>8} {'gen chord':>10} {'ref chord':>10} {'mean dev':>9} {'max dev':>8}")
    for z in [float(s) for s in a.stations.split(",")]:
        g, r = outline(gen, z), outline(ref, z)
        if g is None or r is None:
            print(f"{z:8.1f}  missing section")
            continue
        mean_dev = g.symmetric_difference(r).area / r.exterior.length
        max_dev = g.exterior.hausdorff_distance(r.exterior)
        print(f"{z:8.1f} {g.bounds[2] - g.bounds[0]:10.2f} {r.bounds[2] - r.bounds[0]:10.2f} {mean_dev:9.3f} {max_dev:8.3f}")


if __name__ == "__main__":
    main()
