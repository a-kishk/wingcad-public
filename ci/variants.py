"""Write the MK3 variants CI builds next to examples/mk3_right.yaml: python ci/variants.py [name ...]

  mk3_right_aileron    an aileron where MK3 has its own (about 350 to 940 mm from the root), both end caps
  mk3_right_servo      a deeper aileron (MK3's wing is thick enough behind the hinge there) with the MK3
                       servo pocket at its inboard end
  mk3_right_freehand   its truss copied into freehand ribs as the window does, then edited: every other rib
                       dropped, ribs ending inside the wing, one at the 80 degree limit, extra discs and a band
  mk3_right_honeycomb  the Honeycomb preset with denser cells ahead of the spar (the two meet on a seam),
                       around the servo variant's aileron and pocket
"""
import sys
from pathlib import Path

import yaml

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SERVO_AILERON = {"enabled": True, "start": 350.0, "span": 590.0, "chord_start": 100.0, "chord_end": 60.0}


def variant(name: str) -> dict:
    d = yaml.safe_load((EXAMPLES / "mk3_right.yaml").read_text())
    d["name"] = name
    if name == "mk3_right_aileron":
        d["aileron"] = {"enabled": True, "start": 350.0, "span": 590.0, "chord_start": 70.0, "chord_end": 45.0}
        d["caps"] = {"enabled": True}
    elif name == "mk3_right_servo":
        d["aileron"] = dict(SERVO_AILERON)
        d["servo"] = {"enabled": True, "end": "inboard"}
    elif name == "mk3_right_freehand":
        from wingcad.geometry import Wing
        from wingcad.planform import grid_as_freehand
        from wingcad.spec import load_spec
        lines, discs = grid_as_freehand(Wing(load_spec(EXAMPLES / "mk3_right.yaml")))
        d["ribs"] = {"pattern": "freehand", "pillar_bands": [[120.0, 135.0]],
                     "lines": lines[::2] + [[-40.0, 100.0, 60.0, 200.0], [30.0, 350.0, 30.0, 650.0],
                                            [-60.0, 800.0, 113.4, 830.6]],
                     "pillar_discs": discs[::3] + [[100.0, 500.0, 15.0]]}
    elif name == "mk3_right_honeycomb":
        from wingcad.spec import RIB_PRESETS
        d["ribs"] = {**RIB_PRESETS["honeycomb"], "front_pitch": 8.0, "rear_pitch": 12.0}
        d["aileron"] = dict(SERVO_AILERON)
        d["servo"] = {"enabled": True, "end": "inboard"}
    elif name != "mk3_right":
        raise SystemExit(f"unknown variant {name}")
    return d


if __name__ == "__main__":
    for name in sys.argv[1:]:
        if name.startswith("mk3_right_"):  # the others (mk3_right, tailplane, fin) are examples of their own
            (EXAMPLES / f"{name}.yaml").write_text(yaml.safe_dump(variant(name), sort_keys=False))
