"""A built part in a window of its own: a 3D view of the STL, and its print layers one by one with whatever
breaks the single-outline rule marked, so a failed layer check shows where and what."""
from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from matplotlib.patches import Polygon as MplPolygon
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from shapely.geometry import Polygon

from .check import _signed_area, check_layers, from_trimesh
from .csg import oriented_ring

LIGHT = np.array([0.4, -0.5, 0.75]) / np.linalg.norm([0.4, -0.5, 0.75])


def layer(part, z: float, min_area: float = 0.5):
    """(outline, extras, holes) of the layer at z: the largest outline, every other outline and every hole, as
    rings (arrays of X, Y). Bits smaller than min_area are left out, as the layer check does."""
    comps = [c for c in part.slice(float(z)).decompose() if c.area() >= min_area]
    comps.sort(key=lambda c: c.area(), reverse=True)
    outer, extras, holes = None, [], []
    for i, c in enumerate(comps):
        for ring in c.to_polygons():
            a = _signed_area(ring)
            if a < 0:
                if -a >= min_area:
                    holes.append(np.asarray(ring))
            elif i == 0 and outer is None:
                outer = np.asarray(ring)
            else:
                extras.append(np.asarray(ring))
    return outer, extras, holes


def skin(part, zs, n: int = 48) -> np.ndarray:
    """A light stand-in for the part while the 3D view turns: quads (k, 4, 3) joining the main outlines at
    heights zs, each resampled to n points as the lofts are. The rib slits are closed first (out and back in by
    1 mm), or the few points would land in and out of them at random. Heights with no outline are skipped."""
    rings = []
    for z in zs:
        outer = layer(part, z)[0]
        if outer is not None:
            shape = Polygon(outer).buffer(1.0, join_style=2).buffer(-1.0, join_style=2)
            rings.append(np.c_[oriented_ring(max(getattr(shape, "geoms", [shape]), key=lambda g: g.area), n),
                               np.full(n, float(z))])
    k = np.arange(n)
    return np.array([np.stack([a, a[(k + 1) % n], b[(k + 1) % n], b], axis=1)
                     for a, b in zip(rings, rings[1:])]).reshape(-1, 4, 3)


def _shaded(polys: np.ndarray, colour: str) -> np.ndarray:
    """Face colours lit by facing. The diagonals' cross product is a triangle's or a quad's normal."""
    n = np.cross(polys[:, 2] - polys[:, 0], polys[:, -1] - polys[:, 1])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    light = 0.35 + 0.65 * np.clip(n @ LIGHT, 0, 1)
    return np.clip(np.array(_rgb(colour))[None, :] * 0.35 + light[:, None] * 0.65, 0, 1)


class PartViewer:
    def __init__(self, master, path, pal, layer_height: float = 0.2):
        import trimesh
        self.path, self.pal, self.dz = Path(path), pal, layer_height
        self.part = from_trimesh(trimesh.load(str(path), force="mesh"))
        lo, hi = self.part.bounding_box()[2], self.part.bounding_box()[5]
        self.zs = np.arange(lo + layer_height / 2, hi, layer_height)
        self.problems: list[float] = []

        top = self.top = tk.Toplevel(master)
        top.title(f"{self.path.name} - wingcad")
        top.geometry("1100x700")
        bar = ttk.Frame(top, padding=6)
        bar.pack(fill="x", side="bottom")
        ttk.Label(bar, text="Layer").pack(side="left")
        self.scale = ttk.Scale(bar, from_=0, to=len(self.zs) - 1, command=lambda v: self.show(int(float(v))))
        self.scale.pack(side="left", fill="x", expand=True, padx=6)
        self.prev_btn = ttk.Button(bar, text="< Problem", command=lambda: self.jump(-1), state="disabled")
        self.prev_btn.pack(side="left")
        self.next_btn = ttk.Button(bar, text="Problem >", command=lambda: self.jump(1), state="disabled")
        self.next_btn.pack(side="left", padx=(4, 0))
        self.status = ttk.Label(top, padding=(6, 0))
        self.status.pack(fill="x", side="bottom")

        fig = self.fig = Figure(figsize=(11, 6.5), facecolor=pal.plot_bg)
        self.ax3d = fig.add_subplot(1, 2, 1, projection="3d")
        self.ax = fig.add_subplot(1, 2, 2)
        self.canvas = FigureCanvasTkAgg(fig, master=top)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.layer_art, self.bg = [], None
        self.ax.title.set_animated(True)  # the layer and its title are blitted over a saved picture of the rest
        self.canvas.mpl_connect("draw_event", self._on_draw)
        self.canvas.mpl_connect("button_press_event", self._turning)
        self.canvas.mpl_connect("button_release_event", self._turned)
        self._draw_3d()
        self._frame_layers()
        self.show(0)
        self.status.configure(text="Checking the layers...")
        top.after(50, self._check)

    def _draw_3d(self):
        """The part, simplified to a few tens of thousands of triangles, shaded by facing."""
        ax, p = self.ax3d, self.pal
        mesh = self.part.simplify(0.2).to_mesh()
        v, f = np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts)
        tri = v[f]
        self.full = ax.add_collection3d(Poly3DCollection(tri, facecolors=_shaded(tri, p.wing_edge), linewidths=0))
        quads = skin(self.part, np.linspace(self.zs[0], self.zs[-1], 24))
        self.has_skin = len(quads) > 0
        self.light = ax.add_collection3d(Poly3DCollection(quads, facecolors=_shaded(quads, p.wing_edge),
                                                          linewidths=0, visible=False))
        lo, hi = v.min(axis=0), v.max(axis=0)
        for setlim, a, b in ((ax.set_xlim, lo[0], hi[0]), (ax.set_ylim, lo[1], hi[1]), (ax.set_zlim, lo[2], hi[2])):
            setlim(a, b)
        ax.set_box_aspect(np.maximum(hi - lo, 1))
        ax.view_init(elev=20, azim=-60)
        ax.set_facecolor(p.plot_bg)
        ax.set_title("As printed: base on the bed (drag to turn)", fontsize=9, color=p.text)
        self.z_mark = ax.plot([], [], [], color=p.section_z, lw=1, animated=True)[0]

    def _frame_layers(self):
        ax, p = self.ax, self.pal
        x0, y0, _, x1, y1, _ = self.part.bounding_box()
        pad = 0.05 * (x1 - x0)
        ax.set_xlim(x0 - pad, x1 + pad)
        ax.set_ylim(y0 - pad, y1 + pad)
        ax.set_aspect("equal")
        ax.set_facecolor(p.plot_bg)
        ax.tick_params(colors=p.text)

    def _turning(self, event):
        """Turning the full mesh redraws tens of thousands of triangles a frame: show the light skin meanwhile."""
        if event.inaxes is self.ax3d and self.has_skin:
            self.full.set_visible(False)
            self.light.set_visible(True)

    def _turned(self, _=None):
        if self.light.get_visible():
            self.light.set_visible(False)
            self.full.set_visible(True)
            self.canvas.draw_idle()

    def _on_draw(self, _=None):
        """After every full redraw: keep the picture, then put the layer, its title and its mark back on top."""
        self.bg = (self.canvas.get_width_height(), self.canvas.copy_from_bbox(self.fig.bbox))
        for a in self._animated():
            self.fig.draw_artist(a)

    def _animated(self) -> list:
        return [*self.layer_art, self.ax.title, self.z_mark]

    def _check(self):
        """The layer check takes a second or two: run it on a thread of its own so the window can be used meanwhile
        (slicing holds Python's lock, so the slider's layers and the check's take turns). The thread never touches
        Tk: wait() picks its result up here."""
        box = []

        def run():
            try:
                box.append(check_layers(self.part, self.dz))
            except Exception as e:  # raised again below, where Tk reports it
                box.append(e)
        threading.Thread(target=run, daemon=True).start()

        def wait():
            if not self.top.winfo_exists():
                return  # closed meanwhile
            if box:
                if isinstance(box[0], Exception):
                    raise box[0]
                self._checked(box[0])
            else:
                self.top.master.after(100, wait)  # on the master: a closed window takes its own timers with it
        wait()

    def _checked(self, result):
        self.problems = [q.z for q in result.problems]
        if self.problems:
            self.status.configure(text=f"{len(self.problems)} of {result.layers} layers break the single-outline "
                                       "rule (extra outlines and holes in red). Problem > jumps to them.",
                                  style="Error.TLabel")
            self.prev_btn.configure(state="normal")
            self.next_btn.configure(state="normal")
            self.jump(1)
        else:
            self.status.configure(text=f"All {result.layers} layers are one outline with no holes.")

    def jump(self, step: int):
        if not self.problems:
            return
        here = self.zs[int(self.scale.get())]
        later = [z for z in self.problems if (z > here + 1e-6 if step > 0 else z < here - 1e-6)]
        z = (min(later) if step > 0 else max(later)) if later else (self.problems[0] if step > 0 else self.problems[-1])
        i = int(np.argmin(np.abs(self.zs - z)))
        self.scale.set(i)
        self.show(i)

    def show(self, i: int):
        ax, p = self.ax, self.pal
        z = float(self.zs[i])
        for a in self.layer_art:
            a.remove()
        art = self.layer_art = []
        outer, extras, holes = layer(self.part, z)
        # add_artist, not add_patch: the panel is framed already, and updating the data limits with every
        # outline's curves took 40 ms a layer
        if outer is not None:
            art.append(ax.add_artist(MplPolygon(outer, closed=True, facecolor=p.wing_fill, edgecolor=p.wing_edge,
                                                lw=0.8, animated=True)))
        for ring in extras + holes:
            art.append(ax.add_artist(MplPolygon(ring, closed=True, facecolor=p.error, alpha=0.6, edgecolor=p.error,
                                                lw=1.5, animated=True)))
            c = ring.mean(axis=0)  # a ring can be tiny: ring it so it can be found
            art.append(ax.add_artist(MplPolygon(_circle(c, 4), closed=True, fill=False, edgecolor=p.error, lw=1,
                                                animated=True)))
        bad = bool(extras or holes)
        what = (f"{1 + len(extras)} outlines, {len(holes)} holes: breaks the single-outline rule" if bad
                else "one outline, no holes")
        ax.set_title(f"Layer {i + 1} of {len(self.zs)} at {z:.1f} mm: {what}", fontsize=9,
                     color=p.error if bad else p.text)
        x0, y0, _, x1, y1, _ = self.part.bounding_box()
        self.z_mark.set_data_3d([x0, x1, x1, x0, x0], [y0, y0, y1, y1, y0], [z] * 5)
        self._blit()

    def _blit(self):
        if self.bg is None or self.bg[0] != self.canvas.get_width_height():
            self.canvas.draw_idle()  # no picture yet, or the window was resized: a full redraw is on its way
            return
        self.canvas.restore_region(self.bg[1])
        for a in self._animated():
            self.fig.draw_artist(a)
        self.canvas.blit(self.fig.bbox)


def _circle(c, r, n=24):
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.c_[c[0] + r * np.cos(t), c[1] + r * np.sin(t)]


def _rgb(colour: str):
    from matplotlib.colors import to_rgb
    return to_rgb(colour)
