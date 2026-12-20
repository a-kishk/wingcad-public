"""Desktop integration for the window: settings, the app icon and Start menu / desktop shortcuts.

Nothing here writes into the code folder. Settings and the icon live in the user's settings folder:
%APPDATA%\\wingcad on Windows, ~/.config/wingcad elsewhere.

    wingcad shortcut      adds a "wingcad" shortcut to the Start menu and the desktop (Windows), or an
                          application menu entry (Linux), that opens the window with this Python.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

APP_ID = "wingcad.gui"  # Windows taskbar grouping: keeps the window apart from other Python windows
RECENT = 8


def settings_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "wingcad"


class Settings:
    """Small JSON file of window preferences: recent specs, output choice. Never fails loudly."""

    def __init__(self, path: Path | None = None):
        self.path = path or settings_dir() / "settings.json"
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1))
        except OSError:
            pass

    @property
    def recent(self) -> list[str]:
        return [p for p in self.get("recent", []) if Path(p).exists()]

    def add_recent(self, path):
        path = str(Path(path).resolve())
        self.set("recent", [path] + [p for p in self.get("recent", []) if p != path][:RECENT - 1])


# ---- icon -----------------------------------------------------------------------------------
LOG_LIMIT = 1_000_000  # bytes: a longer log is moved to wingcad.log.1 (one old log is kept)


def log_path() -> Path:
    """The window's error log: errors the window caught, and anything Python printed to stderr when there is no
    console (the Start menu shortcut runs pythonw)."""
    return settings_dir() / "wingcad.log"


def _open_log():
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > LOG_LIMIT:
        path.replace(path.with_name(path.name + ".1"))
    return path.open("a", encoding="utf-8", errors="replace")


def log_error(text: str) -> None:
    """Append an error to the log with the time and this copy's version. Never fails loudly."""
    import time
    from . import version_line
    try:
        with _open_log() as f:
            f.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')}  {version_line()}\n{text.rstrip()}\n")
    except OSError:
        pass


def capture_stderr() -> None:
    """Without a console (pythonw) sys.stderr is None and every warning or traceback is lost: send it to the log."""
    if sys.stderr is not None:
        return
    try:
        sys.stderr = _open_log()
        sys.stderr.reconfigure(line_buffering=True)
    except OSError:
        pass


def last_error() -> str:
    """The newest entry in the log (for a bug report), or ""."""
    try:
        text = log_path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text.rsplit("\n==== ", 1)[-1].strip() if "==== " in text else ""


ISSUE_BODY_LIMIT = 6000  # characters: browsers and GitHub refuse much longer links


def issue_url(details: str = "") -> str:
    """A new GitHub issue, filled in with this copy's version, the system and `details` (an error's text)."""
    from urllib.parse import urlencode
    from . import ISSUES_URL, system_line, version_line
    details = details.strip()
    if len(details) > ISSUE_BODY_LIMIT:
        details = "...\n" + details[-ISSUE_BODY_LIMIT:]
    body = (f"**What happened, and what did you expect?**\n\n\n**Steps (attach the spec, or the whole build folder "
            f"zipped):**\n\n\n---\n{version_line()}\n{system_line()}\n"
            + (f"\n```\n{details}\n```\n" if details else ""))
    return ISSUES_URL + "?" + urlencode({"labels": "bug", "body": body})


def open_url(url: str) -> bool:
    import webbrowser
    try:
        return webbrowser.open(url)
    except Exception:  # no browser registered
        return False


def icon_png(size: int = 256) -> bytes:
    """A white airfoil on a blue tile, as PNG bytes."""
    import numpy as np
    from matplotlib.figure import Figure
    from matplotlib.patches import FancyBboxPatch, Polygon

    from .airfoil import naca4

    fig = Figure(figsize=(1, 1), dpi=size)
    fig.patch.set_alpha(0)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.add_patch(FancyBboxPatch((0.04, 0.04), 0.92, 0.92, boxstyle="round,pad=0,rounding_size=0.18",
                                facecolor="#1f3b63", edgecolor="none"))
    pts = naca4("4418").outline() * (1, 1.6)  # thickened so it still reads at 16 px
    a = np.radians(6)  # a little nose-up incidence
    rot = np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])
    pts = (pts - (0.5, 0.04)) @ rot.T * 0.74 + (0.5, 0.48)
    ax.add_patch(Polygon(pts, closed=True, facecolor="white", edgecolor="none"))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=size, transparent=True)
    return buf.getvalue()


def icon_file() -> Path | None:
    """wingcad.ico (Windows) in the settings folder, written once. None if it cannot be made."""
    path = settings_dir() / "wingcad.ico"
    if not path.exists():
        try:
            from PIL import Image  # comes with matplotlib
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.open(io.BytesIO(icon_png(256))).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                                                                    (64, 64), (128, 128), (256, 256)])
        except Exception:  # the shortcut still works with Python's icon
            return None
    return path


def set_app_id():
    """Give the window its own taskbar button and icon on Windows instead of Python's."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass


# ---- shortcuts ------------------------------------------------------------------------------
def project_dir() -> Path:
    """The folder the window starts in: the git clone for an editable install. An installed copy (the
    Windows installer, a plain pip install) sits in site-packages, so it keeps the folder it was
    started in instead (the installer's shortcut starts it in Documents\\wingcad)."""
    clone = Path(__file__).resolve().parents[1]
    return clone if (clone / "pyproject.toml").exists() else Path.cwd()


def gui_command() -> tuple[Path, list[str]]:
    """Program and arguments that open the window with the Python running now."""
    scripts = Path(sys.executable).parent
    launcher = scripts / ("wingcad-gui.exe" if sys.platform == "win32" else "wingcad-gui")
    if launcher.exists():
        return launcher, []
    pythonw = scripts / "pythonw.exe"
    return (pythonw if pythonw.exists() else Path(sys.executable)), ["-m", "wingcad.gui"]


_PS_SHORTCUT = r"""
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    $path = Join-Path $folder 'wingcad.lnk'
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $env:WINGCAD_TARGET
    $s.Arguments = $env:WINGCAD_ARGS
    $s.WorkingDirectory = $env:WINGCAD_DIR
    if ($env:WINGCAD_ICON) { $s.IconLocation = $env:WINGCAD_ICON }
    $s.Description = 'Wing spec editor and vase-mode piece builder'
    $s.Save()
    Write-Output $path
}
"""


def create_shortcuts() -> list[str]:
    """Add the shortcuts; returns where they went. Raises RuntimeError with the reason on failure."""
    target, args = gui_command()
    workdir = project_dir()
    if sys.platform == "win32":
        icon = icon_file()
        env = dict(os.environ, WINGCAD_TARGET=str(target), WINGCAD_ARGS=subprocess.list2cmdline(args),
                   WINGCAD_DIR=str(workdir), WINGCAD_ICON=f"{icon},0" if icon else "")
        run = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _PS_SHORTCUT],
                             env=env, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode:
            raise RuntimeError(run.stderr.strip() or f"PowerShell exit code {run.returncode}")
        return run.stdout.splitlines()
    if sys.platform.startswith("linux"):
        icon = settings_dir() / "wingcad.png"
        icon.parent.mkdir(parents=True, exist_ok=True)
        icon.write_bytes(icon_png(128))
        apps = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications"
        apps.mkdir(parents=True, exist_ok=True)
        entry = apps / "wingcad.desktop"
        cmd = subprocess.list2cmdline([str(target), *args])
        entry.write_text("[Desktop Entry]\nType=Application\nName=wingcad\n"
                         "Comment=Wing spec editor and vase-mode piece builder\n"
                         f"Exec={cmd} %f\nPath={workdir}\nIcon={icon}\nTerminal=false\nCategories=Graphics;\n")
        return [str(entry)]
    raise RuntimeError("shortcuts are only made on Windows and Linux; start the window with wingcad-gui")


def main() -> int:
    try:
        made = create_shortcuts()
    except (RuntimeError, OSError) as exc:
        print(f"could not add the shortcuts: {exc}")
        return 1
    target, args = gui_command()
    print("wingcad shortcut added:\n  " + "\n  ".join(made))
    print(f"it runs {' '.join([str(target), *args])} in {project_dir()}")
    return 0
