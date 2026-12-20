"""Airfoil coordinates: loading .dat files and producing normalised, resampled surfaces."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Airfoil:
    """Unit-chord airfoil, LE at (0, 0), TE at (1, y_te). Surfaces share the same x stations."""
    name: str
    x: np.ndarray       # cosine-spaced stations, 0..1
    upper: np.ndarray   # y of the upper surface at x
    lower: np.ndarray   # y of the lower surface at x

    @property
    def camber(self) -> np.ndarray:
        return (self.upper + self.lower) / 2

    def outline(self) -> np.ndarray:
        """Closed outline (counter-clockwise) from the TE over the upper surface to the LE and back
        along the lower surface. The TE point is not repeated."""
        if self.__dict__.get("_outline") is None:  # asked for at every span station: work it out once
            up = np.c_[self.x[::-1], self.upper[::-1]]
            lo = np.c_[self.x[1:], self.lower[1:]]
            pts = np.r_[up, lo]
            if np.allclose(pts[0], pts[-1]):
                pts = pts[:-1]
            pts.flags.writeable = False
            self._outline = pts
        return self._outline

    def camber_at(self, xc: float) -> float:
        return float(np.interp(xc, self.x, self.camber))

    def blend(self, other: "Airfoil", t: float) -> "Airfoil":
        return Airfoil(f"{self.name}~{other.name}", self.x,
                       (1 - t) * self.upper + t * other.upper,
                       (1 - t) * self.lower + t * other.lower)


def cosine_stations(n: int = 161) -> np.ndarray:
    return (1 - np.cos(np.linspace(0, math.pi, n))) / 2


def _split_surfaces(pts: np.ndarray):
    """Split an outline into upper and lower surfaces at the leading edge (min x)."""
    i_le = int(np.argmin(pts[:, 0]))
    a, b = pts[: i_le + 1], pts[i_le:]
    # Selig order runs TE -> upper -> LE -> lower -> TE; check which side is higher.
    if np.mean(a[:, 1]) < np.mean(b[:, 1]):
        a, b = b, a
    return a, b


def _resample(surface: np.ndarray, x: np.ndarray) -> np.ndarray:
    s = surface[np.argsort(surface[:, 0])]
    xs, idx = np.unique(s[:, 0], return_index=True)
    return np.interp(x, xs, s[idx, 1])


def normalise(pts: np.ndarray, name: str = "airfoil", n: int = 161) -> Airfoil:
    """Rotate and scale raw coordinates so the chord runs from (0,0) to (1,0)."""
    pts = np.asarray(pts, float)
    i_te_guess = np.argmax(pts[:, 0])
    # TE = midpoint of the first and last points for Selig files (handles open TEs)
    te = (pts[0] + pts[-1]) / 2 if np.linalg.norm(pts[0] - pts[-1]) < 0.05 * np.ptp(pts[:, 0]) else pts[i_te_guess]
    le = pts[np.argmax(np.linalg.norm(pts - te, axis=1))]
    u = (te - le) / np.linalg.norm(te - le)
    v = np.array([-u[1], u[0]])
    local = np.c_[(pts - le) @ u, (pts - le) @ v] / np.linalg.norm(te - le)
    upper, lower = _split_surfaces(local)
    x = cosine_stations(n)
    return Airfoil(name, x, _resample(upper, x), _resample(lower, x))


def parse_dat(text: str, name: str = "airfoil") -> Airfoil:
    """Coordinates from the text of a Selig- or Lednicer-format .dat file. Raises ValueError when the
    text doesn't hold an airfoil."""
    lines = [l.strip() for l in text.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    rows = []
    for i, line in enumerate(lines):
        parts = line.replace(",", " ").split()
        try:
            rows.append((float(parts[0]), float(parts[1])))
        except (ValueError, IndexError):
            if i == 0 and line:
                name = line  # the title line
    if len(rows) < 10:
        raise ValueError(f"{name}: found {len(rows)} coordinate rows, an airfoil needs at least 10")
    (n_up, n_lo), body = rows[0], rows[1:]
    if n_up.is_integer() and n_lo.is_integer() and n_up >= 3 and n_lo >= 3 and len(body) >= n_up + n_lo:
        # Lednicer: the first row holds the point counts, then upper and lower surfaces, both LE -> TE
        n_up, n_lo = int(n_up), int(n_lo)
        upper, lower = np.array(body[:n_up]), np.array(body[n_up:n_up + n_lo])
        pts = np.r_[upper[::-1], lower[1:]]
    else:
        pts = np.array(rows)
    if np.ptp(pts[:, 0]) <= 0 or np.ptp(pts[:, 1]) <= 0:
        raise ValueError(f"{name}: the coordinates don't enclose an area")
    foil = normalise(pts, name)
    if not np.all(np.isfinite(foil.upper)) or (foil.upper - foil.lower).max() <= 0:
        raise ValueError(f"{name}: could not make an airfoil of these coordinates")
    return foil


def load_dat(path) -> Airfoil:
    """Read a Selig- or Lednicer-format .dat file."""
    path = Path(path)
    return parse_dat(path.read_text(encoding="utf-8", errors="replace"), path.stem)


def naca4(code: str, n: int = 161) -> Airfoil:
    m, p, t = int(code[0]) / 100, int(code[1]) / 10, int(code[2:]) / 100
    x = cosine_stations(n)
    yt = 5 * t * (0.2969 * np.sqrt(x) - 0.1260 * x - 0.3516 * x**2 + 0.2843 * x**3 - 0.1036 * x**4)
    if m == 0:
        yc, dyc = 0 * x, 0 * x
    else:
        yc = np.where(x < p, m / p**2 * (2 * p * x - x**2), m / (1 - p) ** 2 * ((1 - 2 * p) + 2 * p * x - x**2))
        dyc = np.where(x < p, 2 * m / p**2 * (p - x), 2 * m / (1 - p) ** 2 * (p - x))
    th = np.arctan(dyc)
    xu, yu = x - yt * np.sin(th), yc + yt * np.cos(th)
    xl, yl = x + yt * np.sin(th), yc - yt * np.cos(th)
    pts = np.r_[np.c_[xu, yu][::-1], np.c_[xl, yl][1:]]
    return normalise(pts, f"NACA {code}", n)


def naca5(code: str, n: int = 161) -> Airfoil:
    """NACA 5-digit series, standard (non-reflexed) camber lines 210 to 250, e.g. 23012."""
    l, p, q, t = int(code[0]), int(code[1]), int(code[2]), int(code[3:]) / 100
    if q != 0 or not 1 <= p <= 5:
        raise ValueError(f"NACA {code}: only the standard 5-digit camber lines (210 to 250) are supported")
    m, k1 = {1: (0.0580, 361.4), 2: (0.1260, 51.64), 3: (0.2025, 15.957), 4: (0.2900, 6.643),
             5: (0.3910, 3.230)}[p]
    k1 *= l / 2  # the table is for a design lift coefficient of 0.3 (first digit 2)
    x = cosine_stations(n)
    yt = 5 * t * (0.2969 * np.sqrt(x) - 0.1260 * x - 0.3516 * x**2 + 0.2843 * x**3 - 0.1036 * x**4)
    yc = np.where(x < m, k1 / 6 * (x**3 - 3 * m * x**2 + m**2 * (3 - m) * x), k1 * m**3 / 6 * (1 - x))
    dyc = np.where(x < m, k1 / 6 * (3 * x**2 - 6 * m * x + m**2 * (3 - m)), -k1 * m**3 / 6)
    th = np.arctan(dyc)
    xu, yu = x - yt * np.sin(th), yc + yt * np.cos(th)
    xl, yl = x + yt * np.sin(th), yc - yt * np.cos(th)
    pts = np.r_[np.c_[xu, yu][::-1], np.c_[xl, yl][1:]]
    return normalise(pts, f"NACA {code}", n)


def is_naca(ref) -> bool:
    """A generated NACA section: naca2412 (4-digit) or naca23012 (5-digit)."""
    if not ref or not ref.lower().startswith("naca"):
        return False
    digits = ref[4:].strip()
    return digits.isdigit() and len(digits) in (4, 5)


# ---- library --------------------------------------------------------------------------------
# Built-in airfoils: a spec names one by its key (airfoil: clarky). The .dat files sit in wingcad/airfoils,
# copied from the UIUC airfoil coordinates database; NACA sections are generated. Key -> name in the picker.
BUILTIN = {
    "clarky": "Clark Y",
    "naca2412": "NACA 2412",
    "naca4412": "NACA 4412",
    "naca0012": "NACA 0012",
    "naca23012": "NACA 23012",
    "e205": "Eppler 205",
    "e214": "Eppler 214",
    "e387": "Eppler 387",
    "sd7037": "Selig-Donovan 7037",
    "sd7062": "Selig-Donovan 7062",
    "s3021": "Selig 3021",
    "s1223": "Selig 1223",
    "fx63137": "Wortmann FX 63-137",
    "mh32": "Hepperle MH 32",
    "mh45": "Hepperle MH 45",
    "rg15": "Girsberger RG-15",
    "ag35": "Drela AG35",
    "mk3": "MK3",
}


def builtin_dir() -> Path:
    return Path(__file__).parent / "airfoils"


def user_dir() -> Path:
    """Imported airfoils ("My airfoils"): in the user's settings folder, never in the code folder."""
    from .desktop import settings_dir
    return settings_dir() / "airfoils"


def library_name(ref) -> str | None:
    """The library key `ref` names (built-in or imported), or None."""
    if not ref or "/" in ref or "\\" in ref:
        return None
    key = ref.strip().lower().removesuffix(".dat")
    if key in BUILTIN or (user_dir() / f"{key}.dat").is_file():
        return key
    return None


def find_airfoil(ref: str, base_dir=".") -> Path | None:
    """The .dat file a spec's airfoil reference points at: a file (relative to the spec's folder, or
    absolute), else a built-in or imported library airfoil. None for generated NACA sections.
    A file next to the spec wins over a library airfoil of the same name."""
    if is_naca(ref):
        return None
    path = Path(base_dir) / ref
    if path.is_file():
        return path
    key = library_name(ref)
    for folder in (builtin_dir(), user_dir()):
        if key and (folder / f"{key}.dat").is_file():
            return folder / f"{key}.dat"
    raise FileNotFoundError(f"airfoil '{ref}': no such file next to the spec, and not in the library "
                            f"(built in: {', '.join(BUILTIN)}; or naca2412-style names)")


def load_airfoil(ref: str, base_dir=".") -> Airfoil:
    if is_naca(ref):
        digits = ref[4:].strip()
        return naca4(digits) if len(digits) == 4 else naca5(digits)
    return load_dat(find_airfoil(ref, base_dir))


def import_dat(source) -> str:
    """Copy a .dat file into My airfoils (after checking it loads) and return its library key. Importing
    the same file twice gives the same key; another file with a taken name gets a numbered key."""
    source = Path(source)
    data = source.read_bytes()
    load_dat(source)  # raises on anything that isn't an airfoil
    stem = re.sub(r"[^a-z0-9_-]+", "_", source.stem.lower()).strip("_") or "airfoil"
    folder = user_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        key = stem if i == 1 else f"{stem}-{i}"
        if key in BUILTIN or is_naca(key):
            continue
        target = folder / f"{key}.dat"
        if target.is_file() and target.read_bytes() != data:
            continue
        target.write_bytes(data)
        return key
    raise OSError(f"too many airfoils named {stem} in {folder}")


def thickness(foil: Airfoil):
    """(max thickness, its x, max camber) as fractions of the chord."""
    t = foil.upper - foil.lower
    i = int(np.argmax(t))
    return float(t[i]), float(foil.x[i]), float(np.max(np.abs(foil.camber)))
