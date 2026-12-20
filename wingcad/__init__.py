"""wingcad: wing spec in, print-ready vase-mode wing pieces out."""
import sys

__version__ = "0.3.0"  # keep equal to pyproject.toml's version (a test checks)

AUTHOR = "Ali Kishk"
LICENCE = "MIT"  # LICENSE in the repo; the installer also carries THIRD-PARTY-NOTICES.txt for what it bundles
HOME_URL = "https://github.com/a-kishk/wingcad"
ISSUES_URL = HOME_URL + "/issues/new"

# STEP export is an optional extra (OpenCascade, about 170 MB): the default Windows installer leaves
# it out, so everything that offers STEP asks first
STEP_MISSING = ("STEP export needs OpenCascade (the cadquery-ocp-novtk package), which this copy of wingcad doesn't have. Install "
                "wingcad-setup-full.exe from the Releases page, or in a development venv run "
                "pip install -e \".[step]\"")


def step_available() -> bool:
    import importlib.util
    return importlib.util.find_spec("OCP") is not None


SOLIDWORKS_MISSING = ("SolidWorks output needs Windows with SolidWorks installed, and pywin32 (in a "
                      "development venv: pip install -e \".[solidworks]\")")


def solidworks_available() -> bool:
    """pywin32 is there and SolidWorks is registered on this machine (checked without starting it)."""
    import importlib.util
    import sys
    if sys.platform != "win32" or importlib.util.find_spec("win32com") is None:
        return False
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "SldWorks.Application"))
    except OSError:
        return False
    return True


def build_info() -> dict:
    """What the Windows installer stamped into this copy (installer/build.ps1 writes build_info.json):
    {"version": "0.1.0.57", "commit": "be08593"}. Empty for a development copy or a pip install."""
    import json
    from pathlib import Path
    try:
        info = json.loads((Path(__file__).parent / "build_info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def _git_commit() -> str:
    """The commit a development copy (a git clone) is at, or "" (no git, not a clone, or too slow)."""
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    if not (root / ".git").exists():
        return ""
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True,
                             timeout=3, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def version_line() -> str:
    """One line naming this exact copy, for --version, the About box, build logs and bug reports:
    wingcad 0.1.0.57 (installer, with STEP, commit be08593)."""
    info = build_info()
    kind = "installer" if info else "development copy"
    variant = "with STEP" if step_available() else "STL only"
    commit = info.get("commit") or ("" if info else _git_commit())
    return (f"wingcad {info.get('version') or __version__} ({kind}, {variant}"
            + (f", commit {commit}" if commit else "") + ")")


def system_line() -> str:
    """Python and operating system, for the About box and bug reports."""
    import platform
    return f"Python {platform.python_version()} on {platform.platform()}"
