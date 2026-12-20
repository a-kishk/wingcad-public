"""Writes a STEP piece with a known fault, so CI can prove the fast STEP check (`wingcad check --fast`) catches it.

quick_test piece 1 without the rear spar's slit: the rear spar hole is then closed off inside the skin, a hole in
every layer it runs through (its first 40 mm). The rib zones are left out too, to keep the build quick.

    python ci/missing_slit.py out/broken      # writes out/broken/missing_slit.step
"""
import sys
from pathlib import Path

from wingcad.backends import occ, step
from wingcad.geometry import Wing, layout
from wingcad.recipe import piece_recipe
from wingcad.spec import load_spec

out = Path(sys.argv[1] if len(sys.argv) > 1 else "out/broken")
out.mkdir(parents=True, exist_ok=True)
spec = load_spec(Path(__file__).parent.parent / "examples" / "quick_test.yaml")
piece = piece_recipe(Wing(spec), layout(spec)[0])
names = [c.name for c in piece.cutters]
assert "rear_spar slit" in names, names
piece.cutters = [c for c in piece.cutters if c.name != "rear_spar slit" and not c.name.startswith("ribs")]
part, missing = step.build(piece, spec.resolution.section_points)
assert missing == 0
occ.write_step(part, out / "missing_slit.step")
print(f"wrote {out / 'missing_slit.step'}: quick_test piece 1 without the rear spar slit (and no ribs)")
