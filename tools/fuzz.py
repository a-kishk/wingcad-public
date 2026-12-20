"""Build random wings to STL and layer-check every piece: finds the specs wingcad gets wrong.

Each wing draws its airfoil from the library, its span, chords, taper point, incidence, rib preset and
pitches, sometimes panel breaks (multi-panel planform), and sometimes an aileron with a servo pocket. A wing the spec checks refuse up front (too
little wall around the spar, no room for the servo) is skipped, not a failure. Failing specs and their
logs are kept in --out for a rerun by hand.

    python tools/fuzz.py --count 40 --seed 7 --out out/fuzz
"""
import argparse
import contextlib
import io
import random
import sys
import time
from pathlib import Path

import yaml

from wingcad import cli
from wingcad.geometry import Wing
from wingcad.spec import RIB_PRESETS, load_spec

AIRFOILS = sorted(p.stem for p in (Path(cli.__file__).parent / "airfoils").glob("*.dat")) + ["naca2412", "naca4412"]


def random_spec(rng: random.Random, i: int) -> dict:
    span = rng.choice([300.0, 450.0, 600.0, 800.0])
    n = int(span // 300)  # pieces of 200 to 400 mm
    root = rng.uniform(180.0, 380.0)
    tip = root * rng.uniform(0.5, 1.0)
    preset = rng.choice(sorted(RIB_PRESETS))
    ribs = dict(RIB_PRESETS[preset])
    if preset != "wide":
        ribs["front_pitch"] = rng.choice([8.0, 10.0, 15.0, 20.0])
        ribs["rear_pitch"] = ribs["front_pitch"] * rng.choice([1, 2])
    d = {
        "name": f"fuzz{i:03d}",
        "airfoil": rng.choice(AIRFOILS),
        "span": span,
        "root_chord": round(root, 1),
        "tip_chord": round(tip, 1),
        "incidence_root": round(rng.uniform(0.0, 6.0), 1),
        "scale_center": [round(rng.uniform(-5, 15), 1), round(rng.uniform(-3, 8), 1)],
        "ribs": ribs,
        # MK3's 16 mm rod only fits thick roots: scale it with the chord, or most wings fail the spar check
        "spar": {"rod": float(max(4, round(root * rng.uniform(0.025, 0.045))))},
        "pieces": {"cuts": [round(span * (k + 1) / (n + 1) + rng.uniform(-30, 30)) for k in range(n)]},
    }
    if rng.random() < 0.4:
        # one or two panel breaks: each bends the chord, the sweep and maybe the incidence
        zs = sorted(rng.sample([0.25, 0.4, 0.55, 0.7], rng.choice([1, 2])))
        d["sections"] = []
        for f in zs:
            sec = {"z": round(span * f), "chord": round((root + (tip - root) * f) * rng.uniform(0.9, 1.05), 1),
                   "le": round(rng.uniform(0.0, 0.08) * root, 1)}
            if rng.random() < 0.5:
                sec["incidence"] = round(rng.uniform(0.0, 6.0), 1)
            d["sections"].append(sec)
        d["tip_le"] = round(max(s["le"] for s in d["sections"]) + rng.uniform(0.0, 0.05) * root, 1)
    if rng.random() < 0.3:
        start = round(span * rng.uniform(0.3, 0.5))
        d["aileron"] = {"enabled": True, "start": float(start), "span": round(span * 0.4),
                        "chord_start": round(tip * 0.35), "chord_end": round(tip * 0.3)}
        if rng.random() < 0.5:
            d["servo"] = {"enabled": True, "end": "inboard"}
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=40)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="out/fuzz")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(a.seed)
    failed, refused = [], 0
    for i in range(a.count):
        d = random_spec(rng, i)
        path = out / f"{d['name']}.yaml"
        path.write_text(yaml.safe_dump(d, sort_keys=False))
        t = time.time()
        log = io.StringIO()
        try:
            Wing(load_spec(path))
        except ValueError as exc:  # the spec checks refuse it (e.g. no room for the servo): not a bug
            refused += 1
            path.unlink()
            print(f"{d['name']}: refused ({exc})", flush=True)
            continue
        try:
            with contextlib.redirect_stdout(log):
                code = cli.main(["build", str(path), "--out", str(out / d["name"])])
        except Exception as exc:  # a crash is a finding too
            code, log = 1, io.StringIO(f"{log.getvalue()}\n{type(exc).__name__}: {exc}")
        if code == 2:
            refused += 1
            path.unlink()
            status = "refused (spar check)"
        elif code:
            failed.append(path)
            (out / f"{d['name']}.log").write_text(log.getvalue())
            status = "FAIL"
        else:
            path.unlink()
            status = "ok"
        print(f"{d['name']} {d['airfoil']:>9} {d['root_chord']:5.0f}/{d['tip_chord']:5.0f} mm "
              f"{d['ribs']['pattern']:>9}{' panels' if 'sections' in d else ''}{' aileron' if 'aileron' in d else ''}: {status} ({time.time() - t:.0f} s)",
              flush=True)
    print(f"{a.count} wings: {len(failed)} failed, {refused} refused by the spec checks")
    for p in failed:
        print(f"  {p} (log: {p.with_suffix('.log')})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
