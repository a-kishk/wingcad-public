"""Desktop window for editing a wing spec, previewing its ribs and building the pieces.

    wingcad-gui [spec.yaml]        (or: python -m wingcad.gui, wingcad gui)

Needs tkinter (part of the python.org installers) and matplotlib.
"""
from __future__ import annotations

import copy
import gc
import math
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
import matplotlib
matplotlib.use("TkAgg")
from matplotlib.collections import LineCollection
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
from matplotlib.layout_engine import ConstrainedLayoutEngine
from matplotlib.patches import Circle, PathPatch, Rectangle
from matplotlib.patches import Polygon as MplPolygon
from matplotlib.path import Path as MplPath
from shapely.geometry import LineString
from shapely.ops import unary_union

from . import (AUTHOR, HOME_URL, LICENCE, STEP_MISSING, desktop, foilpicker, rib_editor, solidworks_available,
               step_available, system_line, theme, version_line)
from .airfoil import is_naca
from .caps import cap_parts
from .cuts import fit_cuts
from .geometry import Wing, _rot, aileron_layout
from .planform import airfoil_files, grid_as_freehand, keep_sections, planform, section
from .rib_import import imported_note, place, read_drawing
from .rib_import import size as drawing_size
from .room import spar_room
from .progress import BuildState, clock, parse, time_left
from .spec import RIB_PRESETS, WingSpec, _build, dump_spec, load_spec, printer_set, snapshot_spec, spec_to_dict, validate



@dataclass
class Field:
    path: str     # dotted path into the spec dict, e.g. "spar.rear.depth"
    label: str
    kind: str     # str, float, int, optfloat, floats, pair, airfoil, optairfoil, bands, sections
    hint: str = ""


WING = [
    Field("name", "Name", "str", "Used for the output folder and file names."),
    Field("airfoil", "Root airfoil", "airfoil",
          "A library name (clarky, e387...), naca2412 or naca23012, or a Selig or Lednicer .dat file. "
          "... pick from the library, or import a .dat file."),
    Field("tip_airfoil", "Tip airfoil", "optairfoil",
          "Blank: same as the root (or the last panel break that sets one). Otherwise the sections blend "
          "linearly into this one."),
    Field("span", "Span (mm)", "float", "Root face to tip."),
    Field("root_chord", "Root chord (mm)", "float"),
    Field("tip_chord", "Tip chord (mm)", "float"),
    Field("incidence_root", "Incidence at root (deg)", "float", "Nose up."),
    Field("incidence_tip", "Incidence at tip (deg)", "optfloat",
          "Blank: same as the root (or the last panel break that sets one): no twist."),
    Field("dihedral", "Dihedral (deg)", "float", "Tilts the spar holes; the spar itself stays straight."),
    Field("root_dihedral", "Dihedral at the root (deg)", "float",
          "The angle between the two wing halves, made at the root: each root face is cut at half of it and each "
          "half keeps its own straight spar, joined by a bent joiner. Piece 1 is then written tip end down. "
          "0: square root faces."),
    Field("scale_center", "Taper centre x, y (mm)", "pair",
          "Point the sections shrink towards, relative to the spar. A tip LE or a panel break's le= sets x instead."),
    Field("tip_le", "Tip LE behind root LE (mm)", "optfloat",
          "Sweep: how far the tip's leading edge sits behind the root's (before incidence). Blank: set by the "
          "taper centre."),
    Field("sections", "Panel breaks", "sections",
          "Where a multi-panel wing bends, separated by ';'."),
]
SPAR = [
    Field("spar.chord_fraction", "Front spar position (x/c)", "float", "0 = leading edge, 1 = trailing edge."),
    Field("spar.height_fraction", "Front spar height (y/c)", "optfloat", "Blank: on the camber line."),
    Field("spar.rod", "Spar diameter (mm)", "float",
          "Spar hole is spar diameter + print thickness: 16 + 1.0 = a 17.0 mm hole. "
          "Guide: a 17.0-17.15 mm hole for pre-foamed LW-PLA."),
    Field("print_thickness", "Print thickness (mm)", "float",
          "Printed line thickness, added to the spar and axle diameters to size their holes. Default 1.0 mm."),
    Field("spar.min_wall", "Min wall at holes (mm)", "float",
          "Thinnest skin allowed between a spar or axle hole and the outside; builds stop below it. 2 mm leaves "
          "room for the hole's wall and the skin as two vase lines. MK3's tip has about 3 mm."),
]
REAR = [
    Field("spar.rear.offset", "Rear spar offset (mm)", "float", "Behind the front spar, along the root chord line."),
    Field("spar.rear.depth", "Rear spar depth (mm)", "float", "From the root face. Guide: 50-100 mm, base piece only."),
    Field("spar.rear.rod", "Rear spar diameter (mm)", "optfloat",
          "Blank: same as the front spar. Its hole adds the print thickness too."),
]
PIECES = [
    Field("pieces.cuts", "Cuts (mm from root)", "floats", "Span stations where the wing is split, e.g. 300, 700."),
    Field("pieces.adjoining_length", "Adjoining section (mm)", "float", "Guide 1.1: 20 mm overlap at every cut."),
    Field("pieces.sleeve_offset", "Plug shrink (mm)", "float", "Guide 1.2.2: base-side adjoining section shrunk by 1 mm."),
]
PRINTER = [  # off until the Printer box is ticked
    Field("pieces.max_print_height", "Max print height (mm)", "optfloat",
          "Your printer's build height. Blank: no limit. Builds warn when a piece is taller; the button below "
          "picks cuts that fit."),
    Field("pieces.bed_x", "Bed X (mm)", "optfloat",
          "Your printer's bed. Builds warn when a part's footprint doesn't fit it, square, turned 90 degrees or "
          "at any angle (the log says which). Blank (with Bed Y): no bed check."),
    Field("pieces.bed_y", "Bed Y (mm)", "optfloat", "The bed's other side."),
]
PRINTER_KEYS = ("max_print_height", "bed_x", "bed_y")
PRINTER_PATHS = {f.path for f in PRINTER}
UNDO_DEPTH = 100  # edits Undo reaches back through
TYPING_PAUSE = 120  # ms after the last keystroke before the preview catches up with the form
UNDO_PAUSE = 250    # ms without typing that end one undo step

RIB_GRID = [
    Field("ribs.angle", "Diagonal angle (deg)", "float"),
    Field("ribs.front_pitch", "Column spacing ahead (mm)", "float"),
    Field("ribs.rear_pitch", "Column spacing behind (mm)", "float"),
    Field("ribs.offset", "Node column at (mm)", "float"),
    Field("ribs.origin_z", "Span shift (mm)", "float"),
    Field("ribs.wall", "Spanwise wall (mm)", "optfloat"),
]
RIB_FULL = [
    Field("ribs.pillar_bands", "Bands (mm)", "bands",
          "from:to behind the front spar, comma separated; leave 'to' empty to run to the trailing edge. E.g. -12:12, 70:82, 160:"),
    Field("ribs.pillar_lines", "Node lines (mm)", "floats",
          "Full depth in a disc around every node on these chord stations behind the spar, e.g. 0, 80, 200. "
          "Honeycomb: around every cell corner on the node column nearest each station. Blank: none."),
    Field("ribs.pillar_node_radius", "Node disc radius (mm)", "float",
          "Grid: full depth in a disc this big around each node on the node lines. Freehand: the size of a new "
          "disc."),
]
RIB_DRAWING = [
    Field("ribs.drawing_scale", "Scale", "float",
          "Size multiplier for the imported design (its file is read in mm). 0.5 halves it."),
    Field("ribs.drawing_x", "Top edge at (mm)", "float",
          "The design's top edge (the leading edge side, as the planform shows it) sits this far behind the front "
          "spar; negative is ahead of it."),
    Field("ribs.drawing_z", "Left edge at (mm)", "float",
          "The design's left edge (the root side) sits this far from the root."),
]
RIB_DATA = ("lines", "pillar_discs", "drawing_lines", "drawing_discs", "drawing_file")  # ribs not in fields
RIB_HEIGHT = [
    Field("ribs.height_root", "At root (mm)", "float", "Guide 1.4: rib length in from the skin."),
    Field("ribs.height_tip", "At tip (mm)", "float"),
]
AILERON = [
    Field("aileron.start", "Start (mm from root)", "float", "Inboard end of the aileron."),
    Field("aileron.span", "Span (mm)", "float", "Inboard end to outboard end. The aileron is split at the wing's cuts."),
    Field("aileron.chord_start", "Chord at start (mm)", "float", "Hinge line to trailing edge at the inboard end."),
    Field("aileron.chord_end", "Chord at end (mm)", "float",
          "The same at the outboard end (taper), when the hinge line goes through both chords. With the other "
          "hinge lines it is measured and shown read-only."),
    Field("aileron.gap", "Cove gap (mm)", "float", "Wing cove this much wider than the aileron's round nose. MK3: 2 mm."),
    Field("aileron.end_gap", "End gap (mm)", "float", "Between each end of the aileron and the wing. MK3: 5 mm."),
    Field("aileron.axle", "Axle diameter (mm)", "float",
          "Straight hinge axle through the nose. Its hole is this plus the print thickness (MK3: 3 + 1.0 = 4 mm)."),
    Field("aileron.socket", "Axle socket (mm)", "float", "Axle hole this far into the wing past each end of the cut-out."),
]
SERVO = [
    Field("servo.width", "Width", "float", "Pocket size along the chord. MK3 (EMAX ES08MA II): 24 mm."),
    Field("servo.height", "Height", "float", "Pocket size across the chord. MK3: 13 mm."),
    Field("servo.depth", "Depth", "float", "Along the span, from the end of the aileron cut-out. MK3: 25 mm."),
    Field("servo.cable_width", "Notch width", "float",
          "Cable notch on the pocket's front (hinge side) edge, centred on it. MK3: 4 mm. 0: no notch."),
    Field("servo.cable_height", "Notch height", "float", "MK3: 3.9 mm."),
    Field("servo.axle_gap", "Behind axle", "float", "From the axle centre back to the pocket's front edge. MK3: 4 mm."),
    Field("servo.axle_drop", "Below axle", "float",
          "From the axle centre down to the pocket's top edge. MK3: 0.2 mm. Negative raises the pocket."),
]
SERVO_ENDS = [("inboard", "Inboard"), ("outboard", "Outboard")]
CAPS = [
    Field("caps.clearance", "Clearance (mm)", "float", "The rim is this far clear of the part all round. MK3: 1 mm."),
    Field("caps.wall", "Rim wall (mm)", "float", "MK3: 1 mm."),
    Field("caps.depth", "Rim depth (mm)", "float", "How far the rim reaches over the part's end. MK3: 4 mm."),
    Field("caps.wing_plate", "Wing cap plate (mm)", "float", "End plate on the wing tip. MK3: 2 mm."),
    Field("caps.screw_hole", "Screw hole (mm)", "float",
          "Through the wing cap on the spar centre, for the screw into the spar's insert. MK3: 4 mm."),
    Field("caps.aileron_plate", "Aileron cap plate (mm)", "float",
          "MK3: 1 mm. The axle hole through it matches the aileron's (Aileron tab)."),
    Field("caps.horn_from_te", "Horn ahead of TE (mm)", "float",
          "Push-rod horn under the aileron cap: its tip this far ahead of the aileron's trailing edge. MK3: 17.4 mm."),
    Field("caps.horn_depth", "Horn depth (mm)", "float", "Below the cap's lower edge. MK3: 8 mm."),
    Field("caps.horn_width", "Horn width (mm)", "float", "Along the chord where it meets the cap. MK3: 12.5 mm."),
    Field("caps.horn_tip", "Horn tip (mm)", "float", "Width of its rounded tip. MK3: 2.1 mm."),
    Field("caps.horn_thickness", "Horn thickness (mm)", "float", "Along the span, from the plate. MK3: 2 mm."),
]
ADVANCED = [
    Field("thin.rib", "Rib thickness (mm)", "float", "Guide 1.3: thin feature 0.1 mm."),
    Field("thin.slit", "Spar slit (mm)", "float", "Thin cut from each hole to the skin."),
    Field("thin.camber_split", "Camber split (mm)", "float", "Guide 1.5: 0.05 mm."),
    Field("thin.spar_clearance", "Spar clearance ring (mm)", "float", "Guide 1.4: 0.05 mm."),
    Field("thin.poke", "Cutter overshoot (mm)", "float", "Cutters reach this far past the skin."),
    Field("resolution.section_points", "Points per section", "int"),
    Field("resolution.station_spacing", "STL station spacing (mm)", "float"),
    Field("resolution.step_station_spacing", "STEP station spacing (mm)", "float"),
    Field("resolution.stl_tolerance", "STEP tessellation tol. (mm)", "float"),
]
HINGE_LINES = [("chords", "Through both chords", "Chord at start at the inboard end, chord at end at the outboard end."),
               ("te", "Parallel to the trailing edge", "Chord at start all along the aileron; chord at end is not used."),
               ("square", "Perpendicular to Y (along the span)",
                "Straight along the span, square to the chord direction: set by chord at start at the inboard "
                "end, so the aileron chord shrinks with the wing's taper. Chord at end is not used.")]
PATTERNS = [("diamond", "Diamond", ""),
            ("truss", "Truss", ""),
            ("honeycomb", "Honeycomb", ""),
            ("freehand", "Freehand", "Draw and edit your own ribs."),
            ("imported", "Imported", "A rib design from a DXF or SVG file: Import below. Scale and place it there.")]
GRID_ONLY = [f.path for f in RIB_GRID] + ["ribs.pillar_lines"]  # not used by freehand ribs
TOOLS = [("section", "Section", "Click the planform to move the section below it."),
         ("move", "Move", "Drag a rib to move it, or one of its ends to turn or stretch it (ends snap onto other "
                          "ribs' ends). Drag a full-depth disc, or the edge of a band."),
         ("rib", "Rib", "Drag to draw a new rib. Ends snap onto other ribs' ends."),
         ("disc", "Disc", "Click to add a full-depth disc (ribs inside it run skin to camber split), sized by "
                          "Node disc radius on the Ribs tab. Drag to place it."),
         ("band", "Band", "Drag across the chord to add a full-depth band."),
         ("erase", "Erase", "Click a rib, disc or band to delete it. Right-click does the same with any tool.")]
EDIT_TOL = 6  # pixels: how close the mouse must be to pick a rib
PRESETS = [("truss", "Truss"), ("diamond", "Diamond"), ("wide", "Wide diamond"), ("honeycomb", "Honeycomb")]


def _number(text: str, label: str, cast=float):
    try:
        return cast(text.strip())
    except ValueError:
        raise ValueError(f"{label}: '{text}' is not a number") from None


def to_text(kind: str, value) -> str:
    if value is None:
        return ""
    if kind in ("floats", "pair"):
        return ", ".join(f"{v:g}" for v in value)
    if kind == "bands":
        return ", ".join(f"{a:g}:{'' if b is None else format(b, 'g')}" for a, b in value)
    if kind in ("float", "optfloat"):
        return f"{value:g}"
    if kind == "sections":
        return "; ".join(" ".join([f"{s['z']:g}", f"{s['chord']:g}"]
                                  + [f"{word}={s[key]:g}" if key != "airfoil" else f"{word}={s[key]}"
                                     for word, key in SECTION_WORDS.items() if s.get(key) is not None])
                         for s in value)
    return str(value)


SECTION_WORDS = {"le": "le", "foil": "airfoil", "inc": "incidence"}  # panel break text -> Section field


def from_text(kind: str, text: str, label: str):
    text = text.strip()
    if kind in ("str", "airfoil"):
        if not text:
            raise ValueError(f"{label} is required")
        return text
    if kind == "optairfoil":
        return text or None
    if kind == "float":
        return _number(text, label)
    if kind == "int":
        return _number(text, label, int)
    if kind == "optfloat":
        return _number(text, label) if text else None
    if kind in ("floats", "pair"):
        values = [_number(t, label) for t in text.replace(";", ",").split(",") if t.strip()]
        if kind == "pair" and len(values) != 2:
            raise ValueError(f"{label}: give two numbers, x, y")
        return values
    if kind == "bands":
        bands = []
        for item in (t for t in text.replace(";", ",").split(",") if t.strip()):
            if ":" not in item:
                raise ValueError(f"{label}: '{item.strip()}' should be from:to")
            a, b = item.split(":", 1)
            bands.append([_number(a, label), _number(b, label) if b.strip() else None])
        return bands
    if kind == "sections":
        out = []
        for item in (t for t in text.split(";") if t.strip()):
            words = item.split()
            if len(words) < 2:
                raise ValueError(f"{label}: '{item.strip()}' needs a span station and a chord")
            section = {"z": _number(words[0], label), "chord": _number(words[1], label)}
            for word in words[2:]:
                name, _, value = word.partition("=")
                key = SECTION_WORDS.get(name.lower())
                if key is None or not value:
                    raise ValueError(f"{label}: '{word}' should be le=mm, foil=airfoil or inc=deg")
                section[key] = value if key == "airfoil" else _number(value, label)
            out.append(section)
        return out
    raise KeyError(kind)


def _get(data: dict, path: str):
    for key in path.split("."):
        data = data[key]
    return data


def _set(data: dict, path: str, value):
    keys = path.split(".")
    for key in keys[:-1]:
        data = data[key]
    data[keys[-1]] = value


def default_spec() -> dict:
    spec = WingSpec(name="new_wing", airfoil="naca2412", span=600.0, root_chord=300.0, tip_chord=200.0)
    spec.pieces.cuts = [300.0]
    a = spec.aileron  # off until the Ailerons box is ticked
    a.start, a.span, a.chord_start, a.chord_end = 240.0, 300.0, 65.0, 55.0
    data = spec_to_dict(spec)
    data["ribs"].update(copy.deepcopy(RIB_PRESETS["wide"]))
    return data


def rebase(ref, old_dir: Path, new_dir: Path):
    """Keep a relative airfoil path pointing at the same file when the spec moves folders. NACA and library
    names stay as they are."""
    if not ref or is_naca(ref) or Path(ref).is_absolute() or not (old_dir / ref).is_file():
        return ref
    target = (old_dir / ref).resolve()
    try:
        return target.relative_to(new_dir.resolve()).as_posix()
    except ValueError:  # not below the spec's folder: keep it absolute
        return str(target)


class Tooltip:
    colours = ("#ffffe0", "#000000")  # background, text; set by the theme

    def __init__(self, widget, text: str):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _=None):
        if self.tip or not self.text:
            return
        x, y = self.widget.winfo_rootx() + 12, self.widget.winfo_rooty() + self.widget.winfo_height() + 2
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        bg, fg = Tooltip.colours
        tk.Label(self.tip, text=self.text, background=bg, foreground=fg, relief="solid", borderwidth=1,
                 wraplength=320, justify="left", padx=4, pady=2).pack()

    def hide(self, _=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


class ScrollPanel(ttk.Frame):
    """A column that scrolls, by scrollbar or mouse wheel, when the window is too short for it.

    Widgets go in `body`. While everything fits, the body is stretched to the visible height, so a
    widget packed with expand=True (the log) still takes up the spare room. The wheel scrolls the
    panel from anywhere on it, except over a list or text (the log) that can still scroll that way
    itself. Comboboxes and spinboxes leave their value alone and scroll the panel instead.
    """
    TAG = "ScrollPanel"
    STEP = 20  # pixels per scroll unit; a wheel notch is 3 units

    def __init__(self, parent, **body_options):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, width=1, height=1, highlightthickness=0, borderwidth=0,
                                yscrollincrement=self.STEP)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas, **body_options)
        self.item = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.pending = None
        self.watched: set = set()
        self.canvas.bind("<Configure>", self.refit)
        self.body.bind("<Configure>", self.refit)
        for wheel in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_class(self.TAG, wheel, self.wheel)
        self.bind_class(self.TAG, "<FocusIn>", self.reveal)

    def refit(self, _=None):
        """Size the body after any change to the panel or to what is in it (once per idle)."""
        if not self.pending:
            self.pending = self.after_idle(self._fit)

    def _fit(self):
        self.pending = None
        width, height = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        if self.canvas.winfo_reqwidth() != width:
            self.canvas.configure(width=width)  # the pane keeps the width the form asks for
        shown = max(self.canvas.winfo_height(), height)
        self.canvas.itemconfigure(self.item, width=self.canvas.winfo_width(), height=shown)
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), shown))
        self._tag(self.body)

    def _tag(self, widget):
        """Give the panel's widgets the wheel binding, ahead of their own, and watch for size changes."""
        for w in widget.winfo_children():
            if str(w.winfo_toplevel()) != str(self.winfo_toplevel()):
                continue  # tooltips and combobox lists
            tags = w.bindtags()
            if self.TAG not in tags:
                w.bindtags((self.TAG,) + tags)
            if w.master is self.body and w not in self.watched:
                # the body's size is fixed while it fits, so its own <Configure> misses a box growing
                self.watched.add(w)
                w.bind("<Configure>", self.refit, add="+")
            self._tag(w)

    def wheel(self, event):
        if event.num == 4 or event.num == 5:
            notches = 1 if event.num == 5 else -1
        elif event.delta:
            notches = -event.delta / 120 if abs(event.delta) >= 120 else -event.delta  # macOS deltas are small
            notches = int(notches) or (1 if event.delta < 0 else -1)
        else:
            return "break"
        w = event.widget
        if isinstance(w, (tk.Text, tk.Listbox, ttk.Treeview)):
            top, bottom = w.yview()
            if (notches > 0 and bottom < 1) or (notches < 0 and top > 0):
                w.yview_scroll(notches * 3, "units")
                return "break"
        self.canvas.yview_scroll(notches * 3, "units")
        return "break"

    def reveal(self, event):
        """Scroll a widget reached with Tab into view."""
        w = event.widget
        if not isinstance(w, tk.Misc) or str(w.winfo_toplevel()) != str(self.winfo_toplevel()):
            return
        total = int(self.canvas.itemcget(self.item, "height") or 1)
        view = self.canvas.winfo_height()
        if total <= view:
            return
        y = w.winfo_rooty() - self.body.winfo_rooty()
        top = self.canvas.canvasy(0)
        if y < top:
            self.canvas.yview_moveto(y / total)
        elif y + w.winfo_height() > top + view:
            self.canvas.yview_moveto((y + w.winfo_height() - view) / total)


def _rib_segs(ribs: list) -> list:
    """Rib LineStrings in (X, Z) -> line segments in (Z, X) for a LineCollection."""
    return [[(z, x) for x, z in seg.coords] for r in ribs for seg in getattr(r, "geoms", [r])
            if seg.geom_type == "LineString"]


def _shape_patch(polys, **kw) -> PathPatch:
    """Shapely polygons in (X, Z) -> one patch in (Z, X), holes included. One patch draws far faster than
    one per polygon."""
    verts, codes = [], []
    for poly in getattr(polys, "geoms", [polys]):
        if poly.is_empty or poly.geom_type != "Polygon":
            continue
        for ring in [poly.exterior, *poly.interiors]:
            pts = [(z, x) for x, z in ring.coords]
            verts += pts
            codes += [MplPath.MOVETO] + [MplPath.LINETO] * (len(pts) - 2) + [MplPath.CLOSEPOLY]
    return PathPatch(MplPath(verts or [(0, 0)], codes or None), **kw)


_room_memo = None  # (key, SparRoom) of the last preview: rib edits don't move the spar's room
_sections_memo = None  # (key, Wing._cache) of the last preview: see planform.keep_sections


def _room_key(spec: WingSpec) -> str:
    """Everything the spar's room depends on: the spec without its ribs, and the airfoil files as they are."""
    data = spec_to_dict(spec)
    for key in ("name", "ribs", "resolution"):
        data.pop(key)
    return repr((data, str(spec.base_dir), airfoil_files(spec)))


def work_out(spec: WingSpec):
    """Everything the preview shows that takes a while: (wing, planform, spar room)."""
    global _room_memo, _sections_memo
    wing = Wing(spec)
    _sections_memo = keep_sections(wing, _sections_memo)
    key = _room_key(spec)
    room = _room_memo[1] if _room_memo and _room_memo[0] == key else spar_room(wing)
    _room_memo = (key, room)
    return wing, planform(wing), room


class LazyLayout(ConstrainedLayoutEngine):
    """Constrained layout, solved again only when something it depends on has changed: the figure's size, its
    axes, their limits (and so their tick labels), titles or labels. Solving it took a third of a full redraw;
    in between the axes keep their places."""

    def __init__(self):
        super().__init__()
        self.done = None

    def execute(self, fig):
        key = (tuple(fig.bbox.bounds), [(ax, ax.get_xlim(), ax.get_ylim(), ax.get_title(), ax.get_xlabel(),
                                         ax.get_ylabel()) for ax in fig.axes])
        if key != self.done:
            self.done = key
            super().execute(fig)


class PreviewWorker:
    """Works the preview out on a thread of its own, so typing, the slider and the planform tools never wait
    for it. Only the newest spec matters: one handed in while another is being worked on replaces any still
    waiting, and the window drops results for specs it has moved on from."""

    def __init__(self):
        self.cond = threading.Condition()
        self.job = None              # (generation, spec) waiting to be worked on
        self.done: queue.Queue = queue.Queue()  # (generation, (wing, plan, room) or the exception raised)
        threading.Thread(target=self._run, daemon=True).start()

    def submit(self, gen: int, spec: WingSpec):
        with self.cond:
            self.job = (gen, spec)
            self.cond.notify()

    def _run(self):
        while True:
            with self.cond:
                while self.job is None:
                    self.cond.wait()
                gen, spec = self.job
                self.job = None
            try:
                result = work_out(spec)
            except Exception as exc:  # anything the spec or airfoil can raise: the window shows it
                result = exc
            self.done.put((gen, result))


class App:
    def __init__(self, root: tk.Tk, path=None):
        self.root = root
        self.path: Path | None = None
        self.base_dir = Path.cwd()
        self.vars: dict[str, tk.StringVar] = {}
        self.entries: dict[str, ttk.Entry] = {}
        self.fields: dict[str, Field] = {}
        self.data = default_spec()
        self.dirty = False
        self.loading = False
        self.pending = None            # the preview's timer, while the form is ahead of it
        self.settling = None           # the timer ending this burst of typing as an undo step
        self.wing = self.plan = self.room = None
        self.proc = None
        self.log_queue: queue.Queue = queue.Queue()
        self.settings = desktop.Settings()
        self.progress_text = ""  # "[38%] " in the title while a build runs
        self.grid_pattern = "diamond"  # the grid a switch to freehand copies
        self.undo_stack: list = []     # form states (form_state()) before each edit, the latest last
        self.redo_stack: list = []     # form states undone, for redo
        self.settled = None            # the form as it was when the preview last caught up with it
        self.editing = False           # an edit since then is already on the undo stack
        self.drag = None               # rib_editor.Drag while the mouse is down
        self.spar_drag = None          # (hole name, its centre, where the mouse went down) while a hole is dragged
        self.design_drag = None        # (where the mouse went down, the placed design's ribs) while it is dragged
        self.sec = None                # the section on screen
        self.selected = None           # rib_editor.Hit of the rib picked last
        self.overlay: list = []        # artists showing a drag in progress
        self.picked: list = []         # artists highlighting the selected rib
        self.sec_artists: list = []    # the section's shapes, redrawn as the slider moves
        self.z_line = None             # the section's place on the planform
        self.ax_ail = None             # the aileron's own planform, when the view shows wing and aileron apart
        self.bg = None                 # (canvas size, the figure without the artists above), for blitting
        self.worker = PreviewWorker()
        self.gen = self.shown = 0      # preview generations: last handed to the worker, last shown
        self.polling = False
        self.note_after = None         # (ribs lines or None, text): say this once the preview catches up

        root.title("wingcad")
        geometry = self.settings.get("geometry", "1400x880")
        root.geometry(geometry.split("|")[0])
        if geometry.endswith("|zoomed") and sys.platform == "win32":
            root.state("zoomed")
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.native_theme = ttk.Style(root).theme_use()
        self.tk_default = theme.tk_defaults(root)
        self.theme_var = tk.StringVar(value=self.settings.get("theme", "system"))
        self.pal = theme.palette(self.theme_var.get())
        self._style()  # before the widgets, so plain tk ones pick up the colours as they are made
        self._menu()
        self.status = ttk.Label(root, anchor="w", padding=(8, 2))
        self.status.pack(fill="x", side="bottom")
        self._progress_strip(root)
        panes = self.panes = ttk.PanedWindow(root, orient="horizontal")
        panes.pack(fill="both", expand=True)
        self.left = ScrollPanel(panes, padding=6)
        left = self.left.body
        right = ttk.Frame(panes, padding=(0, 6, 6, 6))
        panes.add(self.left, weight=0)
        panes.add(right, weight=1)
        self._form(left)
        self._build_box(left)
        self._log_box(left)
        self._preview(right)

        recent = self.settings.recent
        start = path or (recent[0] if recent else None)  # carry on with the spec from last time
        if not (start and self.open(start)):
            self.fill(self.data)
        self.apply_theme()
        self.theme_var.trace_add("write", lambda *_: self.set_theme())
        self.root.after(100, self._poll_log)
        self.root.after(5000, self._follow_system)

    # ---- layout -----------------------------------------------------------------------------
    def _menu(self):
        """Menu bar drawn by tk itself rather than by Windows, so it follows the dark theme too."""
        self.menubar = tk.Frame(self.root, borderwidth=0, highlightthickness=0)
        self.menubar.pack(fill="x", side="top")
        ttk.Separator(self.root).pack(fill="x", side="top")
        m = self._cascade("File")
        m.add_command(label="New", command=self.new, accelerator="Ctrl+N")
        m.add_command(label="Open...", command=self.open_dialog, accelerator="Ctrl+O")
        self.recent_menu = tk.Menu(m, tearoff=False)
        m.add_cascade(label="Open recent", menu=self.recent_menu)
        m.add_command(label="Import XFLR5...", command=self.import_xflr5)
        m.add_command(label="Save", command=self.save, accelerator="Ctrl+S")
        m.add_command(label="Save as...", command=self.save_as)
        m.add_separator()
        m.add_command(label="Quit", command=self.quit)
        e = self._cascade("Edit")
        e.add_command(label="Undo", command=self.undo, accelerator="Ctrl+Z")
        e.add_command(label="Redo", command=self.redo, accelerator="Ctrl+Y")
        b = self._cascade("Build")
        b.add_command(label="Save and build", command=self.build, accelerator="F5")
        b.add_command(label="Stop", command=self.stop)
        b.add_command(label="Open output folder", command=self.open_out)
        v = self._cascade("Theme")
        for value, text in theme.MODES:
            v.add_radiobutton(label=text, value=value, variable=self.theme_var)
        h = self._cascade("Help")
        h.add_command(label="Open an example...", command=self.open_example)
        h.add_command(label="wingcad on GitHub", command=lambda: desktop.open_url(HOME_URL))
        h.add_command(label="Report a problem...", command=lambda: report_problem(self.root))
        h.add_separator()
        h.add_command(label="Add Start menu and desktop shortcuts", command=self.add_shortcuts)
        h.add_command(label="Open settings and log folder", command=lambda: self._reveal(desktop.settings_dir()))
        h.add_separator()
        h.add_command(label="About wingcad", command=self.about)
        self.root.bind("<Control-n>", lambda e: self.new())
        self.root.bind("<Control-o>", lambda e: self.open_dialog())
        self.root.bind("<Control-s>", lambda e: self.save())
        self.root.bind("<F5>", lambda e: self.build())
        for seq, step in (("<Control-z>", self.undo), ("<Control-y>", self.redo), ("<Control-Z>", self.redo)):
            self.root.bind(seq, lambda e, step=step: step() or "break")
        if self.root.tk.call("tk", "windowingsystem") == "aqua":
            self.root.bind("<Command-z>", lambda e: self.undo() or "break")
            self.root.bind("<Command-Z>", lambda e: self.redo() or "break")
        self._recent_menu()

    def _cascade(self, label: str) -> tk.Menu:
        """One entry of the menu bar and its drop-down menu; Alt + its first letter opens it."""
        button = tk.Menubutton(self.menubar, text=label, relief="flat", borderwidth=0, padx=8, pady=3, underline=0)
        menu = tk.Menu(button, tearoff=False)
        button.configure(menu=menu)
        button.pack(side="left")
        self.root.bind(f"<Alt-{label[0].lower()}>", lambda e: menu.tk_popup(
            button.winfo_rootx(), button.winfo_rooty() + button.winfo_height()))
        return menu

    def _recent_menu(self):
        self.recent_menu.delete(0, "end")
        for path in self.settings.recent:
            self.recent_menu.add_command(label=path, command=lambda p=path: self.confirm_discard() and self.open(p))
        if not self.settings.recent:
            self.recent_menu.add_command(label="(none yet)", state="disabled")

    def _remember(self, path: Path):
        self.settings.add_recent(path)
        self._recent_menu()

    def about(self):
        sw = "found" if self.has_sw else "not found (needs Windows, SolidWorks and pywin32)"
        messagebox.showinfo("About wingcad", f"{version_line()}\nBy {AUTHOR}\n{system_line()}\n\nSTEP export: "
                            f"{'yes' if self.has_step else 'no (STL only)'}\nSolidWorks: {sw}\n\n"
                            f"Settings and error log: {desktop.settings_dir()}\n\n"
                            f"{LICENCE} licence: free to use, change and share, with no warranty. The libraries "
                            "wingcad uses keep their own licences (THIRD-PARTY-NOTICES.txt in the install "
                            f"folder).\n\n{HOME_URL}")

    def open_example(self):
        if not self.confirm_discard():
            return
        folder = desktop.project_dir() / "examples"
        name = filedialog.askopenfilename(title="Open an example wing", initialdir=str(folder if folder.is_dir() else
                                                                                       desktop.project_dir()),
                                          filetypes=[("Wing spec", "*.yaml *.yml"), ("All", "*.*")])
        if name:
            self.open(name)

    def add_shortcuts(self):
        try:
            made = desktop.create_shortcuts()
        except (RuntimeError, OSError) as exc:
            messagebox.showerror("wingcad", f"Could not add the shortcuts:\n{exc}")
            return
        messagebox.showinfo("wingcad", "Added a wingcad shortcut:\n\n" + "\n".join(made)
                            + "\n\nIt opens this window with the spec you had open last.")

    def _var(self, f: Field) -> tk.StringVar:
        if f.path not in self.vars:
            v = tk.StringVar()
            v.trace_add("write", lambda *_: self.changed())
            self.vars[f.path] = v
        self.fields.setdefault(f.path, f)
        return self.vars[f.path]

    def _rows(self, parent, fields, start=0):
        for i, f in enumerate(fields, start):
            lab = ttk.Label(parent, text=f.label)
            lab.grid(row=i, column=0, sticky="w", padx=(0, 8), pady=2)
            entry = self.entries[f.path] = ttk.Entry(parent, textvariable=self._var(f), width=24)
            entry.grid(row=i, column=1, sticky="ew", pady=2)
            self._done_typing_on(entry)
            Tooltip(lab, f.hint)
            Tooltip(entry, f.hint)
            if f.kind in ("airfoil", "optairfoil"):
                b = ttk.Button(parent, text="...", width=3, command=lambda p=f.path: self.pick_airfoil(p))
                b.grid(row=i, column=2, padx=(4, 0))
                Tooltip(b, "Pick an airfoil from the library, or import a .dat file.")
        parent.columnconfigure(1, weight=1)
        return start + len(fields)

    def _form(self, parent):
        nb = self.notebook = ttk.Notebook(parent)
        nb.pack(fill="x")
        for title, fields in (("Wing", WING), ("Pieces", PIECES), ("Advanced", ADVANCED)):
            tab = ttk.Frame(nb, padding=8)
            row = self._rows(tab, fields)
            nb.add(tab, text=title)
            if title == "Pieces":
                self.printer_on = tk.BooleanVar(value=False)
                self.printer_on.trace_add("write", lambda *_: self._printer_toggled())
                c = ttk.Checkbutton(tab, text="Check against my printer", variable=self.printer_on)
                c.grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 2))
                Tooltip(c, "Off: no print height or bed checks.")
                self.printer_frame = ttk.Frame(tab)
                self.printer_frame.grid(row=row + 1, column=0, columnspan=3, sticky="ew")
                b = ttk.Button(self.printer_frame, text="Fit cuts to max print height", command=self.fit_cuts)
                b.grid(row=self._rows(self.printer_frame, PRINTER), column=0, columnspan=2, sticky="w", pady=(8, 0))
                Tooltip(b, "Replaces the cuts with the fewest pieces no taller than Max print height, as even as "
                           "the aileron and servo pocket allow. Each piece's height counts its adjoining section.")
            if title == "Wing":
                nb.add(self._spar_tab(nb), text="Spar")
                nb.add(self._ribs_tab(nb), text="Ribs")
                nb.add(self._aileron_tab(nb), text="Aileron")
                nb.add(self._caps_tab(nb), text="End caps")
        nb.select(0)

    def _aileron_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        row = self._rows(tab, AILERON)
        ttk.Label(tab, text="Hinge line").grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=(6, 0))
        self.hinge = tk.StringVar(value="chords")
        self.hinge.trace_add("write", lambda *_: self.changed(0))
        radios = ttk.Frame(tab)
        radios.grid(row=row, column=1, sticky="w", pady=(6, 0))
        for value, text, hint in HINGE_LINES:
            b = ttk.Radiobutton(radios, text=text, value=value, variable=self.hinge)
            b.pack(anchor="w")
            Tooltip(b, hint)
        ttk.Label(tab, text="Turn ailerons on under Build.", style="Muted.TLabel").grid(
            row=row + 1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self._servo_box(tab).grid(row=row + 2, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        return tab

    def _caps_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        row = self._rows(tab, CAPS)
        ttk.Label(tab, text="Turn end caps on under Build. Sizes measured on the MK3 end caps. The aileron cap goes "
                            "on the servo's end of the aileron (inboard without a servo pocket).",
                  style="Muted.TLabel", wraplength=340, justify="left").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
        return tab

    def _servo_box(self, parent):
        """Servo pocket (guide 1.7): on/off, which end of the cut-out, and its sizes in two columns."""
        box = ttk.LabelFrame(parent, text="Servo pocket", padding=6)
        self.servo_on = tk.BooleanVar(value=False)
        self.servo_on.trace_add("write", lambda *_: self.changed(0))
        on = ttk.Checkbutton(box, text="On, at the", variable=self.servo_on)
        on.grid(row=0, column=0, sticky="w")
        Tooltip(on, "A pocket for the aileron servo in the wing, behind the hinge axle where the aileron cut-out "
                    "ends, open towards the aileron (sizes measured on the MK3 middle part). Needs the ailerons on.")
        self.servo_end = tk.StringVar(value="outboard")
        self.servo_end.trace_add("write", lambda *_: self.changed(0))
        ends = ttk.Frame(box)
        ends.grid(row=0, column=1, columnspan=3, sticky="w")
        for value, text in SERVO_ENDS:
            ttk.Radiobutton(ends, text=text, value=value, variable=self.servo_end).pack(side="left", padx=(0, 6))
        ttk.Label(ends, text="end of the cut-out (sizes in mm)").pack(side="left")
        for i, f in enumerate(SERVO):
            r, c = 1 + i // 2, 2 * (i % 2)
            lab = ttk.Label(box, text=f.label)
            lab.grid(row=r, column=c, sticky="w", padx=(0 if c == 0 else 10, 6), pady=2)
            entry = self.entries[f.path] = ttk.Entry(box, textvariable=self._var(f), width=8)
            entry.grid(row=r, column=c + 1, sticky="ew", pady=2)
            self._done_typing_on(entry)
            Tooltip(lab, f.hint)
            Tooltip(entry, f.hint)
        box.columnconfigure(1, weight=1)
        box.columnconfigure(3, weight=1)
        return box

    def _spar_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        row = self._rows(tab, SPAR)
        self.rear_on = tk.BooleanVar(value=True)
        self.rear_on.trace_add("write", lambda *_: self._rear_toggled())
        ttk.Checkbutton(tab, text="Rear spar (base piece only)", variable=self.rear_on).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(10, 2))
        self.rear_frame = ttk.Frame(tab)
        self.rear_frame.grid(row=row + 1, column=0, columnspan=3, sticky="ew")
        self._rows(self.rear_frame, REAR)
        # the spar is straight: how much room the planform leaves it, refreshed with the preview
        self.room_lbl = ttk.Label(tab, style="Muted.TLabel", wraplength=340, justify="left")
        self.room_lbl.grid(row=row + 2, column=0, columnspan=3, sticky="w", pady=(10, 0))
        return tab

    def _ribs_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        ttk.Label(tab, text="Pattern").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.pattern = tk.StringVar(value="diamond")
        self.pattern.trace_add("write", lambda *_: self._pattern_toggled())
        radios = ttk.Frame(tab)
        radios.grid(row=0, column=1, sticky="w")
        for value, text, hint in PATTERNS:
            b = ttk.Radiobutton(radios, text=text, value=value, variable=self.pattern)
            b.pack(side="left", padx=(0, 8))
            Tooltip(b, hint)
        ttk.Label(tab, text="Start from").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(6, 0))
        presets = ttk.Menubutton(tab, text="Preset")
        menu = self.preset_menu = tk.Menu(presets, tearoff=False)
        for name, text in PRESETS:
            menu.add_command(label=text, command=lambda n=name: self.apply_preset(n))
        presets["menu"] = menu
        presets.grid(row=1, column=1, sticky="w", pady=(6, 0))
        Tooltip(presets, "Fills in every pattern field below; edit them from there. With freehand ribs it "
                         "replaces them with a copy of the preset.")
        self.rib_note = ttk.Label(tab, style="Muted.TLabel", wraplength=330, justify="left")
        self.rib_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        for row, (title, fields) in enumerate((("Grid", RIB_GRID), ("Imported design", RIB_DRAWING),
                                               ("Full depth", RIB_FULL), ("Rib height", RIB_HEIGHT)), 3):
            fr = ttk.LabelFrame(tab, text=title, padding=6)
            fr.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(10, 0))
            n = self._rows(fr, fields)
            if fields is RIB_DRAWING:
                buttons = ttk.Frame(fr)
                buttons.grid(row=n, column=0, columnspan=2, sticky="w", pady=(4, 0))
                b = ttk.Button(buttons, text="Import DXF or SVG...", command=self.import_drawing)
                b.pack(side="left")
                Tooltip(b, "Read a rib design drawn in CAD or a drawing program, top view.")
                ttk.Button(buttons, text="Fit to span", command=self.fit_drawing).pack(side="left", padx=(6, 0))
        tab.columnconfigure(1, weight=1)
        return tab

    def apply_preset(self, name: str):
        values = RIB_PRESETS[name]
        freehand = self.pattern.get() == "freehand"
        if freehand:
            self._push_undo()
        for key, value in values.items():
            if key == "pattern":
                if freehand:
                    self.grid_pattern = value
                else:
                    self.pattern.set(value)
            else:
                f = self.fields["ribs." + key]
                self.vars[f.path].set(to_text(f.kind, value))
        if freehand and self._copy_grid(self.grid_pattern):
            label = next(text for n, text in PRESETS if n == name)
            self.note_after = (None, f"Freehand ribs replaced with a copy of the {label} preset. Ctrl+Z "
                                     "undoes.")
            self._ribs_changed()
        else:
            self._done_typing()  # its fields were filled in as if typed

    def _build_box(self, parent):
        box = ttk.LabelFrame(parent, text="Build", padding=8)
        box.pack(fill="x", pady=(10, 0))
        ttk.Label(box, text="Pieces").grid(row=0, column=0, sticky="w")
        self.pieces_var = tk.StringVar()
        row = ttk.Frame(box)
        row.grid(row=0, column=1, columnspan=2, sticky="w")
        e = ttk.Entry(row, textvariable=self.pieces_var, width=12)
        e.pack(side="left")
        Tooltip(e, "Pieces to build, e.g. 1, 3, A1 (aileron), WC or AC (end caps). Blank: all.")
        ttk.Label(row, text="Wing").pack(side="left", padx=(16, 6))
        self.sides = tk.StringVar(value="right")
        self.sides.trace_add("write", lambda *_: self.changed(0))
        for value, text in (("right", "Right"), ("left", "Left"), ("both", "Both")):
            r = ttk.Radiobutton(row, text=text, value=value, variable=self.sides)
            r.pack(side="left", padx=(0, 6))
            Tooltip(r, "Which wing halves to build. Left half files end in _left.")
        ttk.Label(box, text="Output").grid(row=1, column=0, sticky="w")
        # an STL-only install (no OpenCascade) greys STEP out but keeps it in the saved choice for a full one;
        # SLDPRT is offered only where SolidWorks is installed (and pywin32 with it)
        self.has_step = step_available()
        self.has_sw = solidworks_available()
        self.can_make = {"stl": True, "step": self.has_step, "sldprt": self.has_sw}
        saved = self.settings.get("outputs")
        if not isinstance(saved, list):  # the old one-choice setting
            saved = {"stl+step": ["stl", "step"], "stl+sldprt": ["stl", "sldprt"]}.get(self.settings.get("output"), ["stl"])
        self.saved_outputs = saved
        outputs = ttk.Frame(box)
        outputs.grid(row=1, column=1, columnspan=2, sticky="w", pady=2)
        self.output_vars = {}
        tips = {"stl": "Print files, a few seconds per piece. Each is layer-checked.",
                "step": "For checking in CAD. About 15 min per piece.",
                "sldprt": "SolidWorks part with feature tree. About 3 min per piece. Opens SolidWorks if needed."}
        for kind, text in (("stl", "STL"), ("step", "STEP"), ("sldprt", "SLDPRT")):
            var = self.output_vars[kind] = tk.BooleanVar(value=kind in saved and self.can_make[kind])
            var.trace_add("write", lambda *_: self._save_outputs())
            if kind == "sldprt" and not self.has_sw:
                continue
            c = ttk.Checkbutton(outputs, text=text, variable=var)
            c.pack(side="left", padx=(0, 8))
            if self.can_make[kind]:
                Tooltip(c, tips[kind])
            else:
                c.state(["disabled"])
                Tooltip(c, STEP_MISSING)
        self.ailerons_on = tk.BooleanVar(value=False)
        self.ailerons_on.trace_add("write", lambda *_: self._ailerons_toggled())
        ail = ttk.Checkbutton(outputs, text="Ailerons", variable=self.ailerons_on)
        ail.pack(side="left", padx=(8, 0))
        Tooltip(ail, "Cut out the ailerons and build them as parts A1, A2... Sizes on the Aileron tab.")
        self.caps_on = tk.BooleanVar(value=False)
        self.caps_on.trace_add("write", lambda *_: self.changed(0))
        caps = ttk.Checkbutton(outputs, text="End caps", variable=self.caps_on)
        caps.pack(side="left", padx=(8, 0))
        Tooltip(caps, "Build the wing tip cap (WC) and, with ailerons, the aileron cap (AC). Printed solid, not in "
                      "vase mode. Not built as SLDPRT.")
        ttk.Label(box, text="Output folder").grid(row=2, column=0, sticky="w")
        self.out_var = tk.StringVar()
        e = ttk.Entry(box, textvariable=self.out_var)
        e.grid(row=2, column=1, sticky="ew")
        Tooltip(e, "Where builds are saved. Blank: the out folder next to the spec.")
        ttk.Button(box, text="...", width=3, command=self.pick_out).grid(row=2, column=2, padx=(4, 0))
        ttk.Label(box, text="Build name").grid(row=3, column=0, sticky="w")
        self.build_name = tk.StringVar()
        e = ttk.Entry(box, textvariable=self.build_name)
        e.grid(row=3, column=1, sticky="ew", pady=2)
        Tooltip(e, "Subfolder for this build, holding the parts, the spec and its airfoils. Blank: the spec name.")
        buttons = ttk.Frame(box)
        buttons.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        save_btn = ttk.Button(buttons, text="Save spec", command=self.save)
        save_btn.pack(side="left")
        Tooltip(save_btn, "Save the spec without building (Ctrl+S).")
        self.build_btn = ttk.Button(buttons, text="Save and build", command=self.build)
        self.build_btn.pack(side="left", padx=(4, 0))
        Tooltip(self.build_btn, "Save the spec and build (F5).")
        self.stop_btn = ttk.Button(buttons, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        b = ttk.Button(buttons, text="Open folder", command=self.open_out)
        b.pack(side="left")
        Tooltip(b, "Open the build folder.")
        b = ttk.Button(buttons, text="View part", command=self.view_part)
        b.pack(side="left", padx=(4, 0))
        Tooltip(b, "Show the selected piece in 3D, layer by layer. Problems show in red.")
        box.columnconfigure(1, weight=1)
        cols = (("piece", "Piece", 50), ("stl", "STL", 52), ("check", "Layer check", 96), ("fit", "Printer", 90),
                ("step", "STEP", 110), ("sldprt", "SLDPRT", 70))
        self.results = ttk.Treeview(box, columns=[c for c, _, _ in cols], show="headings", height=3,
                                    selectmode="browse")
        self.results.bind("<Double-1>", lambda _: self.view_part())
        Tooltip(self.results, "Double-click a piece to see it in 3D and go through its print layers.")
        for c, text, width in cols:
            self.results.heading(c, text=text, anchor="w")
            self.results.column(c, width=width, minwidth=width, stretch=c in ("step", "sldprt"))
        self.results.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.results.grid_remove()  # shown from the first build on: a row per piece

    def _progress_strip(self, root):
        """Across the bottom while building: what the build is doing, a bar and the clock."""
        self.strip = ttk.Frame(root, padding=(8, 4, 8, 0))
        self.stage_lbl = ttk.Label(self.strip)
        self.stage_lbl.pack(side="left")
        self.clock_lbl = ttk.Label(self.strip, style="Muted.TLabel")
        self.clock_lbl.pack(side="right")
        self.bar = ttk.Progressbar(self.strip, maximum=1000)
        self.bar.pack(side="left", fill="x", expand=True, padx=10)
        self.build_state = BuildState()
        self.started = 0.0
        self.stopping = False
        self.last_line = ""

    def _preview(self, parent):
        top = ttk.Frame(parent)
        top.pack(fill="x")
        ttk.Label(top, text="Section at span (mm)").pack(side="left")
        self.z_var = tk.DoubleVar(value=10.0)
        self.z_scale = ttk.Scale(top, from_=0, to=600, variable=self.z_var, command=lambda *_: self.draw_section())
        self.z_scale.pack(side="left", fill="x", expand=True, padx=6)
        self.z_text = tk.StringVar()
        self.z_entry = ttk.Spinbox(top, textvariable=self.z_text, width=7, from_=0, to=600, increment=5,
                                   command=self._z_typed)
        self.z_entry.pack(side="left")
        self.z_entry.bind("<Return>", self._z_typed)
        self.z_entry.bind("<KP_Enter>", self._z_typed)
        self.z_entry.bind("<FocusOut>", self._z_typed)
        Tooltip(self.z_entry, "Span position of the section in mm from the root.")
        self.view_var = tk.StringVar(value=self.settings.get("view", "together"))
        for value, text in (("apart", "Apart"), ("together", "Together")):
            b = ttk.Radiobutton(top, text=text, value=value, variable=self.view_var, command=self._view_changed)
            b.pack(side="right", padx=(6, 0))
            Tooltip(b, "Ailerons: Together draws the aileron over the wing's planform. Apart draws the wing "
                       "with its cut-out and the aileron as a part of its own.")
        ttk.Label(top, text="Aileron").pack(side="right", padx=(12, 0))

        tools = ttk.Frame(parent)
        tools.pack(fill="x", pady=(4, 0))
        ttk.Label(tools, text="Planform").pack(side="left", padx=(0, 6))
        self.edit_tool = tk.StringVar(value="section")
        for value, text, hint in TOOLS:
            b = ttk.Radiobutton(tools, text=text, value=value, variable=self.edit_tool)
            b.pack(side="left", padx=(0, 6))
            Tooltip(b, hint)
        undo = ttk.Button(tools, text="Undo", command=self.undo)
        undo.pack(side="left", padx=(6, 0))
        Tooltip(undo, "Undoes the last change: any field, tick box, rib or dragged hole (Ctrl+Z; Ctrl+Y redoes).")
        self.tools_hint = ttk.Label(tools, style="Muted.TLabel")
        self.tools_hint.pack(side="left", padx=(10, 0))

        self.fig = Figure(figsize=(9, 6.5), dpi=100, layout=LazyLayout())
        self._axes(False)
        self.canvas = FigureCanvasTkAgg(self.fig, master=parent)
        self.toolbar = None
        self._toolbar()
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.canvas.mpl_connect("button_press_event", self._press)
        self.canvas.mpl_connect("motion_notify_event", self._motion)
        self.canvas.mpl_connect("button_release_event", self._release)
        self.canvas.mpl_connect("key_press_event", self._key)
        self.canvas.mpl_connect("draw_event", self._on_draw)

    def _axes(self, apart: bool):
        """Planform over section, or, with the aileron apart, the wing's planform, the aileron's and the section."""
        self.fig.clear()
        self.sec_artists, self.picked, self.overlay, self.z_line = [], [], [], None  # gone with the axes
        if apart:
            x0, _, x1, _ = self.plan.outline.bounds
            a0 = min(sp.shape.bounds[0] for sp in self.plan.surfaces)
            a1 = max(sp.shape.bounds[2] for sp in self.plan.surfaces)
            gs = self.fig.add_gridspec(3, 1, height_ratios=[1.25, 0.15 + 1.25 * (a1 - a0) / (x1 - x0), 1])
            self.ax_ail = self.fig.add_subplot(gs[1])
        else:
            gs = self.fig.add_gridspec(2, 1, height_ratios=[1.25, 1])
            self.ax_ail = None
        self.ax_plan = self.fig.add_subplot(gs[0])
        self.ax_sec = self.fig.add_subplot(gs[-1])

    def _view_changed(self):
        self.settings.set("view", self.view_var.get())
        if self.plan:
            self.redraw()

    def _toolbar(self):
        """The plot toolbar picks light or dark icons when it is made, so it is remade on a theme change."""
        if self.toolbar:
            self.toolbar.destroy()
            self.toolbar = None
            # the old icons are Tk images in a reference cycle: free them here, on the window's thread. Left to
            # a later garbage collection they can be freed on the preview thread, and Tk crashes the program.
            gc.collect()
        self.toolbar = NavigationToolbar2Tk(self.canvas, self.canvas.get_tk_widget().master, pack_toolbar=False)
        self.toolbar.update()
        plot = self.canvas.get_tk_widget()
        self.toolbar.pack(fill="x", **({"before": plot} if plot.winfo_manager() else {}))

    # ---- theme ------------------------------------------------------------------------------
    def set_theme(self):
        self.settings.set("theme", self.theme_var.get())
        self.apply_theme()

    def _follow_system(self):
        """In "Same as Windows" mode, switch when the Windows setting changes."""
        if self.theme_var.get() == "system" and theme.palette("system") != self.pal:
            self.apply_theme()
        self.root.after(5000, self._follow_system)

    def _style(self):
        p = self.pal
        theme.style_ttk(self.root, p, self.native_theme)
        colours = theme.tk_colours(p, self.tk_default)
        theme.style_tk_defaults(self.root, colours)
        style = ttk.Style(self.root)
        style.configure("Error.TLabel", foreground=p.error)
        style.configure("Ok.TLabel", foreground=p.ok)
        style.configure("Muted.TLabel", foreground=p.muted)
        Tooltip.colours = (p.tip_bg, p.tip_fg)
        self.root.configure(background=p.bg if p.dark else colours["background"])
        if hasattr(self, "left"):
            self.left.canvas.configure(background=p.bg if p.dark else colours["background"])
        return colours

    def apply_theme(self):
        self.pal = theme.palette(self.theme_var.get())
        c = self._style()
        self.log.configure(background=c["textbackground"], foreground=c["textforeground"],
                           insertbackground=c["textinsertbackground"])
        self.results.tag_configure("fail", foreground=self.pal.error)
        bar_bg = self.pal.bg if self.pal.dark else c["background"]
        self.menubar.configure(background=bar_bg)
        menus = []
        for button in self.menubar.winfo_children():
            button.configure(background=bar_bg, foreground=c["foreground"], activebackground=c["activebackground"],
                             activeforeground=c["activeforeground"], highlightbackground=bar_bg)
            menus += [w for w in button.winfo_children() if isinstance(w, tk.Menu)]
        while menus:
            m = menus.pop()
            m.configure(background=c["menubackground"], foreground=c["menuforeground"],
                        activebackground=c["menuactivebackground"], activeforeground=c["menuactiveforeground"],
                        selectcolor=c["menuselectcolor"])
            menus += [w for w in m.winfo_children() if isinstance(w, tk.Menu)]
        self.preset_menu.configure(background=c["menubackground"], foreground=c["menuforeground"],
                                   activebackground=c["menuactivebackground"],
                                   activeforeground=c["menuactiveforeground"])
        self._toolbar()
        self.root.update_idletasks()
        theme.dark_title_bar(self.root, self.pal.dark)
        if self.plan:
            self.redraw()

    def _log_box(self, parent):
        """Build log under the Build box, filling the rest of the left column (the column scrolls when short)."""
        box = ttk.LabelFrame(parent, text="Log", padding=4)
        box.pack(fill="both", expand=True, pady=(10, 0))
        self.log = tk.Text(box, width=48, height=8, wrap="char", font=("Consolas", 9), state="disabled")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

    # ---- form <-> spec ----------------------------------------------------------------------
    def fill(self, data: dict):
        self.loading = True
        try:
            self.data = data
            for path, var in self.vars.items():
                f = self.fields[path]
                try:
                    value = _get(data, path)
                except (KeyError, TypeError):  # rear spar fields when there is no rear spar
                    value = _get(default_spec(), path)
                var.set(to_text(f.kind, value))
            self.rear_on.set(data["spar"]["rear"] is not None)
            self.printer_on.set(any(data["pieces"].get(k) for k in PRINTER_KEYS))
            self.ailerons_on.set(bool(data.get("aileron", {}).get("enabled")))
            self.hinge.set(data.get("aileron", {}).get("hinge_line", "chords"))
            self.servo_on.set(bool(data.get("servo", {}).get("enabled")))
            self.servo_end.set(data.get("servo", {}).get("end", "outboard"))
            self.caps_on.set(bool(data.get("caps", {}).get("enabled")))
            self.sides.set(data["pieces"].get("sides", "right"))
            self.pattern.set(data["ribs"]["pattern"])
            if data["ribs"]["pattern"] != "freehand":
                self.grid_pattern = data["ribs"]["pattern"]
            self.undo_stack, self.redo_stack, self.selected = [], [], None
            self._rear_toggled()
            self._printer_toggled()
            self._pattern_toggled()
        finally:
            self.loading = False
        self.settled, self.editing = self.form_state(), False
        self.dirty = False
        self._title()
        self.refresh()

    def collect(self, pattern: str = None) -> WingSpec:
        """The spec in the form; `pattern` overrides the rib pattern."""
        data = default_spec()
        rear = self.rear_on.get()
        for path, var in self.vars.items():
            f = self.fields[path]
            try:
                value = from_text(f.kind, var.get(), f.label)
            except ValueError:
                if (rear or not path.startswith("spar.rear.")) and (self.printer_on.get() or path not in PRINTER_PATHS):
                    raise
                value = _get(data, path)  # disabled rear spar or printer fields
            _set(data, path, value)
        if not rear:
            data["spar"]["rear"] = None
        if not self.printer_on.get():  # typed values stay in the form, greyed out, but don't reach the spec
            data["pieces"].update(dict.fromkeys(PRINTER_KEYS))
        data["ribs"]["pattern"] = pattern or self.pattern.get()
        for key in RIB_DATA:  # freehand ribs, edited in the planform, and the imported design
            if key in self.data["ribs"]:
                data["ribs"][key] = copy.deepcopy(self.data["ribs"][key])
        data["aileron"]["enabled"] = self.ailerons_on.get()
        data["aileron"]["hinge_line"] = self.hinge.get()
        data["servo"]["enabled"] = self.servo_on.get()
        data["servo"]["end"] = self.servo_end.get()
        data["caps"]["enabled"] = self.caps_on.get()
        data["pieces"]["sides"] = self.sides.get()
        spec = _build(WingSpec, data)
        spec.base_dir = self.base_dir
        validate(spec)
        return spec

    def changed(self, pause: int = TYPING_PAUSE):
        """The form changed: preview it once `pause` ms pass with no more typing, 0 when none is coming (a click).
        Typing ends an undo step only after UNDO_PAUSE, so the quicker preview doesn't split a word into steps."""
        if self.loading:
            return
        if not self.editing and self.settled is not None and self.form_state() != self.settled:
            self._push_undo(self.settled)  # the form before this burst of typing (or drag, or click)
        self.dirty = True
        self._title()
        if self.pending:
            self.root.after_cancel(self.pending)
        if self.settling:
            self.root.after_cancel(self.settling)
            self.settling = None
        if pause:
            self.pending = self.root.after(pause, lambda: self.refresh(settle=False))
            self.settling = self.root.after(UNDO_PAUSE, self._settle)
        else:
            self.pending = self.root.after_idle(self.refresh)

    def _settle(self):
        self.settling = None
        self.settled, self.editing = self.form_state(), False  # the next edit is a new undo step

    def _done_typing_on(self, entry):
        for event in ("<Return>", "<KP_Enter>", "<FocusOut>"):
            entry.bind(event, self._done_typing, add="+")

    def _done_typing(self, _=None):
        """Enter, leaving a field or a preset: no more typing is coming, so preview the form now."""
        if self.pending:
            self.root.after_cancel(self.pending)
            self.refresh()

    def _rear_toggled(self):
        state = "normal" if self.rear_on.get() else "disabled"
        for w in self.rear_frame.winfo_children():
            try:
                w.configure(state=state)
            except tk.TclError:
                pass
        self.changed(0)

    def _printer_toggled(self):
        state = "normal" if self.printer_on.get() else "disabled"
        for w in self.printer_frame.winfo_children():
            try:
                w.configure(state=state)
            except tk.TclError:
                pass
        self.changed(0)

    def _show_chord_end(self, wing):
        """Chord at end is an input only with the hinge line through both chords; otherwise the hinge line
        fixes it, so show the measured value, read-only."""
        entry = self.entries["aileron.chord_end"]
        if self.hinge.get() == "chords":
            entry.configure(state="normal")
            return
        if wing.ail:
            self.loading = True  # not an edit
            try:
                self.vars["aileron.chord_end"].set(f"{wing.ail.chords()[1]:.1f}")
            finally:
                self.loading = False
        entry.configure(state="readonly")

    def _ailerons_toggled(self):
        if self.loading:
            return
        try:
            num = {k: from_text("float", self.vars[k].get() or "0", k)
                   for k in ("span", "root_chord", "tip_chord", "aileron.span")}
        except ValueError:
            num = None
        if self.ailerons_on.get() and num and not num["aileron.span"] and num["span"] > 0:
            # first time on: an aileron over the middle half of the span, a quarter of the chord deep
            span = num["span"]
            chord = lambda z: num["root_chord"] + (num["tip_chord"] - num["root_chord"]) * z / span  # noqa: E731
            start, length = round(0.4 * span), round(0.5 * span)
            for key, value in (("start", start), ("span", length), ("chord_start", round(0.25 * chord(start))),
                               ("chord_end", round(0.25 * chord(start + length)))):
                self.vars["aileron." + key].set(to_text("float", float(value)))
        self.changed(0)

    def _pattern_toggled(self):
        new = self.pattern.get()
        if not self.loading and new != self.data["ribs"]["pattern"]:
            old = self.data["ribs"]["pattern"]
            if new == "imported" and not self.data["ribs"].get("drawing_lines") and not self.data["ribs"].get(
                    "drawing_discs"):
                self.loading = True
                try:
                    self.pattern.set(old)  # until a design is read
                finally:
                    self.loading = False
                self.root.after_idle(self.import_drawing)
                return
            if new == "freehand":
                depth = len(self.undo_stack)
                self._push_undo(self.settled)  # the pattern box has changed already: the form before the click
                if self.data["ribs"].get("lines"):
                    self.note_after = (None, "Freehand")
                elif not self._copy_grid(old):
                    del self.undo_stack[depth:]
                    self.pattern.set(old)
                    return
            self.data["ribs"]["pattern"] = new
        if new != "freehand":
            self.grid_pattern = new
        self.selected = None
        self._rib_fields()
        self.changed(0)

    def _rib_fields(self):
        """Grid fields are greyed out for freehand ribs; the note says what the pattern takes from where."""
        freehand = self.pattern.get() == "freehand"
        self.tools_hint.configure(text="Right click to delete, Ctrl+Z to undo" if freehand else
                                  "Move drags the design; other tools switch to freehand"
                                  if self.pattern.get() == "imported" else "Editing ribs here switches to freehand")
        for path in GRID_ONLY:
            self.entries[path].configure(state="disabled" if freehand else "normal")
        self.entries["ribs.wall"].configure(state="normal" if self.pattern.get() == "honeycomb" else "disabled")
        for f in RIB_DRAWING:
            self.entries[f.path].configure(state="normal" if self.pattern.get() == "imported" else "disabled")
        if self.pattern.get() == "imported":
            for path in GRID_ONLY:
                self.entries[path].configure(state="disabled")
            try:
                note = imported_note(self._drawing())
            except Exception as exc:  # noqa: BLE001 - a half-typed field
                note = f"Imported rib design: {exc}"
            self.rib_note.configure(text=note[0].upper() + note[1:] + ". Editing ribs in the planform switches to "
                                    "freehand, starting from a copy of it.")
        elif freehand:
            r = self.data["ribs"]
            n, m = len(r.get("lines", [])), len(r.get("pillar_discs", []))
            self.rib_note.configure(text=f"{n} rib{'s' * (n != 1)} and {m} full-depth disc{'s' * (m != 1)}, "
                                         "edited in the planform with the tools above it. The grid fields are "
                                         "only used by the presets.")
        else:
            self.rib_note.configure(text="Editing ribs in the planform (tools above it) switches to freehand, "
                                         "starting from a copy of this grid.")

    def _title(self):
        name = self.path.name if self.path else "untitled"
        self.root.title(f"{self.progress_text}{'*' if self.dirty else ''}{name} - wingcad")

    def fit_cuts(self):
        try:
            spec = self.collect()
        except ValueError as exc:
            self.say(f"Fix the spec first: {exc}", error=True)
            return
        limit = spec.pieces.max_print_height
        if not limit:
            self.say("Enter your printer's build height in Max print height first.", error=True)
            return
        try:
            cuts = fit_cuts(spec, limit)
        except ValueError as exc:
            self.say(f"Could not fit the cuts: {exc}", error=True)
            return
        self.vars["pieces.cuts"].set(to_text("floats", cuts))
        self.say(f"{len(cuts) + 1} pieces of at most {limit:g} mm: cuts at {to_text('floats', cuts) or 'none'} mm.")

    def say(self, text: str, error: bool = False):
        self.status.configure(text=text, style="Error.TLabel" if error else "TLabel")

    # ---- preview ----------------------------------------------------------------------------
    def refresh(self, wait: bool = False, settle: bool = True):
        """Bring the preview up to the form: worked out in the background (the window carries on meanwhile),
        or straight away with `wait`. `settle` ends the undo step (typing ends it later: see changed)."""
        self.pending = None
        if settle:
            if self.settling:
                self.root.after_cancel(self.settling)
                self.settling = None
            self.settled, self.editing = self.form_state(), False  # the next edit is a new undo step
        try:
            spec = self.collect()
        except Exception as exc:  # anything the spec can raise: show it, keep the old preview
            self._failed(exc)
            return
        self.gen += 1
        if wait:
            try:
                result = work_out(spec)
            except Exception as exc:
                result = exc
            self._show_preview(self.gen, result)
            return
        self.worker.submit(self.gen, spec)
        if not self.polling:
            self.polling = True
            self.root.after(15, self._poll_preview)

    def _poll_preview(self):
        try:
            while True:
                self._show_preview(*self.worker.done.get_nowait())
        except queue.Empty:
            pass
        self.polling = self.shown != self.gen
        if self.polling:
            self.root.after(15, self._poll_preview)

    def _catch_up(self):
        """Before an edit that starts from the previewed wing: bring the preview up to the form, now."""
        if self.pending:  # typed changes not handed over yet
            self.root.after_cancel(self.pending)
            self.refresh(wait=True)
            return
        while self.shown != self.gen:  # the worker has the form as it is: wait for it rather than start again
            try:
                self._show_preview(*self.worker.done.get(timeout=30))
            except queue.Empty:
                self.refresh(wait=True)

    def _failed(self, exc: Exception):
        self.note_after = None
        self.say(str(exc), error=True)
        if self.overlay:  # a rib drag the form turned down
            self._clear_overlay()
            self._blit()

    def _show_preview(self, gen: int, result):
        if gen <= self.shown:  # older than what is on screen
            return
        self.shown = gen
        if gen != self.gen:  # the form has moved on: its preview is on the way
            return
        if isinstance(result, Exception):
            self._failed(result)
            return
        wing, plan, room = result
        spec = wing.spec
        self.wing, self.plan, self.room = wing, plan, room
        self.room_lbl.configure(text=room.describe(spec), style="Muted.TLabel" if room.ok else "Error.TLabel")
        self._show_chord_end(wing)
        self.z_scale.configure(to=spec.span)
        self.z_entry.configure(to=spec.span)
        if self.z_var.get() > spec.span:
            self.z_var.set(spec.span)
        n = len(spec.pieces.cuts) + 1
        if not room.ok:
            self.say(room.describe(spec) + " Builds stop until it fits.", error=True)
        else:
            r = spec.ribs
            ratio = max(r.front_pitch, r.rear_pitch) / min(r.front_pitch, r.rear_pitch)
            meet = "" if r.pattern in ("freehand", "imported") or abs(ratio - round(ratio)) < 1e-6 else (
                " Front and rear column spacing are not multiples of each other, so not every diagonal "
                "meets one across the node column.")
            if r.pattern == "honeycomb" and ratio != 1:
                meet = " The front and rear honeycombs meet on a spanwise rib along the node column."
            pattern = next(text for value, text, _ in PATTERNS if value == r.pattern).lower()
            if r.pattern == "imported":
                self._rib_fields()  # the note gives the design's size at today's scale
            self.say(f"{spec.name}: {spec.span:g} mm span, {n} piece{'s' if n > 1 else ''}, {pattern} ribs. "
                     f"Click the planform to move the section.{meet}")
        if self.note_after:
            lines, text = self.note_after
            self.note_after = None
            if lines is None or spec.ribs.lines == lines:  # the edit the note is about made it in
                self.say(text)
        self.redraw()

    def redraw(self):
        """Draw the whole preview again (a new spec, a new theme or the aileron view)."""
        apart = self.view_var.get() == "apart" and bool(self.plan.surfaces)
        if apart != (self.ax_ail is not None):
            self._axes(apart)
        self.draw_plan()
        if self.ax_ail is not None:
            self.draw_aileron_plan()
        self._section_axes()
        self.draw_section(blit=False)
        self.canvas.draw_idle()

    # ---- blitting: the section, its line on the planform and rib drags are drawn on top of a saved
    # picture of the rest, so moving them redraws a few artists instead of the whole figure ----------
    def _animated(self) -> list:
        return [a for a in [self.z_line, self.ax_sec.title, *self.sec_artists, *self.picked, *self.overlay] if a]

    def _on_draw(self, _=None):
        """After every full redraw (a new preview, a resize, pan or zoom): keep the picture, then put the
        moving parts back on top."""
        self.bg = (self.canvas.get_width_height(), self.canvas.copy_from_bbox(self.fig.bbox))
        for a in self._animated():
            self.fig.draw_artist(a)

    def _blit(self):
        if self.bg is None or self.bg[0] != self.canvas.get_width_height():
            self.canvas.draw_idle()  # no picture yet, or the window was resized: a full redraw is on its way
            return
        self.canvas.restore_region(self.bg[1])
        for a in self._animated():
            self.fig.draw_artist(a)
        self.canvas.blit(self.fig.bbox)

    def draw_plan(self):
        ax, plan, p = self.ax_plan, self.plan, self.pal
        ax.clear()
        self.overlay = []  # cleared with the axes
        # add_artist rather than add_patch: working out a patch's data limits is slow, and the outline's
        # bounds give them straight away
        x0, z0, x1, z1 = plan.outline.bounds
        ax.update_datalim([(z0, x0), (z1, x1)])
        apart = self.ax_ail is not None
        outline, full, ribs = plan.outline, plan.full_depth, plan.ribs
        if apart:  # the wing on its own: cut back to the coves
            notch = unary_union([sp.notch for sp in plan.surfaces])
            outline, full = outline.difference(notch), full.difference(notch)
            ribs = [g for g in (r.difference(notch) for r in ribs) if not g.is_empty]
        ax.add_artist(_shape_patch(outline, facecolor=p.wing_fill, edgecolor=p.wing_edge, lw=0.8))
        ax.add_artist(_shape_patch(full, facecolor=p.full_depth, alpha=0.35, lw=0))
        for z0, z1 in plan.adjoining:
            ax.axvspan(z0, z1, facecolor="none", hatch="///", edgecolor=p.hatch, lw=0)
        ax.add_collection(LineCollection(_rib_segs(ribs), colors=p.wing_edge, linewidths=0.5))
        for c in plan.cuts:
            ax.axvline(c, color=p.spar, ls="--", lw=1)
        span = self.wing.spec.span
        thin = self.room.max_span is not None and self.room.max_span < span
        if thin:  # where the front spar has less than min_wall
            ax.axvspan(self.room.max_span, span, facecolor=p.error, alpha=0.2, lw=0)
        for sp in plan.surfaces:
            if not apart:
                ax.add_artist(_shape_patch(sp.shape, facecolor=p.aileron_fill, alpha=0.25, edgecolor=p.aileron_edge,
                                           lw=1))
                a = sp.shape.bounds
                for c in sp.cuts:
                    ax.plot([c, c], [a[0], a[2]], color=p.aileron_edge, ls="--", lw=1)
                (xa, za), (xb, zb) = sp.axle  # the axle through it, between the sockets
                ax.plot([za, zb], [xa, xb], color=p.spar, lw=1)
            if sp.servo is not None:
                x0, x1, z0, z1 = sp.servo
                ax.add_artist(Rectangle((z0, x0), z1 - z0, x1 - x0, facecolor=p.hole_fill, edgecolor=p.spar, lw=1))
        for name, x, z0, z1, d in plan.holes:
            ax.fill_between([z0, z1], x - d / 2, x + d / 2, color=p.spar, alpha=0.18, lw=0)
            ax.plot([z0, z1], [x, x], color=p.spar, lw=1)
        self.z_line = ax.axvline(self.z_var.get(), color=p.section_z, lw=1.2, animated=True)
        self.picked = []  # cleared with the axes
        self._draw_selection()
        ax.set_aspect("equal")
        ax.invert_yaxis()
        ax.set_xlabel("span from root (mm)")
        ax.set_ylabel("chord (mm, LE up)")
        ax.set_title("Planform: ribs, full depth (orange), adjoining sections (hatched), cuts (red dashes)"
                     + (", aileron (purple)" if plan.surfaces and not apart else "")
                     + (", aileron cut-out and axle sockets" if apart else "")
                     + (", servo pocket" if any(sp.servo for sp in plan.surfaces) else "")
                     + (", spar wall too thin (red)" if thin else ""), fontsize=9)
        ax.autoscale_view()
        ax.set_autoscale_on(False)  # a rib being dragged past the wing doesn't rescale the view
        self._colour_axes(ax)

    def draw_aileron_plan(self):
        """The aileron as a part of its own: ribs, full depth, splits and the axle through it."""
        ax, plan, p = self.ax_ail, self.plan, self.pal
        ax.clear()
        adj = self.wing.spec.pieces.adjoining_length
        for sp, s in zip(plan.surfaces, self.wing.surfaces):
            x0, z0, x1, z1 = sp.shape.bounds
            ax.update_datalim([(z0, x0), (z1, x1)])
            ax.add_artist(_shape_patch(sp.shape, facecolor=p.wing_fill, edgecolor=p.aileron_edge, lw=0.8))
            ax.add_artist(_shape_patch(sp.full, facecolor=p.full_depth, alpha=0.35, lw=0))
            for c in sp.cuts:
                ax.axvspan(c, c + adj, facecolor="none", hatch="///", edgecolor=p.hatch, lw=0)
                ax.axvline(c, color=p.aileron_edge, ls="--", lw=1)
            ax.add_collection(LineCollection(_rib_segs(sp.ribs), colors=p.wing_edge, linewidths=0.5))
            a = s.aileron
            (xa, za), (xb, zb) = sp.axle
            xs = [xa + (z - za) / (zb - za) * (xb - xa) for z in (a.start, a.end)]
            d = s.axle_hole
            ax.fill_between([a.start, a.end], [x - d / 2 for x in xs], [x + d / 2 for x in xs], color=p.spar,
                            alpha=0.18, lw=0)
            ax.plot([a.start, a.end], xs, color=p.spar, lw=1)
        ax.set_aspect("equal")
        ax.set_xlim(self.ax_plan.get_xlim())
        ax.invert_yaxis()
        ax.set_ylabel("chord (mm)")
        ax.set_title(f"Aileron: ribs, full depth (orange), splits (dashes), axle (red)",
                     fontsize=9)
        ax.autoscale_view(scalex=False)
        self._colour_axes(ax)

    def _section_axes(self):
        """The section's axes, framed to take in every section of the wing, so the view holds still while
        the slider moves and only the section itself is redrawn."""
        ax = self.ax_sec
        ax.clear()
        self.sec_artists = []  # cleared with the axes
        x0, y0, x1, y1 = self.plan.frame
        pad = 0.03 * (x1 - x0)
        ax.set_xlim(x0 - pad, x1 + pad)
        ax.set_ylim(y0 - pad, y1 + pad)
        ax.set_aspect("equal")
        ax.set_autoscale_on(False)
        ax.set_title(" ", fontsize=9)
        ax.title.set_animated(True)  # says where the section is: changes with it
        self._colour_axes(ax)

    def draw_section(self, blit: bool = True):
        if not self.plan:
            return
        z = float(self.z_var.get())
        self.z_text.set(f"{round(z, 1):g}")
        if self.z_line is not None:
            self.z_line.set_xdata([z, z])
        ax, p = self.ax_sec, self.pal
        for a in self.sec_artists:
            a.remove()
        s = self.sec = section(self.wing, z, self.plan)
        def shape(poly, **kw):  # add_artist: no data limits to work out, the frame is fixed
            art.append(ax.add_artist(MplPolygon(np.asarray(poly.exterior.coords), closed=True, **kw)))
        art = []
        shape(s.outline, facecolor=p.wing_fill, edgecolor=p.wing_edge, lw=0.8)
        if not s.adjoining:
            for g in getattr(s.inset, "geoms", [s.inset]):
                if not g.is_empty:
                    art += ax.plot(*g.exterior.xy, color=p.inset, lw=0.6, ls=":")
            split = s.split.intersection(s.outline.buffer(2))
            for g in getattr(split, "geoms", [split]):
                if g.geom_type == "LineString":
                    art += ax.plot(*g.xy, color=p.section_z, lw=0.6, ls="--")
            art.append(ax.add_collection(LineCollection([sl.coords for sl in s.slits], colors=p.wing_edge,
                                                        linewidths=1.2), autolim=False))
        for h in s.holes:
            art.append(ax.add_artist(Circle(h.center, h.diameter / 2, facecolor=p.hole_fill, edgecolor=p.spar, lw=1)))
            if not s.adjoining:
                top = s.outline.bounds[3]
                art += ax.plot([h.center[0]] * 2, [h.center[1] + h.diameter / 2, top], color=p.spar, lw=0.8)
        if s.pocket is not None:
            shape(s.pocket, facecolor=p.hole_fill, edgecolor=p.spar, lw=1)
        if s.aileron is not None:
            shape(s.aileron, facecolor=p.aileron_section, edgecolor=p.aileron_edge, lw=0.8)
            if s.aileron_slits:
                art.append(ax.add_collection(LineCollection([sl.coords for sl in s.aileron_slits],
                                                            colors=p.wing_edge, linewidths=1.2), autolim=False))
            for h in s.aileron_holes:
                art.append(ax.add_artist(Circle(h.center, h.diameter / 2, facecolor=p.hole_fill, edgecolor=p.spar,
                                                lw=1)))
                if s.aileron_slits:  # the axle's slit up to the top skin, as on the spar
                    top = s.aileron.intersection(LineString([(h.center[0], h.center[1]), (h.center[0], 1e4)]))
                    art += ax.plot([h.center[0]] * 2, [h.center[1] + h.diameter / 2, top.bounds[3]], color=p.spar,
                                   lw=0.8)
        for a in art:
            a.set_animated(True)
        self.sec_artists = art
        where = "adjoining section, no ribs" if s.adjoining else "ribs, rib height dotted, camber split dashed"
        ax.title.set_text(f"Section at {z:.0f} mm, piece {s.piece + 1} ({where}); drag a spar hole to move it")
        if blit:
            self._blit()

    def _colour_axes(self, ax):
        p = self.pal
        self.fig.set_facecolor(p.plot_bg)
        ax.set_facecolor(p.plot_bg)
        ax.tick_params(colors=p.text)
        for spine in ax.spines.values():
            spine.set_edgecolor(p.grid)
        for label in (ax.title, ax.xaxis.label, ax.yaxis.label):
            label.set_color(p.text)

    def _z_typed(self, _=None):
        """A position typed (or stepped) in the box next to the slider."""
        try:
            z = float(self.z_text.get().replace(",", "."))
        except ValueError:
            self.say(f"Section at span: '{self.z_text.get()}' is not a number", error=True)
            return
        if self.wing:
            z = min(max(z, 0.0), self.wing.spec.span)
        self.z_var.set(z)
        self.draw_section()

    def _move_section(self, z: float):
        self.z_var.set(min(max(z, 0.0), self.wing.spec.span))
        self.draw_section()

    # ---- freehand rib editing in the planform ---------------------------------------------------
    def _panning(self) -> bool:
        """The plot toolbar's pan or zoom is on: the mouse belongs to it."""
        mode = self.toolbar.mode if self.toolbar else ""
        return bool(getattr(mode, "value", mode))

    def _mm_per_px(self, ax=None) -> float:
        a, b = (ax or self.ax_plan).transData.inverted().transform([(0, 0), (1, 0)])
        return math.dist(a, b)

    def _edit_ribs(self) -> dict:
        """The ribs the planform edits: the freehand ribs, or a freehand copy of the grid (kept only if an
        edit is made)."""
        r = self.data["ribs"]
        if r["pattern"] == "freehand":  # as last edited, whether or not the preview shows them yet
            try:
                bands = from_text("bands", self.vars["ribs.pillar_bands"].get(), "Bands")
            except ValueError:
                bands = self.wing.spec.ribs.pillar_bands
            return copy.deepcopy({"lines": r.get("lines", []), "pillar_discs": r.get("pillar_discs", []),
                                  "pillar_bands": bands})
        self._catch_up()  # the grid comes from the previewed wing
        r = self.wing.spec.ribs
        lines, discs = grid_as_freehand(self.wing, r.pattern)
        return {"lines": lines, "pillar_discs": discs, "pillar_bands": copy.deepcopy(r.pillar_bands)}

    def _copy_grid(self, pattern: str) -> bool:
        """Replace the freehand ribs with a copy of the grid the form describes."""
        try:
            lines, discs = grid_as_freehand(Wing(self.collect(pattern)), pattern)
        except Exception as exc:
            self.say(f"Could not copy the grid into freehand ribs: {exc}", error=True)
            return False
        self.data["ribs"]["lines"], self.data["ribs"]["pillar_discs"] = lines, discs
        return True

    # ---- an imported rib design -----------------------------------------------------------------------------
    def _drawing(self) -> SimpleNamespace:
        """The imported design as the form has it (raises ValueError on a half-typed field)."""
        r = self.data["ribs"]
        values = {f.path.split(".")[1]: from_text(f.kind, self.vars[f.path].get(), f.label) for f in RIB_DRAWING}
        return SimpleNamespace(drawing_file=r.get("drawing_file", ""), drawing_lines=r.get("drawing_lines", []),
                               drawing_discs=r.get("drawing_discs", []), **values)

    def import_drawing(self):
        """Read a DXF or SVG rib design and switch the ribs to it, 1:1 with its top left corner at the root's
        leading edge (scaled to the span when it is far off the wing's size)."""
        name = filedialog.askopenfilename(title="Import a rib design",
                                          filetypes=[("Rib design", "*.dxf *.svg"), ("DXF", "*.dxf"),
                                                     ("SVG", "*.svg"), ("All", "*.*")])
        if not name:
            return
        try:
            d = read_drawing(name)
        except (OSError, ValueError) as exc:
            self.say(f"Could not import the rib design: {exc}", error=True)
            return
        self._catch_up()
        span = self.wing.spec.span
        width, _ = drawing_size(d["lines"], d["discs"])
        scale = 1.0 if width <= 0 or 0.5 <= width / span <= 2 else span / width
        self._push_undo()
        self.loading = True
        try:
            self.data["ribs"].update(drawing_file=d["file"], drawing_lines=d["lines"], drawing_discs=d["discs"],
                                     pattern="imported")
            for path, value in (("ribs.drawing_scale", round(scale, 4)), ("ribs.drawing_z", 0.0),
                                ("ribs.drawing_x", round(self.wing.airfoil_outline(0.0).bounds[0], 1))):
                self.vars[path].set(to_text("float", value))
            self.pattern.set("imported")
            self.grid_pattern = "imported"
        finally:
            self.loading = False
        note = f"Imported {d['file']}"
        if scale != 1.0:
            note += f", scaled {scale:.3g}x to fit the {span:g} mm span ({width:.0f} mm wide as drawn)"
        if d["skipped"]:
            note += f". Not read: {', '.join(d['skipped'])}"
        self.note_after = (None, note + ". Ctrl+Z undoes.")
        self.selected = None
        self._ribs_changed()

    def fit_drawing(self):
        width, _ = drawing_size(self.data["ribs"].get("drawing_lines", []), self.data["ribs"].get("drawing_discs", []))
        if self.pattern.get() != "imported" or width <= 0:
            self.say("Import a rib design first.", error=True)
            return
        self._catch_up()
        self.vars["ribs.drawing_scale"].set(to_text("float", round(self.wing.spec.span / width, 4)))
        self.vars["ribs.drawing_z"].set(to_text("float", 0.0))

    def _toggles(self) -> list:
        """The form's tick boxes and choices that are not fields."""
        return [self.rear_on, self.ailerons_on, self.hinge, self.servo_on, self.servo_end, self.caps_on, self.sides,
                self.pattern, self.printer_on]

    def form_state(self) -> tuple:
        """Everything an edit can change, as typed: every field, the tick boxes, the freehand ribs."""
        r = self.data["ribs"]
        return (tuple((path, var.get()) for path, var in self.vars.items()), tuple(v.get() for v in self._toggles()),
                copy.deepcopy({key: r[key] for key in RIB_DATA if key in r}), self.grid_pattern)

    def _push_undo(self, state=None):
        """Remember the form (as it is now, or `state`) before an edit."""
        state = self.form_state() if state is None else state
        if not self.undo_stack or self.undo_stack[-1] != state:
            self.undo_stack.append(state)
            del self.undo_stack[:-UNDO_DEPTH]
        self.redo_stack.clear()
        self.editing = True

    def undo(self):
        self._step(self.undo_stack, self.redo_stack, "Undone.", "Nothing to undo.")

    def redo(self):
        self._step(self.redo_stack, self.undo_stack, "Redone.", "Nothing to redo.")

    def _step(self, take: list, give: list, done: str, nothing: str):
        now = self.form_state()
        while take and take[-1] == now:
            take.pop()
        if not take:
            self.say(nothing)
            return
        give.append(now)
        values, toggles, ribs, grid = state = take.pop()
        self.loading = True  # not new edits
        try:
            for path, value in values:
                if path in self.vars:
                    self.vars[path].set(value)
            for var, value in zip(self._toggles(), toggles):
                var.set(value)
            self.data["ribs"].update(copy.deepcopy(ribs), pattern=self.pattern.get())
            self.grid_pattern = grid
            self.selected = None
            self._rear_toggled()
            self._printer_toggled()
            self._pattern_toggled()
        finally:
            self.loading = False
        self.settled, self.editing = state, False
        self.dirty = True
        self._title()
        if self.pending:
            self.root.after_cancel(self.pending)
        self.note_after = (None, done)
        self.refresh()

    def _ribs_changed(self):
        """Preview a rib edit straight away (no waiting for the typing pause)."""
        self._rib_fields()
        self.changed()
        if self.pending:
            self.root.after_cancel(self.pending)
        self.refresh()

    def _commit(self, ribs: dict, note: str = ""):
        self._push_undo()
        if self.data["ribs"]["pattern"] != "freehand":
            note = "Switched to freehand ribs, starting from a copy of the grid. " + note
            self.loading = True
            try:
                self.pattern.set("freehand")
            finally:
                self.loading = False
        self.data["ribs"].update(pattern="freehand", lines=ribs["lines"], pillar_discs=ribs["pillar_discs"])
        self.loading = True
        try:
            self.vars["ribs.pillar_bands"].set(to_text("bands", ribs["pillar_bands"]))
        finally:
            self.loading = False
        if note:
            self.note_after = (ribs["lines"], note)  # said once the preview shows the edit
        self._ribs_changed()

    def _press(self, event):
        if event.inaxes is self.ax_sec and event.button == 1 and self.sec and not self._panning():
            self._spar_press(event)
            return
        if event.inaxes is not self.ax_plan or event.xdata is None or not self.wing or self._panning():
            return
        tool, p = self.edit_tool.get(), (event.ydata, event.xdata)  # the planform is drawn as (Z, X)
        if tool == "section" and event.button == 1:
            self._move_section(event.xdata)
            return
        if self.pending:  # typed changes first: the edit starts from them
            self._catch_up()
        if tool == "move" and event.button == 1 and self.data["ribs"]["pattern"] == "imported":
            self._design_press(p, event.xdata)
            return
        ribs, tol = self._edit_ribs(), EDIT_TOL * self._mm_per_px()
        hit = rib_editor.hit(ribs, p, tol)
        if event.button == 3 or (tool == "erase" and event.button == 1):
            if hit:
                self.selected = None
                self._commit(rib_editor.delete(ribs, hit), f"Deleted a {rib_editor.describe(hit)}.")
            return
        if event.button != 1:
            return
        if tool == "move":
            if hit is None or (hit.kind == "band" and hit.part == "mid"):
                self._move_section(event.xdata)
                return
            self.selected = hit if hit.kind == "line" else None
            self._draw_selection()
        try:
            radius = from_text("float", self.vars["ribs.pillar_node_radius"].get(), "")
        except ValueError:
            radius = self.wing.spec.ribs.pillar_node_radius
        self.drag = rib_editor.Drag(ribs, tool, p, tol, hit, radius)
        self._show_drag(self.drag.apply(self.drag.last))

    def _motion(self, event):
        if self.design_drag:
            if event.inaxes is self.ax_plan and event.xdata is not None:
                self._design_show((event.ydata, event.xdata))
            return
        if self.spar_drag:
            if event.inaxes is self.ax_sec and event.xdata is not None:
                self._spar_show(event)
            return
        if not self.drag or event.inaxes is not self.ax_plan or event.xdata is None:
            return
        self.drag.last = (event.ydata, event.xdata)
        self._show_drag(self.drag.apply(self.drag.last))
        if self.drag.note:
            self.say(self.drag.note, error=True)

    def _release(self, event):
        if self.design_drag:
            self._design_release(event)
            return
        if self.spar_drag:
            self._spar_release(event)
            return
        drag, self.drag = self.drag, None
        if not drag:
            return
        if event.inaxes is self.ax_plan and event.xdata is not None:
            drag.last = (event.ydata, event.xdata)
        ribs = drag.apply(drag.last)
        if ribs == drag.base:
            self._clear_overlay()
            self._blit()
            return
        # the drawn edit stays on top until the preview with it in is drawn
        if drag.tool == "rib":
            self.selected = rib_editor.Hit("line", len(ribs["lines"]) - 1, "mid")
        names = {"rib": "Added a rib.", "disc": "Added a full-depth disc.", "band": "Added a full-depth band.",
                 "move": f"Moved a {rib_editor.describe(drag.hit)}." if drag.hit else ""}
        self._commit(ribs, " ".join(filter(None, [names[drag.tool], drag.note])))

    def _key(self, event):
        if event.key == "delete" and self.selected and self.data["ribs"]["pattern"] == "freehand":
            ribs, hit = self._edit_ribs(), self.selected
            self.selected = None
            if hit.index < len(ribs["lines"]):
                self._commit(rib_editor.delete(ribs, hit), "Deleted a rib.")

    def _draw_selection(self):
        """Highlight the rib picked last, with its ends."""
        for a in self.picked:
            a.remove()
        self.picked = []
        r = self.data["ribs"]
        lines = r.get("lines", []) if r["pattern"] == "freehand" else []
        if self.selected and self.selected.index < len(lines):
            x0, z0, x1, z1 = lines[self.selected.index]
            self.picked = self.ax_plan.plot([z0, z1], [x0, x1], color=self.pal.select, lw=2, marker="o", ms=4,
                                            animated=True)

    # ---- the imported design dragged around the wing in the planform -----------------------------------
    def _design_press(self, p, z: float):
        """Start moving the whole imported design when the mouse goes down on it (inside its outline, give or
        take a few pixels); elsewhere the click moves the section."""
        lines, discs, _ = place(self.wing.spec.ribs)
        xs = [v for l in lines for v in (l[0], l[2])] + [x + s * r for x, _, r in discs for s in (-1, 1)]
        zs = [v for l in lines for v in (l[1], l[3])] + [z_ + s * r for _, z_, r in discs for s in (-1, 1)]
        tol = EDIT_TOL * self._mm_per_px()
        if not xs or not (min(xs) - tol <= p[0] <= max(xs) + tol and min(zs) - tol <= p[1] <= max(zs) + tol):
            self._move_section(z)
            return
        self.design_drag = (p, lines, discs)
        self._design_show(p)

    def _design_shift(self, p) -> tuple[float, float]:
        start = self.design_drag[0]
        return round(p[0] - start[0], 1), round(p[1] - start[1], 1)

    def _design_show(self, p):
        """Draw the design where the mouse has taken it, on top of the planform."""
        _, lines, discs = self.design_drag
        dx, dz = self._design_shift(p)
        self._clear_overlay()
        colour = self.pal.select
        self.overlay.append(self.ax_plan.add_collection(LineCollection(
            [[(z0 + dz, x0 + dx), (z1 + dz, x1 + dx)] for x0, z0, x1, z1 in lines], colors=colour, linewidths=1.5)))
        for x, z, r in discs:
            self.overlay.append(self.ax_plan.add_artist(Circle((z + dz, x + dx), r, facecolor="none",
                                                               edgecolor=colour, lw=1.5)))
        for a in self.overlay:
            a.set_animated(True)
        self._blit()

    def _design_release(self, event):
        p = (event.ydata, event.xdata) if event.inaxes is self.ax_plan and event.xdata is not None else None
        dx, dz = self._design_shift(p) if p else (0.0, 0.0)
        self.design_drag = None
        if not dx and not dz:
            self._clear_overlay()
            self._blit()
            return
        try:
            x0 = from_text("float", self.vars["ribs.drawing_x"].get(), "")
            z0 = from_text("float", self.vars["ribs.drawing_z"].get(), "")
        except ValueError:
            x0, z0 = self.wing.spec.ribs.drawing_x, self.wing.spec.ribs.drawing_z
        x, z = round(x0 + dx, 1), round(z0 + dz, 1)
        self.vars["ribs.drawing_x"].set(to_text("float", x))  # the overlay stays until the preview catches up
        self.vars["ribs.drawing_z"].set(to_text("float", z))
        self.note_after = (None, f"Moved the imported design: top edge {x:g} mm behind the front spar, left edge "
                                 f"{z:g} mm from the root (the Ribs tab holds the new values). Ctrl+Z undoes.")
        self._ribs_changed()

    # ---- spar holes dragged in the section view --------------------------------------------------
    def _spar_press(self, event):
        if self.pending:  # typed changes first: the drag starts from them
            self._catch_up()
        q = np.array([event.xdata, event.ydata])
        tol = EDIT_TOL * self._mm_per_px(self.ax_sec)
        for h in self.sec.holes:
            if h.name in ("front_spar", "rear_spar") and math.dist(h.center, q) <= h.diameter / 2 + tol:
                self.spar_drag = (h.name, np.array(h.center), q, h.diameter)
                self._spar_show(event)
                return

    def _spar_shift(self, event) -> np.ndarray:
        """How far the hole has moved: along the section's chord line or square to it, whichever the mouse went
        further (Shift: both), so one of x/c and y/c changes at a time. The rear spar only moves along the root
        chord line, as its offset does."""
        name, _, start, _ = self.spar_drag
        d = np.array([event.xdata, event.ydata]) - start
        if name == "rear_spar":
            u = _rot(np.array([[1.0, 0.0]]), self.wing.spec.incidence(0.0))[0]
            return u * float(d @ u)
        if "shift" in (event.key or ""):
            return d
        inc = self.wing.spec.incidence(float(self.z_var.get()))
        along = _rot(d[None], -inc)[0]  # in the chord's own directions
        along[np.argmin(np.abs(along))] = 0.0
        return _rot(along[None], inc)[0]

    def _spar_values(self, shift: np.ndarray) -> dict:
        """The fields (path: value) that put the dragged hole `shift` mm from where it was, rounded."""
        name = self.spar_drag[0]
        spec = self.wing.spec
        if name == "rear_spar":
            u = _rot(np.array([[1.0, 0.0]]), spec.incidence(0.0))[0]
            return {"spar.rear.offset": round(spec.spar.rear.offset + float(shift @ u), 1)}
        cf, hf = self.wing.spar_moved(float(self.z_var.get()), shift)
        out = {"spar.chord_fraction": round(cf, 4)}
        across = _rot(shift[None], -spec.incidence(float(self.z_var.get())))[0][1]
        if abs(across) > 1e-9 or spec.spar.height_fraction is not None:  # along the chord: stays on the camber line
            out["spar.height_fraction"] = round(hf, 4)
        return out

    def _spar_show(self, event):
        name, centre, _, diameter = self.spar_drag
        shift = self._spar_shift(event)
        self._clear_overlay()
        ax, colour = self.ax_sec, self.pal.select
        c = centre + shift
        self.overlay.append(ax.add_artist(Circle(c, diameter / 2, facecolor="none", edgecolor=colour, lw=1.5)))
        self.overlay += ax.plot([centre[0], c[0]], [centre[1], c[1]], color=colour, lw=1, ls="--")
        for a in self.overlay:
            a.set_animated(True)
        self._blit()
        values = ", ".join(f"{self.fields[k].label} {v:g}" for k, v in self._spar_values(shift).items())
        self.say(f"{values}. Drags along the chord or square to it; hold Shift to move both ways.")

    def _spar_release(self, event):
        name = self.spar_drag[0]
        shift = self._spar_shift(event) if event.inaxes is self.ax_sec and event.xdata is not None else np.zeros(2)
        values = self._spar_values(shift) if shift.any() else {}
        self.spar_drag = None
        self._clear_overlay()
        self._blit()
        for path, value in values.items():
            self.vars[path].set(to_text(self.fields[path].kind, value))
        if values:
            what = "rear spar" if name == "rear_spar" else "front spar"
            self.say(f"Moved the {what}: " + ", ".join(f"{self.fields[k].label} {v:g}" for k, v in values.items())
                     + ". The fields on the Spar tab hold the new values.")

    def _clear_overlay(self):
        for a in self.overlay:
            a.remove()
        self.overlay = []

    def _show_drag(self, ribs: dict):
        """Draw the rib, disc or band being edited on top of the planform."""
        self._clear_overlay()
        d, ax, colour = self.drag, self.ax_plan, self.pal.select
        kind = {"rib": "line", "disc": "disc", "band": "band"}.get(d.tool) or (d.hit.kind if d.hit else None)
        key = {"line": "lines", "disc": "pillar_discs", "band": "pillar_bands"}.get(kind)
        too_short = d.tool != "move" and key and len(ribs[key]) == len(d.base.get(key, []))  # nothing added yet
        if key and ribs[key] and not too_short:
            item = ribs[key][d.hit.index if d.tool == "move" else len(ribs[key]) - 1]
            if kind == "line":
                x0, z0, x1, z1 = item
                self.overlay += ax.plot([z0, z1], [x0, x1], color=colour, lw=2, marker="o", ms=4)
            elif kind == "disc":
                x, z, r = item
                self.overlay.append(ax.add_artist(Circle((z, x), r, facecolor="none", edgecolor=colour, lw=1.5)))
            else:
                lo, hi = item
                hi = self.plan.outline.bounds[2] if hi is None else hi
                self.overlay.append(ax.axhspan(lo, hi, facecolor=colour, alpha=0.2, edgecolor=colour))
            for a in self.overlay:
                a.set_animated(True)
        self._blit()

    # ---- files ------------------------------------------------------------------------------
    def confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel("wingcad", "Save changes to the current spec?")
        if answer is None:
            return False
        return self.save() if answer else True

    def new(self):
        if self.confirm_discard():
            self.path, self.base_dir = None, Path.cwd()
            self.fill(default_spec())

    def open_dialog(self):
        if not self.confirm_discard():
            return
        name = filedialog.askopenfilename(title="Open wing spec", filetypes=[("Wing spec", "*.yaml *.yml"), ("All", "*.*")])
        if name:
            self.open(name)

    def open(self, path) -> bool:
        path = Path(path)
        try:
            spec = load_spec(path)
        except Exception as exc:
            messagebox.showerror("wingcad", f"Could not open {path.name}:\n{exc}")
            return False
        self.path, self.base_dir = path, path.parent
        self.fill(spec_to_dict(spec))
        self._remember(path)
        return True

    def import_xflr5(self):
        """A new spec from an XFLR5 wing or plane XML export: the geometry from XFLR5, the rest wingcad's
        defaults. Airfoils next to the XML are found by themselves; any others are asked for."""
        from .xflr5 import pick_wing, read_xflr5, spec_from_xflr5
        if not self.confirm_discard():
            return
        name = filedialog.askopenfilename(title="Import XFLR5 wing or plane (XML export)",
                                          filetypes=[("XFLR5 XML export", "*.xml"), ("All", "*.*")])
        if not name:
            return
        xml, foils, which = Path(name), [], None
        try:
            wings = read_xflr5(xml)
            if len(wings) > 1:
                main = pick_wing(wings)
                others = [w for w in wings if w is not main]
                if not messagebox.askyesno("wingcad", f"{xml.name} holds {len(wings)} wings. Import the main wing, "
                                           f"{main.name}?\n\nNo: import {others[0].name} ({others[0].kind}) instead."):
                    which = others[0].name
            while True:
                try:
                    data, notes = spec_from_xflr5(xml, foils, which, base=default_spec())
                    break
                except FileNotFoundError as exc:
                    picked = filedialog.askopenfilenames(
                        title="Airfoil .dat files for the XFLR5 wing", initialdir=str(xml.parent),
                        filetypes=[("Airfoil", "*.dat"), ("All", "*.*")])
                    if not picked:
                        raise
                    foils += list(picked)
        except (ValueError, FileNotFoundError) as exc:
            messagebox.showerror("wingcad", f"Could not import {xml.name}:\n\n{exc}")
            return
        self.path, self.base_dir = None, xml.parent
        self.fill(data)
        self.dirty = True  # not saved anywhere yet
        self._title()
        self._log("".join(f"{note}\n" for note in notes), clear=True)
        self.say(f"Imported {xml.name}: save the spec to keep it")

    def save(self) -> bool:
        if self.path is None:
            return self.save_as()
        return self._write(self.path)

    def save_as(self) -> bool:
        name = filedialog.asksaveasfilename(title="Save wing spec", defaultextension=".yaml",
                                            initialdir=str(self.base_dir),
                                            initialfile=f"{self.vars['name'].get() or 'wing'}.yaml",
                                            filetypes=[("Wing spec", "*.yaml *.yml")])
        return self._write(Path(name)) if name else False

    def _write(self, path: Path) -> bool:
        try:
            spec = self.collect()
        except Exception as exc:
            messagebox.showerror("wingcad", f"The spec has an error, not saved:\n{exc}")
            return False
        spec.airfoil = rebase(spec.airfoil, self.base_dir, path.parent)
        spec.tip_airfoil = rebase(spec.tip_airfoil, self.base_dir, path.parent)
        for section in spec.sections:
            section.airfoil = rebase(section.airfoil, self.base_dir, path.parent)
        data = spec_to_dict(spec)
        path.write_text(dump_spec(data, "wing spec written by wingcad-gui"), encoding="utf-8")
        self.path, self.base_dir = path, path.parent
        undo, redo = self.undo_stack, self.redo_stack
        self.fill(data)
        self.undo_stack, self.redo_stack = undo, redo  # saving is not an edit: undo still reaches back past it
        self._remember(path)
        self.say(f"Saved {path}")
        return True

    def pick_airfoil(self, path_key: str):
        def number(path):
            try:
                return float(self.vars[path].get())
            except ValueError:
                return None
        tip = path_key == "tip_airfoil"
        root_ref = self.vars["airfoil"].get().strip()
        ctx = foilpicker.Context(
            field="Tip" if tip else "Root", chord=number("tip_chord" if tip else "root_chord"),
            spar_fraction=number("spar.chord_fraction"), spar_height=number("spar.height_fraction"),
            spar_diameter=(number("spar.rod") or 0) + (number("print_thickness") or 0) or None,
            other=root_ref if tip else self.vars["tip_airfoil"].get().strip(), base_dir=self.base_dir)
        current = self.vars[path_key].get().strip()
        foilpicker.AirfoilPicker(self.root, self.pal, ctx, current, self.vars[path_key].set)

    # ---- build ------------------------------------------------------------------------------
    def out_dir(self) -> Path:
        """The build folder: <output folder>/<build name>."""
        base = Path(self.out_var.get().strip()) if self.out_var.get().strip() else self.base_dir / "out"
        name = self.build_name.get().strip() or self.vars["name"].get().strip() or "wing"
        return (self.base_dir / base / name).resolve()  # base_dir only applies when base is relative

    def pick_out(self):
        name = filedialog.askdirectory(title="Output folder", initialdir=str(self.base_dir))
        if name:
            self.out_var.set(name)

    def open_out(self):
        if not self._build_name_ok():
            return
        out = self.out_dir()
        if not out.exists():
            self.say(f"{out} does not exist yet: build first", error=True)
        else:
            self._reveal(out)

    @staticmethod
    def _reveal(folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(folder)  # noqa: S606 - opens Explorer
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])

    def _build_name_ok(self) -> bool:
        bad = set(self.build_name.get()) & set('\\/:*?"<>|')
        if bad:
            self.say(f"Build name: leave out {' '.join(sorted(bad))}, it names one folder", error=True)
        return not bad

    def build(self):
        if self.proc or not self._build_name_ok():
            return
        try:  # the preview may not have caught up with the last edit
            spec = self.collect()
            room = spar_room(Wing(spec))
        except Exception as exc:
            self.say(str(exc), error=True)
            return
        if not room.ok:
            self.say(room.describe(spec) + " Not building.", error=True)
            return
        # the piece numbers first: nothing is saved or written for a build that can't start
        count, pieces = len(spec.pieces.cuts) + 1, []  # the spec as built, not the preview, which may lag behind
        for piece in self.pieces_var.get().replace(",", " ").split():
            if piece.upper() in ("WC", "AC"):  # end cap
                if piece.upper() not in {n for n, _ in cap_parts(Wing(spec))}:
                    self.say(f"Pieces: no {piece.upper()}: " + ("the end caps are off" if not spec.caps.enabled
                                                                 else "the aileron cap needs the ailerons on"), error=True)
                    return
                pieces += ["--piece", piece.upper()]
                continue
            if piece[:1] in "aA" and piece[1:].isdigit():  # aileron part
                parts = len(aileron_layout(spec))
                if not 1 <= int(piece[1:]) <= parts:
                    self.say(f"Pieces: '{piece}' is not an aileron part, "
                             + (f"this wing has A1 to A{parts}" if parts else "the ailerons are off"), error=True)
                    return
                pieces += ["--piece", piece.upper()]
                continue
            if not piece.isdigit() or not 1 <= int(piece) <= count:
                self.say(f"Pieces: '{piece}' is not a piece number, this wing has 1 to {count}", error=True)
                return
            pieces += ["--piece", piece]
        kinds = self.outputs()
        if not kinds:
            self.say("Tick at least one output: STL, STEP" + (" or SLDPRT" if self.has_sw else ""), error=True)
            return
        if not self.save():
            return
        out = self.out_dir()
        if out.exists() and any(out.iterdir()) and not messagebox.askyesno(
                "wingcad", f"{out} already holds a build. Replace its files? Parts that haven't changed are kept."):
            return
        try:
            snapshot = snapshot_spec(self.collect(), out)
        except OSError as exc:
            self.say(f"Could not write the build folder: {exc}", error=True)
            return
        cmd = [sys.executable, "-u", "-m", "wingcad", "build", str(snapshot), "--out", str(out), "--progress"] + pieces
        if "stl" not in kinds:
            cmd += ["--no-stl"]
        if "step" in kinds:
            cmd += ["--step", "-v"]
        if "sldprt" in kinds:
            cmd += ["--sldprt"]
        shown = (["stl", "check"] + (["fit"] if printer_set(spec.pieces) else [])) if "stl" in kinds else []
        self.results["displaycolumns"] = ["piece"] + shown + [k for k in ("step", "sldprt") if k in kinds]
        self._log(f"> {' '.join(c for c in cmd[3:] if c != '--progress')}\n", clear=True)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        # find this wingcad even when it is run from a checkout, not installed
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH")]))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                     errors="replace", cwd=str(self.base_dir), creationflags=flags, env=env)
        self.stopping = False
        self.last_line = ""
        self.build_state = BuildState()
        self.started = time.time()
        self.results.delete(*self.results.get_children())
        self.results.grid_remove()
        self.build_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.strip.pack(fill="x", side="bottom", before=self.panes)
        self._show_progress()
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self._tick()

    def _reader(self, proc):
        for line in proc.stdout:
            self.log_queue.put(line)
        self.log_queue.put(proc.wait())

    def _poll_log(self):
        changed = False
        try:
            while True:
                item = self.log_queue.get_nowait()
                if isinstance(item, int):
                    self._finished(item)
                    changed = False
                    continue
                ev = parse(item)
                if ev is None:
                    self._log(item)
                    if item.strip():
                        self.last_line = item.strip()
                else:
                    self.build_state.feed(ev)
                    if ev["event"] in ("check", "file", "start", "fit"):
                        self._show_results()
                    changed = True
        except queue.Empty:
            pass
        if changed:
            self._show_progress()
        self.root.after(100, self._poll_log)

    def _tick(self):
        """Once a second while building: keeps the clock running through the long STEP stages."""
        if self.proc:
            self._show_progress()
            self.root.after(1000, self._tick)

    def _show_progress(self):
        st = self.build_state
        f = st.fraction
        elapsed = time.time() - self.started
        self.stage_lbl.configure(text=st.describe(), style="TLabel")
        self.bar.configure(value=f * 1000)
        left = time_left(elapsed, f)
        self.clock_lbl.configure(text=f"{clock(elapsed)} elapsed" + (f", {left}" if left else ""))
        self.progress_text = f"[{f:.0%}] "
        self._title()

    def _show_results(self):
        st = self.build_state
        self.results.delete(*self.results.get_children())
        if not st.results:
            self.results.grid_remove()
            return
        for n, r in st.results.items():
            todo = lambda stage: "..." if self.proc and stage in st.stages else "-"  # noqa: E731
            stl = ("kept" if r.get("stl_kept") else f"{r['stl']:.0f} s") if "stl" in r else todo("stl")
            check = {True: "pass", False: "FAIL"}.get(r.get("check"), todo("check"))
            if "step" in r:
                step = ("kept" if r.get("step_kept") else clock(r["step"])) + (
                    f", {r['missing']} slit bits missing" if r.get("missing") else "")
            else:
                step = todo("step-cut")
            sw = ("kept" if r.get("sldprt_kept") else clock(r["sldprt"])) if "sldprt" in r else todo("sldprt")
            fit = {True: r.get("fit_how", "").replace("turned ", "turn ").replace(" deg", "°"),
                   False: "too big"}.get(r.get("fit"), todo("stl"))
            self.results.insert("", "end", values=(n, stl, check, fit, step, sw),
                                tags=("fail",) if r.get("check") is False or r.get("fit") is False else ())
        self.results.configure(height=min(max(len(st.results), 1), 5))
        self.results.grid()

    def view_part(self):
        st = self.build_state
        pieces = list(st.results)
        sel = self.results.selection()
        if sel:
            n = pieces[self.results.index(sel[0])]
        else:
            n = next(iter(st.check_failed), pieces[0] if pieces else None)
        path = st.results.get(n, {}).get("stl_path") if n is not None else None
        if not path or not Path(path).is_file():
            self.say("Build the STL first: View part shows a piece from the last build.", error=True)
            return
        from .viewer import PartViewer
        try:
            PartViewer(self.root, path, self.pal)
        except Exception as exc:  # an unreadable file
            self.say(f"Could not show {Path(path).name}: {exc}", error=True)

    def _finished(self, code: int):
        st, elapsed = self.build_state, time.time() - self.started
        self.proc = None
        self.progress_text = ""
        self._title()
        self.build_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self._show_results()
        if self.stopping:
            text, error = f"Stopped after {clock(elapsed)}.", True
        elif code == 0:
            text, error = f"Done in {clock(elapsed)}: {self._made()}, output in {self.out_dir()}", False
            self.bar.configure(value=1000)
        elif st.check_failed:
            pieces = ", ".join(map(str, st.check_failed))
            text, error = (f"Layer check failed on piece {pieces} (details in the log; double-click its row to "
                           f"see the layers). {self._made()} anyway, in {clock(elapsed)}."), True
        else:
            text, error = f"Build failed after {clock(elapsed)}: {self.last_line or f'exit code {code}'}", True
        self._log(f"\n{text}\n")
        self.stage_lbl.configure(text=text, style="Error.TLabel" if error else "Ok.TLabel")
        self.clock_lbl.configure(text="")
        self._notify()

    def outputs(self) -> list[str]:
        """The ticked outputs this install can make: "stl", "step", "sldprt"."""
        return [k for k, v in self.output_vars.items() if v.get() and self.can_make[k]]

    def _save_outputs(self):
        # an output this install can't make stays in the saved choice, for an install that can
        self.saved_outputs = [k for k, v in self.output_vars.items()
                              if (v.get() if self.can_make[k] else k in self.saved_outputs)]
        self.settings.set("outputs", self.saved_outputs)

    def _made(self) -> str:
        r = self.build_state.results.values()
        stl, step, sw = (sum(kind in x for x in r) for kind in ("stl", "step", "sldprt"))
        parts = [f"{stl} STL" if stl else "", f"{step} STEP" if step else "", f"{sw} SLDPRT" if sw else ""]
        return " and ".join(p for p in parts if p) + " written" if stl or step or sw else "nothing written"

    def _notify(self):
        """A long build just ended: beep, and flash the taskbar button if the window is in the background."""
        self.root.bell()
        if sys.platform == "win32" and self.root.focus_displayof() is None:
            try:
                import ctypes
                ctypes.windll.user32.FlashWindow(int(self.root.wm_frame(), 16), True)
            except Exception:
                pass

    def _log(self, text: str, clear: bool = False):
        self.log.configure(state="normal")
        if clear:
            self.log.delete("1.0", "end")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def stop(self):
        if self.proc:
            self.stopping = True
            end_build(self.proc)
            self._log("\nstopping...\n")

    def quit(self):
        if self.proc and not messagebox.askyesno("wingcad", "A build is running. Stop it and quit?"):
            return
        if not self.confirm_discard():
            return
        if self.proc:
            end_build(self.proc)
        zoomed = sys.platform == "win32" and self.root.state() == "zoomed"
        self.settings.set("geometry", self.root.geometry() + ("|zoomed" if zoomed else ""))
        self.root.destroy()


def end_build(proc):
    """Stop a build with everything it started: its worker processes and the SolidWorks sessions it opened
    (the SolidWorks you work in isn't one of them)."""
    if sys.platform == "win32":
        r = subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode == 0:
            return
    proc.terminate()


def report_problem(root, details: str = ""):
    """Open a new GitHub issue in the browser, filled in with this copy's version, the system and `details`
    (or the last error in the log)."""
    if not desktop.open_url(desktop.issue_url(details or desktop.last_error())):
        messagebox.showinfo("wingcad", f"Could not open a browser. Please report it at {HOME_URL}/issues and "
                            f"include:\n\n{version_line()}\n{system_line()}", parent=root)


class ErrorDialog:
    """An error the window didn't expect: what happened, with Copy and Report buttons. It is in the log as well."""
    open = 0  # dialogs showing now: an error that repeats (every redraw, say) doesn't stack them up

    def __init__(self, root, text: str):
        ErrorDialog.open += 1
        self.top = top = tk.Toplevel(root)
        top.title("wingcad: something went wrong")
        top.transient(root)
        frame = ttk.Frame(top, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=560, justify="left", text=(
            "wingcad hit an error it didn't expect. Your spec is still open; save it before trying again. The "
            f"details below are also in {desktop.log_path()}.")).pack(anchor="w")
        box = tk.Text(frame, width=90, height=16, wrap="none", font=("Consolas", 9))
        box.insert("1.0", f"{version_line()}\n{system_line()}\n\n{text}")
        box.configure(state="disabled")
        box.pack(fill="both", expand=True, pady=8)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        ttk.Button(buttons, text="Report a problem...", command=lambda: report_problem(top, text)).pack(side="right", padx=6)
        ttk.Button(buttons, text="Copy details", command=lambda: self.copy(box)).pack(side="right")
        top.protocol("WM_DELETE_WINDOW", self.close)

    def copy(self, box):
        self.top.clipboard_clear()
        self.top.clipboard_append(box.get("1.0", "end").strip())

    def close(self):
        ErrorDialog.open -= 1
        self.top.destroy()


def handle_errors(root):
    """Errors in a button, menu or timer would otherwise go to stderr, which pythonw doesn't have: log them and
    show them."""
    import traceback

    def report(exc, value, tb):
        text = "".join(traceback.format_exception(exc, value, tb))
        desktop.log_error(text)
        if not ErrorDialog.open:
            try:
                ErrorDialog(root, text)
            except tk.TclError:  # the window is closing
                pass

    def thread_error(args):
        desktop.log_error("".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    root.report_callback_exception = report
    threading.excepthook = thread_error


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    desktop.capture_stderr()
    desktop.set_app_id()
    root = tk.Tk()
    handle_errors(root)
    try:
        icon = tk.PhotoImage(data=desktop.icon_png(64))
        root.iconphoto(True, icon)
    except Exception:  # cosmetic only
        pass
    try:
        App(root, argv[0] if argv else None)
    except Exception:
        # started from a shortcut there is no console: show what went wrong instead of vanishing
        import traceback
        desktop.log_error(traceback.format_exc())
        messagebox.showerror("wingcad could not start", f"{version_line()}\n\n{traceback.format_exc()}\n"
                             f"This is also in {desktop.log_path()}; please report it at {HOME_URL}/issues")
        root.destroy()
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
