"""Light and dark colours for the window and its previews.

`mode` is "system", "light" or "dark"; "system" follows the Windows app setting (light elsewhere).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

MODES = (("system", "Same as Windows"), ("light", "Light"), ("dark", "Dark"))


@dataclass(frozen=True)
class Palette:
    dark: bool
    # window
    bg: str           # frames, labels, buttons
    fg: str
    field: str        # entries, log, table
    field_fg: str
    raised: str       # buttons, tab headers, table headings
    active: str       # hovered button or tab
    select: str       # selected tab, selection highlight, progress bar
    border: str
    muted: str        # secondary text, disabled text
    error: str
    ok: str
    tip_bg: str
    tip_fg: str
    # previews
    plot_bg: str
    text: str
    grid: str
    wing_fill: str
    wing_edge: str    # outline and ribs
    full_depth: str
    hatch: str
    spar: str         # holes, cuts and spar slits
    hole_fill: str
    section_z: str    # section marker and camber split
    inset: str
    aileron_fill: str  # planform patch (drawn see-through)
    aileron_edge: str
    aileron_section: str


LIGHT = Palette(
    dark=False, bg="#f0f0f0", fg="#000000", field="#ffffff", field_fg="#000000", raised="#e1e1e1",
    active="#e5f1fb", select="#0078d7", border="#adadad", muted="#555555", error="#b00020", ok="#1e7b34",
    tip_bg="#ffffe0", tip_fg="#000000",
    plot_bg="#ffffff", text="#000000", grid="#000000", wing_fill="#e8eef5", wing_edge="#1f3b63",
    full_depth="#f4a340", hatch="#9aa5b1", spar="#c0392b", hole_fill="#ffffff", section_z="#2e8b57",
    inset="#7f8c9d", aileron_fill="#8e6bbf", aileron_edge="#5b3f8c", aileron_section="#e6ddf2",
)
DARK = Palette(
    dark=True, bg="#202124", fg="#e3e3e3", field="#2b2c30", field_fg="#e8e8e8", raised="#34353a",
    active="#3d3f45", select="#3b82c4", border="#4a4c52", muted="#9aa0a6", error="#ff7b7b", ok="#6fcf8a",
    tip_bg="#3a3b40", tip_fg="#f0f0f0",
    plot_bg="#1b1c1f", text="#d6d6d6", grid="#8a8d93", wing_fill="#26354a", wing_edge="#9cc3ff",
    full_depth="#f4a340", hatch="#6b7480", spar="#ff6b5b", hole_fill="#1b1c1f", section_z="#4cd08a",
    inset="#8796a8", aileron_fill="#b49ae0", aileron_edge="#c9b3f0", aileron_section="#3a2f52",
)


def windows_dark() -> bool:
    """True when Windows is set to dark mode for apps."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def palette(mode: str) -> Palette:
    dark = windows_dark() if mode == "system" else mode == "dark"
    return DARK if dark else LIGHT


def dark_title_bar(root, dark: bool):
    """Windows 10 (20H1+) and 11: draw the window's title bar dark or light to match."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = int(root.wm_frame(), 16)
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE, and its number before Windows 10 20H1
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value),
                                                          ctypes.sizeof(value)) == 0:
                break
        # redraw the frame now rather than at the next resize or focus change
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
    except Exception:  # older Windows: keep the default title bar
        pass


def style_ttk(root, p: Palette, native: str):
    """Colour every ttk widget. Light keeps the platform's own look (`native`); dark needs the
    "clam" theme, the only built-in one whose colours can all be changed."""
    from tkinter import ttk
    style = ttk.Style(root)
    if not p.dark:  # settings made below belong to "clam" only, so the native theme is untouched
        style.theme_use(native)
        return
    style.theme_use("clam")
    style.configure(".", background=p.bg, foreground=p.fg, fieldbackground=p.field, bordercolor=p.border,
                    darkcolor=p.bg, lightcolor=p.bg, troughcolor=p.field, selectbackground=p.select,
                    selectforeground="#ffffff", insertcolor=p.fg, arrowcolor=p.fg, focuscolor=p.select)
    style.map(".", foreground=[("disabled", p.muted)], background=[("disabled", p.bg)])
    style.configure("TEntry", fieldbackground=p.field, foreground=p.field_fg, insertcolor=p.field_fg,
                    lightcolor=p.field, darkcolor=p.field)
    style.map("TEntry", fieldbackground=[("disabled", p.bg), ("readonly", p.bg)],
              foreground=[("disabled", p.muted)], bordercolor=[("focus", p.select)],
              lightcolor=[("focus", p.select)])
    style.configure("TSpinbox", fieldbackground=p.field, foreground=p.field_fg, insertcolor=p.field_fg,
                    background=p.raised, arrowcolor=p.fg, lightcolor=p.field, darkcolor=p.field)
    style.map("TSpinbox", bordercolor=[("focus", p.select)], background=[("active", p.active)])
    style.configure("TButton", background=p.raised, lightcolor=p.raised, darkcolor=p.raised, padding=(6, 1))
    style.map("TButton", background=[("disabled", p.bg), ("pressed", p.select), ("active", p.active)],
              lightcolor=[("active", p.active)], darkcolor=[("active", p.active)],
              foreground=[("disabled", p.muted)])
    style.configure("TMenubutton", background=p.raised, lightcolor=p.raised, darkcolor=p.raised)
    style.map("TMenubutton", background=[("active", p.active)])
    for name in ("TRadiobutton", "TCheckbutton"):
        style.configure(name, background=p.bg, indicatorbackground=p.field, indicatorforeground=p.fg,
                        upperbordercolor=p.border, lowerbordercolor=p.border)
        style.map(name, background=[("active", p.bg)],
                  indicatorbackground=[("selected", p.select), ("disabled", p.bg), ("active", p.active)],
                  indicatorforeground=[("selected", "#ffffff")])
    style.configure("TNotebook", background=p.bg, bordercolor=p.border, lightcolor=p.bg, darkcolor=p.bg)
    style.configure("TNotebook.Tab", background=p.raised, foreground=p.muted, bordercolor=p.border,
                    lightcolor=p.raised, darkcolor=p.raised, padding=(6, 1))
    style.map("TNotebook.Tab", background=[("selected", p.bg), ("active", p.active)],
              foreground=[("selected", p.fg)], lightcolor=[("selected", p.bg)])
    style.configure("TLabelframe", background=p.bg, bordercolor=p.border, lightcolor=p.bg, darkcolor=p.bg,
                    labeloutside=False, labelmargins=(6, 0, 6, 0))
    style.configure("TLabelframe.Label", background=p.bg, foreground=p.fg)
    style.configure("Treeview", background=p.field, fieldbackground=p.field, foreground=p.field_fg,
                    bordercolor=p.border, lightcolor=p.field, darkcolor=p.field)
    style.configure("Treeview.Heading", background=p.raised, foreground=p.fg, bordercolor=p.border,
                    lightcolor=p.raised, darkcolor=p.raised)
    style.map("Treeview.Heading", background=[("active", p.active)])
    style.configure("TScrollbar", background=p.raised, troughcolor=p.bg, bordercolor=p.bg,
                    lightcolor=p.raised, darkcolor=p.raised, arrowcolor=p.muted)
    style.map("TScrollbar", background=[("active", p.active)])
    style.configure("Horizontal.TScale", background=p.raised, troughcolor=p.field, bordercolor=p.border,
                    lightcolor=p.raised, darkcolor=p.raised)
    style.map("Horizontal.TScale", background=[("active", p.active)])
    style.configure("Horizontal.TProgressbar", background=p.select, troughcolor=p.field, bordercolor=p.border,
                    lightcolor=p.select, darkcolor=p.select)
    style.configure("TPanedwindow", background=p.bg)
    style.configure("Sash", sashthickness=6, gripcount=0, background=p.bg, lightcolor=p.bg, bordercolor=p.bg)


def tk_defaults(root) -> dict:
    """The platform's own colours for plain tk widgets, read once at start-up, for light mode."""
    import tkinter as tk
    button, menu, text = tk.Button(root), tk.Menu(root), tk.Text(root)
    d = {key: button.cget(key) for key in ("background", "foreground", "activebackground", "activeforeground",
                                          "highlightbackground")}
    d.update({"menu" + key: menu.cget(key) for key in ("background", "foreground", "activebackground",
                                                       "activeforeground", "selectcolor")})
    d.update({"text" + key: text.cget(key) for key in ("background", "foreground", "insertbackground")})
    for w in (button, menu, text):
        w.destroy()
    return d


def tk_colours(p: Palette, defaults: dict) -> dict:
    """Colours for plain tk widgets: the platform's own in light mode, the palette's in dark."""
    if not p.dark:
        return defaults
    return {"background": p.bg, "foreground": p.fg, "activebackground": p.active, "activeforeground": p.fg,
            "highlightbackground": p.bg,
            "menubackground": p.raised, "menuforeground": p.fg, "menuactivebackground": p.select,
            "menuactiveforeground": "#ffffff", "menuselectcolor": p.fg,
            "textbackground": p.field, "textforeground": p.field_fg, "textinsertbackground": p.field_fg}


def style_tk_defaults(root, c: dict):
    """Option database for plain tk widgets made from now on (menus, the plot toolbar)."""
    for key in ("background", "foreground", "activeBackground", "activeForeground", "highlightBackground"):
        root.option_add("*" + key, c[key.lower()])
    for key in ("background", "foreground", "activeBackground", "activeForeground", "selectColor"):
        root.option_add("*Menu." + key, c["menu" + key.lower()])
