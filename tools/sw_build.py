"""Build a wing piece as a native SolidWorks part (SLDPRT) and export it as STEP and STL too.

Runs on a Windows machine with SolidWorks, from the wingcad venv (pip install pywin32 once):

    python tools/sw_build.py examples/mk3_right.yaml --piece 1 --out out/mk3_right

The builder itself is wingcad.backends.solidworks (`wingcad build --sldprt` saves the SLDPRT only).
This script also saves SolidWorks' STEP and STL exports of the part, for `wingcad check` and
`wingcad compare`.
"""
import argparse
import sys
import time
from pathlib import Path

from wingcad.backends.solidworks import build, new_part
from wingcad.geometry import Wing, layout
from wingcad.recipe import piece_recipe
from wingcad.spec import load_spec


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--piece", type=int, default=1)
    ap.add_argument("--out", default="out")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    spec = load_spec(a.spec)
    wing = Wing(spec)
    p = layout(spec)[a.piece - 1]
    if p.z0 != 0:
        print("note: pieces after the first are built at their place along the span, not moved to z = 0")
    piece = piece_recipe(wing, p, smooth=True)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    app, part = new_part()
    print(f"{piece.name}: {p.z0:.0f}-{p.z1:.0f} mm, {len(piece.cutters)} cutters")
    left = build(app, part, piece, a.verbose).bodies()
    for ext in ("SLDPRT", "STEP", "STL"):
        path = str(out / f"{piece.name}.{ext}")
        t = time.time()
        ok = part.SaveAs3(path, 0, 2)  # silent, copy for exports
        print(f"  {'saved' if ok == 0 else f'FAILED ({ok})'} {path} ({time.time() - t:.0f} s)")
    return 0 if len(left) == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
