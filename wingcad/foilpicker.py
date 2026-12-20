"""Airfoil picker for the window: the built-in library, imported airfoils and .dat files next to the spec,
NACA sections by number, and a preview of the shape with the spar hole drawn to scale.

Imported files are copied into the user's settings folder (airfoil.user_dir), never into the code folder.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle

from . import theme
from .airfoil import BUILTIN, import_dat, is_naca, load_airfoil, thickness, user_dir

MIN_WALL = 1.0  # mm of skin either side of the spar hole before the picker warns
GROUPS = (("builtin", "Built in"), ("user", "My airfoils"), ("spec", "Next to this spec"), ("naca", "NACA"))


@dataclass
class Context:
    """What the picker needs to know about the wing to judge an airfoil."""
    field: str                 # "Root" or "Tip"
    chord: float | None        # mm, at this end of the wing
    spar_fraction: float | None
    spar_height: float | None  # fraction of chord above the chord line; None = on the camber line
    spar_diameter: float | None
    other: str = ""            # the airfoil at the other end, drawn dashed for comparison
    base_dir: Path = Path(".")


def spec_files(base_dir: Path) -> list[str]:
    """.dat files next to the spec and in an airfoils folder beside it, as references relative to the spec."""
    found = []
    for folder in (base_dir, base_dir / "airfoils"):
        try:
            found += sorted(p.relative_to(base_dir).as_posix() for p in folder.glob("*.dat") if p.is_file())
        except OSError:
            pass
    return found


def _short(name: str, n: int = 40) -> str:
    return name if len(name) <= n else name[:n - 3].rstrip() + "..."


def user_keys() -> list[str]:
    try:
        return sorted(p.stem for p in user_dir().glob("*.dat") if p.is_file())
    except OSError:
        return []


class AirfoilPicker:
    """Modal dialog; calls on_pick(reference) when the user picks one ("" = same as the root, tip only)."""

    def __init__(self, root: tk.Misc, pal: theme.Palette, ctx: Context, current: str, on_pick):
        self.pal, self.ctx, self.on_pick = pal, ctx, on_pick
        self.foils: dict[str, object] = {}  # reference -> Airfoil, or the error text
        self.refs: dict[str, str] = {}      # tree item -> reference
        top = self.top = tk.Toplevel(root)
        top.title(f"{ctx.field} airfoil")
        top.transient(root)
        top.geometry("980x560")
        top.minsize(760, 420)
        if pal.dark:
            top.configure(background=pal.bg)
        top.bind("<Escape>", lambda e: top.destroy())

        panes = ttk.PanedWindow(top, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8, pady=8)
        left, right = ttk.Frame(panes), ttk.Frame(panes, padding=(8, 0, 0, 0))
        panes.add(left, weight=0)
        panes.add(right, weight=1)

        self.tree = ttk.Treeview(left, columns=("t",), show="tree headings", selectmode="browse", height=16)
        self.tree.heading("#0", text="Airfoil", anchor="w")
        self.tree.heading("t", text="Thickness", anchor="w")
        self.tree.column("#0", width=210, stretch=True)
        self.tree.column("t", width=80, stretch=False)
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, columnspan=3, sticky="nsew")
        scroll.grid(row=0, column=3, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show())
        self.tree.bind("<Double-1>", lambda e: self.use())
        self.tree.bind("<Return>", lambda e: self.use())

        ttk.Label(left, text="NACA").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.naca = tk.StringVar()
        entry = ttk.Entry(left, textvariable=self.naca, width=8)
        entry.grid(row=1, column=1, sticky="ew", pady=(8, 0), padx=4)
        entry.bind("<Return>", lambda e: self.add_naca())
        ttk.Button(left, text="Show", command=self.add_naca).grid(row=1, column=2, sticky="w", pady=(8, 0))
        buttons = ttk.Frame(left)
        buttons.grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(buttons, text="Import .dat...", command=self.import_files).pack(side="left")
        ttk.Button(buttons, text="Open My airfoils folder", command=self.reveal).pack(side="left", padx=4)
        ttk.Label(left, text="4 or 5 digits, e.g. 2412 or 23012. Imported files are copied into My airfoils\n"
                             "(your settings folder) and can be used by any spec.",
                  style="Muted.TLabel").grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(1, weight=1)

        # packed bottom-up, so the buttons and text keep their room and the plot takes what is left
        bottom = ttk.Frame(right)
        bottom.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(bottom, text="Cancel", command=top.destroy).pack(side="right")
        self.use_btn = ttk.Button(bottom, text=f"Use for {ctx.field.lower()}", command=self.use)
        self.use_btn.pack(side="right", padx=4)
        self.warn = ttk.Label(right, justify="left", wraplength=600, style="Error.TLabel")
        self.warn.pack(side="bottom", fill="x")
        self.info = ttk.Label(right, justify="left", wraplength=600)
        self.info.pack(side="bottom", fill="x", pady=(6, 0))
        right.bind("<Configure>", lambda e: [w.configure(wraplength=max(e.width - 16, 200))
                                             for w in (self.info, self.warn)])
        self.fig = Figure(figsize=(6, 2.6), dpi=100, constrained_layout=True)
        self.ax = self.fig.add_subplot()
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

        self.fill(current)
        top.update_idletasks()
        theme.dark_title_bar(top, pal.dark)
        top.grab_set()
        self.tree.focus_set()

    # ---- list -----------------------------------------------------------------------------------
    def _foil(self, ref: str):
        if ref not in self.foils:
            try:
                self.foils[ref] = load_airfoil(ref, self.ctx.base_dir)
            except Exception as exc:  # a broken file shows its error instead of a shape
                self.foils[ref] = str(exc)
        return self.foils[ref]

    def _add(self, group: str, ref: str, text: str) -> str:
        iid = f"{group}:{ref}"
        if not self.tree.exists(iid):
            foil = self._foil(ref) if ref else None
            t = f"{thickness(foil)[0]:.1%}" if foil is not None and not isinstance(foil, str) else ""
            self.tree.insert(group, "end", iid=iid, text=text, values=(t if foil is None or t else "error",))
        self.refs[iid] = ref
        return iid

    def fill(self, current: str):
        tree = self.tree
        if self.ctx.field == "Tip":
            self.refs["same"] = ""
            tree.insert("", "end", iid="same", text="(same as the root)", values=("",))
        for group, text in GROUPS:
            tree.insert("", "end", iid=group, text=text, open=True)
        for key in BUILTIN:
            self._add("builtin", key, self._builtin_label(key))
        for key in user_keys():
            self._add("user", key, key)
        for ref in spec_files(self.ctx.base_dir):
            self._add("spec", ref, ref)
        select = self._find(current)
        if select is None and current:  # a path somewhere else, or a NACA number not in the list
            select = self._add("naca" if is_naca(current) else "spec", current, current)
        for group, _ in GROUPS:
            if not tree.get_children(group):
                tree.item(group, open=False)
        select = select or ("same" if self.ctx.field == "Tip" else "builtin:clarky")
        tree.selection_set(select)
        tree.see(select)

    @staticmethod
    def _builtin_label(key: str) -> str:
        return BUILTIN[key]

    def _find(self, ref: str):
        if not ref:
            return "same" if self.ctx.field == "Tip" else None
        want = ref.strip().lower().removesuffix(".dat")
        for iid, r in self.refs.items():
            if r and r.lower().removesuffix(".dat") == want:
                return iid
        return None

    def add_naca(self):
        digits = self.naca.get().strip().lower().removeprefix("naca").strip()
        ref = f"naca{digits}"
        if not is_naca(ref):
            self.warn.configure(text=f"NACA '{digits}': give 4 digits (e.g. 2412) or 5 digits (e.g. 23012).")
            return
        foil = self._foil(ref)
        if isinstance(foil, str):
            self.foils.pop(ref)
            self.warn.configure(text=foil)
            return
        iid = self._find(ref) or self._add("naca", ref, f"NACA {digits}")
        self.tree.item(self.tree.parent(iid), open=True)
        self.tree.selection_set(iid)
        self.tree.see(iid)

    def import_files(self):
        names = filedialog.askopenfilenames(parent=self.top, title="Import airfoil coordinates",
                                            filetypes=[("Airfoil", "*.dat *.txt"), ("All", "*.*")])
        last, errors = None, []
        for name in names:
            try:
                key = import_dat(name)
            except Exception as exc:
                errors.append(f"{Path(name).name}: {exc}")
                continue
            self.foils.pop(key, None)
            last = self._add("user", key, key)
        if last:
            self.tree.item("user", open=True)
            self.tree.selection_set(last)
            self.tree.see(last)
        if errors:
            messagebox.showerror("wingcad", "Not imported:\n\n" + "\n".join(errors), parent=self.top)

    def reveal(self):
        folder = user_dir()
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            import os
            os.startfile(folder)  # noqa: S606 - opens Explorer
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])

    # ---- preview --------------------------------------------------------------------------------
    def selected(self):
        sel = self.tree.selection()
        return self.refs.get(sel[0]) if sel and sel[0] in self.refs else None

    def show(self):
        ref = self.selected()
        self.use_btn.configure(state="disabled" if ref is None else "normal")
        ax, p, ctx = self.ax, self.pal, self.ctx
        ax.clear()
        info, warn = "", ""
        shown = ref if ref else ctx.other if ref == "" else None
        foil = self._foil(shown) if shown else None
        if isinstance(foil, str):
            warn, foil = foil, None
        other = self._foil(ctx.other) if ctx.other and ref else None
        if other is not None and not isinstance(other, str):
            o = np.r_[other.outline(), other.outline()[:1]]
            ax.plot(o[:, 0], o[:, 1], color=p.muted, lw=1, ls="--",
                    label=f"{'root' if ctx.field == 'Tip' else 'tip'}: {_short(other.name)}")
        if foil is not None:
            o = foil.outline()
            ax.fill(o[:, 0], o[:, 1], facecolor=p.wing_fill, edgecolor=p.wing_edge, lw=1, label=_short(foil.name))
            info, warn = self._describe(ref, foil)
            self._spar(foil)
        elif ref == "":
            info = "The tip uses the root airfoil, so the whole wing has one section."
        ax.set_aspect("equal")
        ax.set_xlim(-0.03, 1.03)
        ax.autoscale(axis="y")
        ax.set_xlabel("x / chord")
        if ax.get_legend_handles_labels()[0]:
            leg = ax.legend(loc="lower left", bbox_to_anchor=(0, 1), ncol=2, fontsize=8, frameon=False)
            for t in leg.get_texts():
                t.set_color(p.text)
        self.fig.set_facecolor(p.plot_bg)
        ax.set_facecolor(p.plot_bg)
        ax.tick_params(colors=p.text)
        ax.xaxis.label.set_color(p.text)
        for spine in ax.spines.values():
            spine.set_edgecolor(p.grid)
        self.info.configure(text=info)
        self.warn.configure(text=warn)
        self.canvas.draw_idle()

    def _spar_centre(self, foil):
        ctx = self.ctx
        if not ctx.spar_fraction:
            return None
        y = foil.camber_at(ctx.spar_fraction) if ctx.spar_height is None else ctx.spar_height
        return ctx.spar_fraction, y

    def _spar(self, foil):
        """The front spar hole to scale at this end's chord, so a too-thin section shows at a glance."""
        ctx, centre = self.ctx, self._spar_centre(foil)
        if centre and ctx.chord and ctx.spar_diameter:
            self.ax.add_patch(Circle(centre, ctx.spar_diameter / 2 / ctx.chord, facecolor=self.pal.hole_fill,
                                     edgecolor=self.pal.spar, lw=1))

    def _describe(self, ref: str, foil):
        ctx = self.ctx
        t, xt, camber = thickness(foil)
        key = ref.lower().removesuffix(".dat")
        lines = [BUILTIN[key] if key in BUILTIN and "/" not in ref else foil.name,
                 f"Max thickness {t:.1%} at {xt:.0%} of the chord, max camber {camber:.1%}."]
        warn = ""
        centre = self._spar_centre(foil)
        if ctx.chord:
            line = f"At the {ctx.field.lower()} chord ({ctx.chord:g} mm): {t * ctx.chord:.1f} mm thick"
            if centre and ctx.spar_diameter:
                xs, ys = centre
                up = float(np.interp(xs, foil.x, foil.upper)) * ctx.chord
                lo = float(np.interp(xs, foil.x, foil.lower)) * ctx.chord
                r, yc = ctx.spar_diameter / 2, ys * ctx.chord
                wall = min(up - (yc + r), (yc - r) - lo)
                line += f", {up - lo:.1f} mm at the front spar"
                if wall <= 0:
                    warn = (f"The {ctx.spar_diameter:g} mm spar hole doesn't fit inside this section at the "
                            f"{ctx.field.lower()}: pick a thicker airfoil, a longer chord or a smaller spar.")
                elif wall < MIN_WALL:
                    warn = f"Only {wall:.1f} mm of skin around the spar hole at the {ctx.field.lower()}."
                if warn and ctx.spar_height is not None:
                    mid = (up + lo) / 2  # roughly where the camber line puts it
                    fits = min(up - (mid + r), (mid - r) - lo) >= MIN_WALL
                    warn += (f" The spar height is fixed at y/c {ctx.spar_height:g} (Spar tab), which suits one "
                             "airfoil; left blank it follows the camber line" + (", where it fits." if fits else "."))
            lines.append(line + ".")
        if ref and not is_naca(ref):
            lines.append(f"In the spec as: {ref}")
        return "\n".join(lines), warn

    def use(self):
        ref = self.selected()
        if ref is None:
            return
        foil = self._foil(ref) if ref else None
        if isinstance(foil, str):
            return
        self.top.destroy()
        self.on_pick(ref)
