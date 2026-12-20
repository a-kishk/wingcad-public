"""Deletes what the installed app never runs from a staged installer Python, and prints how much went.
Run by build.ps1 with the staged Python, after pip has installed wingcad into it:

    python prune.py <staged python folder>

Only things no part of wingcad imports go: pip (nothing installs packages into the app), the test suites
and demos that packages ship, the parts of the standard library for other tools (the IDLE editor, the
turtle demos, ensurepip's bundled pip, pydoc's help pages), C headers and link libraries (for compiling
extensions), Tcl/Tk's demos, and the Pythonwin editor that comes with pywin32 (win32com, which talks to
SolidWorks, doesn't need it). The installer workflow then installs the result, builds and checks MK3,
opens the window and (in the full variant) builds a STEP piece, so anything missed shows up there.
"""
import shutil
import sys
from pathlib import Path


def size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def targets(py: Path) -> list[Path]:
    lib = py / "Lib"
    site = lib / "site-packages"
    out = [lib / name for name in ("idlelib", "turtledemo", "ensurepip", "pydoc_data", "lib2to3", "test",
                                   "__phello__")]
    out += [lib / "turtle.py", py / "include", py / "libs"]
    out += list((py / "tcl").glob("tk*/demos")) + list((py / "DLLs").glob("_test*.pyd"))
    out += list(site.glob("pip")) + list(site.glob("pip-*.dist-info"))
    # every package's own test suite (numpy's alone is about 20 MB), never a module of the package itself
    out += [d for d in site.rglob("tests") if d.is_dir() and d.parent != site]
    out += [d for d in site.rglob("test") if d.is_dir() and d.parent != site and d.parent.name.startswith("win32")]
    # pywin32: the Pythonwin editor and the demos
    out += [site / "pythonwin", site / "win32" / "Demos", site / "win32com" / "demos"]
    out += list(site.glob("win32comext/*/demos"))
    out += [site / "matplotlib" / "mpl-data" / "sample_data"]
    return [p for p in out if p.exists()]


def main(py: Path) -> None:
    total = 0
    for p in sorted(set(targets(py))):
        if not p.exists():  # inside a folder already removed
            continue
        n = size(p)
        total += n
        shutil.rmtree(p) if p.is_dir() else p.unlink()
        print(f"  pruned {p.relative_to(py)} ({n / 2**20:.1f} MB)")
    print(f"pruned {total / 2**20:.1f} MB the app never uses")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
