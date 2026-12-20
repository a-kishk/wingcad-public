"""Prints how much each part of a staged installer takes on disk: Python itself, then every installed
package. Run by build.ps1 with the staged Python: python sizes.py <app folder> [setup.exe]
Writes the same table to the GitHub Actions job summary when there is one."""
import os
import sys
from importlib import metadata
from pathlib import Path


def size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def mb(n: int) -> str:
    return f"{n / 2**20:.1f}"


def main(app: Path, setup: Path | None) -> str:
    py = app / "python"
    site = py / "Lib" / "site-packages"
    rows, counted = [], set()
    for dist in metadata.distributions(path=[str(site)]):
        files = [Path(dist.locate_file(f)).resolve() for f in dist.files or []]
        files = [f for f in files if f.is_file() and f not in counted]
        counted.update(files)
        rows.append((dist.metadata["Name"], dist.version, sum(f.stat().st_size for f in files)))
    rows.append(("(site-packages, not in any package record)", "", size(site) - sum(r[2] for r in rows)))
    rows.sort(key=lambda r: -r[2])
    # Python itself: each top-level folder or big file, the standard library's test suite apart
    lib = py / "Lib"
    python = [("Python: Lib (standard library)", "", size(lib) - size(site) - size(lib / "test")),
              ("Python: Lib\\test (its test suite)", "", size(lib / "test"))]
    small = 0
    for p in sorted(py.iterdir()):
        if p.name == "Lib":
            continue
        n = size(p)
        if p.is_dir() or n > 2**20:
            python.append((f"Python: {p.name}{'' if p.is_file() else chr(92)}", "", n))
        else:
            small += n
    python.append(("Python: other small files", "", small))
    other = size(app) - size(py)
    total = size(app)
    lines = ["| Part | Version | MB on disk |", "|---|---|---:|"]
    lines += [f"| {n} | {v} | {mb(s)} |" for n, v, s in python + rows]
    lines += [f"| wingcad.ico, wingcad.cmd | | {mb(other)} |", f"| **Installed total** | | **{mb(total)}** |"]
    if setup:
        lines += [f"| **Setup .exe (compressed)** | | **{mb(size(setup))}** |"]
    return "\n".join(lines)


if __name__ == "__main__":
    table = main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
    print(table)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"### {os.environ.get('WINGCAD_VARIANT', 'installer')} sizes\n\n{table}\n\n")
