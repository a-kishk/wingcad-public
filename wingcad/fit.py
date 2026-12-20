"""Does a built part fit the printer: its footprint on the bed (pieces.bed_x, bed_y) and its height
(pieces.max_print_height). The footprint is measured on the part as written, standing as it prints."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class Footprint:
    x: float              # mm along the bed's X, as written
    y: float              # mm along its Y
    height: float         # mm
    hull: list = field(default_factory=list)  # the outline on the bed (convex hull), [[x, y], ...]

    def text(self) -> str:
        return f"{self.x:.0f} x {self.y:.0f} mm"

    def turned(self, deg: float) -> tuple[float, float]:
        """X and Y size with the part turned `deg` on the bed."""
        a = np.radians(deg)
        pts = np.asarray(self.hull, float) @ np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])
        size = pts.max(axis=0) - pts.min(axis=0)
        return float(size[0]), float(size[1])


def footprint(part) -> Footprint:
    """A manifold3d part's footprint."""
    from shapely.geometry import MultiPoint
    pts = np.asarray(part.to_mesh().vert_properties)[:, :3]
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    hull = np.asarray(MultiPoint(pts[:, :2]).convex_hull.exterior.coords)[:-1]
    return Footprint(float(hi[0] - lo[0]), float(hi[1] - lo[1]), float(hi[2] - lo[2]),
                     np.round(hull, 3).tolist())


def bed_fit(fp: Footprint, bed_x: float | None, bed_y: float | None, max_height: float | None = None
            ) -> tuple[bool, str]:
    """(fits, how): "fits", "turned 90 deg", "turned 37 deg" (the smallest turn that fits), or what is too big.
    No bed size: only the height counts."""
    if max_height and fp.height > max_height + 1e-6:
        return False, f"{fp.height:.0f} mm tall, the printer takes {max_height:g}"
    if not (bed_x and bed_y):
        return True, "fits"
    tol = 1e-6
    if fp.x <= bed_x + tol and fp.y <= bed_y + tol:
        return True, "fits"
    for deg in sorted(range(1, 180), key=lambda d: (min(d, 180 - d), d)):
        sx, sy = fp.turned(deg)
        if sx <= bed_x + tol and sy <= bed_y + tol:
            return True, f"turned {min(deg, 180 - deg)} deg"
    return False, f"{fp.text()} is bigger than the {bed_x:g} x {bed_y:g} mm bed, whichever way it is turned"
