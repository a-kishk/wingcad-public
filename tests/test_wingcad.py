import contextlib
import os
from pathlib import Path

import numpy as np
import pytest

from wingcad.airfoil import load_dat, naca4
from wingcad.backends import mesh
from wingcad.check import check_layers
from wingcad.geometry import Aileron, Wing, aileron_layout, layout
from wingcad.recipe import aileron_recipe, piece_recipe
from shapely.geometry import Point, Polygon

from wingcad.planform import grid_as_freehand, hole_clearance, planform, section
from wingcad.spec import (RIB_PRESETS, Section, line_angle, line_problem, load_spec, save_spec, spec_to_dict,
                          upgrade_ribs, validate)

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture(scope="module")
def quick():
    return Wing(load_spec(EXAMPLES / "quick_test.yaml"))


def test_naca_is_unit_chord():
    f = naca4("2415")
    assert f.x[0] == 0 and f.x[-1] == 1
    assert abs((f.upper - f.lower).max() - 0.15) < 0.002


def test_mk3_airfoil_loads():
    f = load_dat(EXAMPLES / "airfoils" / "mk3.dat")
    assert 0.14 < (f.upper - f.lower).max() < 0.15
    assert f.upper[len(f.x) // 3] > f.lower[len(f.x) // 3]


def test_layout_overlaps_by_adjoining_length(quick):
    spec = quick.spec
    pieces = layout(spec)
    assert [(p.z0, p.z1) for p in pieces] == [(0, 120), (100, 200)]
    assert not pieces[0].plug and pieces[0].sleeve
    assert pieces[1].plug and not pieces[1].sleeve


def test_spar_is_straight_and_at_origin(quick):
    for z in (0, 50, 200):
        assert np.allclose(quick.hole_center("front_spar", z), (0, 0))


def test_incidence_lifts_leading_edge(quick):
    pts = np.array(quick.outline(0).exterior.coords)
    le, te = pts[np.argmin(pts[:, 0])], pts[np.argmax(pts[:, 0])]
    assert le[1] > te[1]


@pytest.mark.parametrize("index", [0, 1])
def test_pieces_pass_layer_check(quick, index):
    p = layout(quick.spec)[index]
    part = mesh.build(piece_recipe(quick, p), quick.spec.resolution.section_points)
    assert part.status().name == "NoError"
    result = check_layers(mesh.saved(part), 0.25)
    assert result.ok, result.summary()


def test_plug_is_shrunk_by_sleeve_offset(quick):
    p = layout(quick.spec)[1]
    part = mesh.build(piece_recipe(quick, p), 240)
    plug = part.slice(5.0).bounds()  # the outline's extent: the plug is ribbed, with the spar hole
    expected = quick.outline(p.z0 + 5).buffer(-quick.spec.pieces.sleeve_offset, join_style=2).bounds
    assert np.allclose([plug[i] for i in (0, 1, 3)], [expected[i] for i in (0, 1, 3)], atol=0.05)
    # behind the trailing edge the fin under the full section's TE sticks out, but stays short of it
    assert expected[2] - 0.05 < plug[2] < quick.outline(p.z0 + 5).bounds[2]


def test_ribs_are_cut(quick):
    """A ribbed layer has a much longer outline than the bare airfoil (every slit adds two walls)."""
    p = layout(quick.spec)[0]
    part = mesh.build(piece_recipe(quick, p), 240)
    polys = part.slice(60.0).to_polygons()
    length = sum(np.linalg.norm(np.diff(np.r_[r, r[:1]], axis=0), axis=1).sum() for r in polys)
    assert length > 1.5 * quick.outline(60).exterior.length


def test_shared_nodes_are_built_once(quick, monkeypatch):
    """Each rib zone's parts share the lattice, wing and side lofts: one build makes each loft once, and gives
    the same part as evaluating every node afresh."""
    lofts = []
    loft = mesh._loft
    monkeypatch.setattr(mesh, "_loft", lambda node, n: lofts.append(id(node)) or loft(node, n))
    n = quick.spec.resolution.section_points
    for p in layout(quick.spec):
        recipe = piece_recipe(quick, p)
        lofts.clear()
        part = mesh.build(recipe, n)
        assert len(lofts) == len(set(lofts))
        once = len(lofts)
        with monkeypatch.context() as m:
            m.setattr(mesh, "evaluate", lambda node, n=400, cache=None: mesh._evaluate(node, n, {}))
            lofts.clear()
            fresh = mesh.build(recipe, n)
        assert len(lofts) > once
        assert abs(part.volume() - fresh.volume()) < 1e-2
        assert check_layers(mesh.saved(part), 0.25).ok


def _variant(**changes):
    """quick_test with some fields changed (dotted keys for nested ones)."""
    spec = load_spec(EXAMPLES / "quick_test.yaml")
    for key, value in changes.items():
        obj = spec
        *path, last = key.split("__")
        for k in path:
            obj = getattr(obj, k)
        setattr(obj, last, value)
    validate(spec)
    return Wing(spec)


def _preset(name, **changes):
    return {"ribs__" + k: v for k, v in {**RIB_PRESETS[name], **changes}.items()}


@pytest.mark.parametrize("changes", [
    _preset("diamond", front_pitch=12.5, rear_pitch=12.5, pillar_bands=[[-12.0, 12.0], [60.0, None]]),
    _preset("wide"),
    _preset("truss"),
    # edited patterns: other angles, uneven pitches, a moved node column, bands and nodes together
    _preset("diamond", angle=30.0, front_pitch=8.0, rear_pitch=16.0, offset=5.0, pillar_lines=[5.0]),
    _preset("truss", angle=60.0, front_pitch=12.0, rear_pitch=24.0, origin_z=7.0, pillar_bands=[[40.0, 50.0]]),
    {"dihedral": 0.5, **_preset("wide")},
    _preset("honeycomb"),
    # stretched cells, uneven pitches meeting on a seam, a pillar line off the columns, bands
    _preset("honeycomb", angle=45.0, front_pitch=8.0, rear_pitch=16.0, offset=5.0, wall=6.0, pillar_lines=[5.0, 60.0]),
    _preset("honeycomb", angle=70.0, front_pitch=12.0, rear_pitch=12.0, origin_z=7.0, pillar_bands=[[40.0, 50.0]]),
    {"tip_airfoil": "sd7062"},  # a library airfoil at the tip, blended from the root's NACA 2415
    # SD7062's camber line hooks at the LE: the camber split used to kink there and ribs cut the nose off
    {"airfoil": "sd7062", "incidence_root": 2.0, "root_chord": 280.0, "tip_chord": 250.0},
    # three panels: kinks in both pieces, an airfoil and a twist change, swept tip
    {"sections": [Section(60.0, 196.0, le=6.0), Section(150.0, 172.0, le=10.0, airfoil="naca4415", incidence=1.0)],
     "tip_le": 14.0},
])
def test_rib_patterns_and_dihedral_pass_layer_check(changes):
    wing = _variant(**changes)
    assert hole_clearance(wing)[0] > 1.0
    for p in layout(wing.spec):
        part = mesh.build(piece_recipe(wing, p), wing.spec.resolution.section_points)
        result = check_layers(mesh.saved(part), 0.25)
        assert result.ok, result.summary()


def test_mk3_piece1_stl_passes_layer_check():
    """The truss's spanwise rib on the spar column, where the front and rear ribs meet: the saved STL
    used to get a sliver at 79.9 mm that the exact part did not have."""
    wing = Wing(load_spec(EXAMPLES / "mk3_right.yaml"))
    p = layout(wing.spec)[0]
    part = mesh.build(piece_recipe(wing, p), wing.spec.resolution.section_points)
    saved = mesh.saved(part)
    for z in np.arange(70.1, 90, 0.2):  # piece 1 starts at the root, so the part's z is the span
        assert len([c for c in saved.slice(float(z)).decompose() if c.area() >= 0.5]) == 1, z


def test_old_pattern_names_still_load(tmp_path):
    # the GUI used to save every field, so old files carry the other patterns' fields too
    old = {"front_pitch": 20.0, "rear_pitch": 40.0, "angle": 45.0, "origin_z": 0.0, "pillar_lines": [0.0, 80.0],
           "pillar_node_radius": 10.0, "square_pitch": 30.0, "square_offset": 7.0, "pillar_bands": [[0.0, 10.0]]}
    lattice = upgrade_ribs({**old, "pattern": "lattice"})
    assert lattice["pattern"] == "truss" and lattice["pillar_bands"] == [] and lattice["pillar_lines"] == [0.0, 80.0]
    assert "square_pitch" not in lattice
    squares = upgrade_ribs({**old, "pattern": "squares"})
    assert squares["pattern"] == "diamond" and squares["front_pitch"] == squares["rear_pitch"] == 15.0
    assert squares["offset"] == 7.0 and squares["pillar_lines"] == [] and squares["pillar_bands"] == [[0.0, 10.0]]
    mk3 = upgrade_ribs({**old, "pattern": "mk3"})
    assert {k: mk3[k] for k in RIB_PRESETS["wide"]} == RIB_PRESETS["wide"]

    text = (EXAMPLES / "quick_test.yaml").read_text().replace("ribs:\n", "ribs:\n  pattern: mk3\n  square_pitch: 99\n")
    path = tmp_path / "old.yaml"
    path.write_text(text)
    spec = load_spec(path)
    assert spec.ribs.pattern == "diamond" and spec.ribs.front_pitch == 25.0 and spec.ribs.offset == 8.2


def test_grid_has_nodes_where_asked():
    wing = _variant(**_preset("diamond", front_pitch=15.0, rear_pitch=15.0, offset=7.0, origin_z=5.0))
    plan = planform(wing)
    for node in [(7.0, 5.0 + 30.0), (37.0, 5.0 + 60.0), (22.0, 5.0 + 45.0)]:
        through = [r for r in plan.ribs if r.distance(Point(node)) < 1e-6]
        assert len(through) == 2, node


def test_angle_and_uneven_pitch_place_nodes():
    """Diagonals at 30 degrees from the span: nodes every 2 * pitch / tan(30) along each column,
    10 mm columns ahead of x = 4 and 20 mm columns behind it, each with a spanwise rib in a truss."""
    wing = _variant(**_preset("truss", angle=30.0, front_pitch=10.0, rear_pitch=20.0, offset=4.0, origin_z=0.0))
    plan = planform(wing)
    t = np.tan(np.radians(30.0))
    for x, z in [(4.0, 2 * 10 / t), (4.0, 2 * 20 / t), (-6.0, 10 / t), (24.0, 20 / t), (44.0, 2 * 20 / t)]:
        through = [r for r in plan.ribs if r.distance(Point(x, z)) < 1e-6]
        assert len(through) >= 3, (x, z)  # two diagonals and the spanwise rib
    assert not [r for r in plan.ribs if r.distance(Point(14.0, 3 * 20 / t)) < 1e-6]  # no column at 14 behind


def test_honeycomb_cells():
    """Regular hexagons: 10 mm columns, walls 10 / sin(60) long, three walls at every corner, every cell
    corner on a pillar line in a full-depth disc and nothing chordwise."""
    wing = _variant(**_preset("honeycomb", origin_z=3.0))
    plan = planform(wing)
    wall = 10 / np.sin(np.radians(60))
    h = 10 / np.tan(np.radians(60))
    corners = [(0.0, 3.0), (0.0, 3.0 + wall), (10.0, 3.0 + wall + h), (-10.0, 3.0 + 2 * wall + h), (20.0, 3.0)]
    for x, z in corners:
        assert len([r for r in plan.ribs if r.distance(Point(x, z)) < 1e-6]) == 3, (x, z)
    assert not [r for r in plan.ribs if r.distance(Point(0.0, 3.0 + wall + h)) < 0.5]  # mid-cell on column 0
    for r in plan.ribs:
        for seg in getattr(r, "geoms", [r]):
            (xa, za), (xb, zb) = seg.coords[0], seg.coords[-1]
            assert line_angle([xa, za, xb, zb]) < 60.0 + 1e-6
    for x, z in corners[:2]:
        assert plan.full_depth.contains(Point(x, z))
    assert not plan.full_depth.contains(Point(10.0, 3.0 + wall + h))  # column 10 is not a pillar line
    lines, discs = grid_as_freehand(wing)
    assert lines and all(not line_problem(l) for l in lines) and [0.0, 3.0, 3.0] in discs


def test_honeycomb_wall_is_checked():
    with pytest.raises(ValueError, match="wall"):
        _variant(**_preset("honeycomb", wall=0.5))


def test_section_preview_shows_slits():
    wing = _variant(**_preset("wide"))
    s = section(wing, 50.0)
    assert not s.adjoining and len(s.slits) > 5
    assert section(wing, 110.0).adjoining  # quick_test is cut at 100 with a 20 mm adjoining section


def test_spec_round_trip(tmp_path):
    wing = _variant(**_preset("diamond", pillar_bands=[[0.0, 10.0], [50.0, None]]))
    path = tmp_path / "wing.yaml"
    wing.spec.airfoil = "naca2415"
    save_spec(wing.spec, path)
    again = load_spec(path)
    assert spec_to_dict(again) == spec_to_dict(wing.spec)


def test_sections_bend_the_planform(tmp_path):
    wing = _variant(incidence_root=0.0, tip_le=30.0,
                    sections=[Section(80.0, 190.0, le=20.0, airfoil="naca0012", incidence=1.0)])
    spec = wing.spec
    assert (spec.chord(40), spec.chord(80), spec.chord(140)) == (195.0, 190.0, 175.0)
    assert (spec.incidence(40), spec.incidence(80), spec.incidence(200)) == (0.5, 1.0, 1.0)  # blank tip: as the last
    assert wing.foil(80) is wing.foil(200) and wing.foil(40).name == "NACA 2415~NACA 0012"
    le0 = -0.28 * 200  # the spar is the origin, 28% back
    for z, le in [(40, 10.0), (200, 30.0)]:  # the leading edge is straight from station to station
        x = wing._place(np.array([[0.0, 0.0]]), z, wing.foil(z))[0, 0]
        assert abs(x - le0 - le) < 0.05, z
    full = wing.airfoil_outline(80).bounds
    assert abs(full[2] - full[0] - 190) < 0.2
    # a station on the straight taper changes nothing
    plain, kinked = _variant(), _variant(sections=[Section(100.0, 180.0)])
    for z in (50.0, 150.0):
        assert plain.airfoil_outline(z).symmetric_difference(kinked.airfoil_outline(z)).area < 1e-6
    path = tmp_path / "wing.yaml"
    save_spec(spec, path)
    assert spec_to_dict(load_spec(path)) == spec_to_dict(spec)
    for bad in ([Section(0.0, 190.0)], [Section(210.0, 190.0)], [Section(80.0, -1.0)],
                [Section(120.0, 180.0), Section(80.0, 190.0)]):
        with pytest.raises(ValueError, match="section"):
            _variant(sections=bad)


def test_bad_pattern_is_rejected():
    with pytest.raises(ValueError, match="pattern"):
        _variant(**{"ribs__pattern": "hexagons"})
    with pytest.raises(ValueError, match="angle"):
        _variant(**{"ribs__angle": 90.0})
    with pytest.raises(ValueError, match="pitch"):
        _variant(**{"ribs__rear_pitch": 0.5})


def test_gui_field_text_round_trip():
    pytest.importorskip("tkinter")
    pytest.importorskip("matplotlib")
    from wingcad.gui import from_text, to_text
    for kind, value in [("floats", [300.0, 700.0]), ("pair", [9.0, 7.6]), ("optfloat", None),
                        ("bands", [[-12.0, 12.0], [160.0, None]]), ("float", 17.45),
                        ("sections", [{"z": 350.0, "chord": 250.0, "le": 8.5},
                                      {"z": 600.0, "chord": 200.0, "airfoil": "sd7037", "incidence": -1.5}])]:
        assert from_text(kind, to_text(kind, value), "x") == value
    with pytest.raises(ValueError):
        from_text("bands", "10-20", "Full-depth bands")
    with pytest.raises(ValueError, match="le=mm"):
        from_text("sections", "350 250 sweep=8", "Panel breaks")


def test_build_progress_events(tmp_path, capsys):
    """`wingcad build --progress` reports stages the window can follow, ending at 100 %."""
    from wingcad.cli import main
    from wingcad.progress import BuildState, parse
    assert main(["build", str(EXAMPLES / "quick_test.yaml"), "--piece", "2", "--progress", "--out", str(tmp_path)]) == 0
    state, seen = BuildState(), []
    for line in capsys.readouterr().out.splitlines():
        ev = parse(line)
        if ev:
            state.feed(ev)
            seen.append((ev["event"], ev.get("stage")))
            assert 0 <= state.fraction <= 1
    assert ("stage", "stl") in seen and ("stage", "check") in seen
    assert state.pieces == [2] and state.results[2]["check"] is True and "stl" in state.results[2]
    assert state.fraction == 1.0
    assert "Piece 2 (1 of 1 to build): layer check" in state.describe()
    # the build folder keeps the log, without the progress lines, naming this copy and the command
    log = (tmp_path / "build.log").read_text(encoding="utf-8")
    assert log.startswith("wingcad ") and "@wingcad" not in log and "--progress" not in log
    assert "> wingcad build" in log and "PASS" in log and log.endswith("\n")


def test_version_and_bug_report(tmp_path, monkeypatch, capsys):
    """One version everywhere (pyproject, --version, the log, a bug report), and errors kept in the log."""
    import tomllib
    import urllib.parse
    import wingcad
    from wingcad import desktop
    from wingcad.cli import main
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())["project"]
    assert project["version"] == wingcad.__version__
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.startswith(f"wingcad {wingcad.__version__} (")
    monkeypatch.setattr(desktop, "settings_dir", lambda: tmp_path)
    assert desktop.last_error() == ""
    desktop.log_error("Traceback: first")
    desktop.log_error("Traceback (most recent call last):\n  boom\nValueError: second")
    assert desktop.last_error().endswith("ValueError: second") and "first" not in desktop.last_error()
    url = desktop.issue_url("x" * 20000)
    assert url.startswith(wingcad.ISSUES_URL + "?") and len(url) < 3 * (desktop.ISSUE_BODY_LIMIT + 1000)
    body = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["body"][0]
    assert wingcad.version_line() in body and wingcad.system_line() in body


def test_build_rejects_unknown_piece(tmp_path):
    from wingcad.cli import main
    assert main(["build", str(EXAMPLES / "quick_test.yaml"), "--piece", "5", "--out", str(tmp_path)]) == 2


def test_step_without_opencascade_is_refused_up_front(tmp_path, capsys, monkeypatch):
    """The default installer has no OpenCascade: --step and STEP checks stop with the hint, before any work."""
    from wingcad import STEP_MISSING, cli
    monkeypatch.setattr(cli, "step_available", lambda: False)
    assert cli.main(["build", str(EXAMPLES / "quick_test.yaml"), "--step", "--out", str(tmp_path)]) == 2
    assert cli.main(["check", str(tmp_path / "x.step")]) == 2
    assert capsys.readouterr().out.count(STEP_MISSING) == 2
    assert not any(tmp_path.iterdir())


def test_sldprt_without_solidworks_is_refused_up_front(tmp_path, capsys):
    """No SolidWorks here (CI, Linux): --sldprt stops with the hint before any work."""
    from wingcad import SOLIDWORKS_MISSING, cli, solidworks_available
    assert not solidworks_available()
    assert cli.main(["build", str(EXAMPLES / "quick_test.yaml"), "--sldprt", "--out", str(tmp_path)]) == 2
    assert SOLIDWORKS_MISSING in capsys.readouterr().out
    assert not any(tmp_path.iterdir())


def test_sldprt_build_calls_the_solidworks_backend(tmp_path, capsys, monkeypatch):
    """--sldprt hands each wing piece's smooth recipe to the SolidWorks backend (faked here: CI has no
    SolidWorks) and reports the file; a piece left in several bodies fails the build."""
    import sys
    import types

    import wingcad.backends
    from wingcad import cli
    from wingcad.progress import BuildState, parse
    built = []

    def build_base(recipes, path, verbose=False, app=None):
        assert app == "app"  # made in the session main_app reached, not the one a Dispatch would
        built.append(([r.name for r in recipes], Path(path).name))
        Path(path).write_text("base")
        return path

    def build_to_file(recipe, path, verbose=False, tick=None, keep_open=False, base=None, mirrored=None, app=None):
        assert app == "app"  # the session main_app reached
        built.append((recipe.name, path and Path(path).name, mirrored and Path(mirrored).name, keep_open,
                      Path(base).name))
        tick(1, 1)
        for f in (path, mirrored):
            if f:
                Path(f).write_text("part")
        return bodies
    fake = types.ModuleType("wingcad.backends.solidworks")
    fake.build_to_file, fake.build_base = build_to_file, build_base
    fake.main_app = lambda: ("app", 1)
    fake._close = lambda app, path: None
    fake.still_views = lambda app, own=False: contextlib.nullcontext()
    monkeypatch.setattr(cli, "sw_sessions", lambda requested, jobs: min(jobs, 1))  # the fake can't reach workers
    monkeypatch.setitem(sys.modules, "wingcad.backends.solidworks", fake)
    monkeypatch.setattr(wingcad.backends, "solidworks", fake, raising=False)
    monkeypatch.setattr(cli, "solidworks_available", lambda: True)
    bodies = 1
    args = ["build", str(EXAMPLES / "quick_test.yaml"), "--sldprt", "--no-check", "--progress", "--out", str(tmp_path)]
    assert cli.main(args) == 0
    assert built == [(["quick_test_piece1", "quick_test_piece2"], "quick_test_base.SLDPRT"),  # the base part first
                     ("quick_test_piece1", None, "quick_test_piece1.SLDPRT", False, "quick_test_base.SLDPRT"),
                     ("quick_test_piece2", None, "quick_test_piece2.SLDPRT", True, "quick_test_base.SLDPRT")]
    state = BuildState()
    out = capsys.readouterr().out
    for line in out.splitlines():
        if (ev := parse(line)):
            state.feed(ev)
    assert state.stages == ["stl", "sldprt"] and state.fraction == 1.0
    assert all("sldprt" in r for r in state.results.values())
    assert "NOTE: the SolidWorks part sits at its place along the span" in out  # piece 2 starts at 100 mm
    # built again unchanged: the base part and both pieces are kept, SolidWorks isn't asked for anything
    built.clear()
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert built == [] and out.count("(unchanged since the last build, kept)") >= 3
    assert "SLDPRT base part" in out and '"kind": "sldprt"' in out and '"kept": true' in out
    # a piece file changed since (opened and saved in SolidWorks): that piece is built again, from the kept base
    (tmp_path / "quick_test_piece2.SLDPRT").write_text("edited")
    assert cli.main(args) == 0
    assert built == [("quick_test_piece2", None, "quick_test_piece2.SLDPRT", True, "quick_test_base.SLDPRT")]
    capsys.readouterr()
    # a new base part builds every piece again: they are linked to it
    built.clear()
    (tmp_path / "quick_test_base.SLDPRT").write_text("edited")
    assert cli.main(args) == 0
    assert [b[0] for b in built] == [["quick_test_piece1", "quick_test_piece2"], "quick_test_piece1", "quick_test_piece2"]
    capsys.readouterr()
    bodies = 2
    assert cli.main(args[:-2] + ["--piece", "1", "--out", str(tmp_path / "two")]) == 1
    assert "SolidWorks FAILED: 2 bodies left" in capsys.readouterr().out
    bodies = 1  # SLDPRT alone: no STL, no layer check
    assert cli.main(args[:-2] + ["--no-stl", "--piece", "1", "--out", str(tmp_path / "alone")]) == 0
    assert sorted(f.name for f in (tmp_path / "alone").iterdir()) == ["build.log", "quick_test_base.SLDPRT",
                                                                      "quick_test_parts.txt", "quick_test_piece1.SLDPRT",
                                                                      "wingcad-built.json"]
    assert '"stl": false' in capsys.readouterr().out
    assert cli.main(["build", str(EXAMPLES / "quick_test.yaml"), "--no-stl", "--out", str(tmp_path / "none")]) == 2
    # both halves: the left half as built and the right one mirrored, from one build
    both = tmp_path / "both.yaml"
    spec = load_spec(EXAMPLES / "quick_test.yaml")
    spec.pieces.sides = "both"
    save_spec(spec, both)
    built.clear()
    assert cli.main(["build", str(both), "--sldprt", "--no-stl", "--piece", "1", "--out", str(tmp_path / "b")]) == 0
    assert built[1] == ("quick_test_piece1", "quick_test_left_piece1.SLDPRT", "quick_test_piece1.SLDPRT", True,
                        "quick_test_base.SLDPRT")
    assert "mirrored about the Right Plane" in capsys.readouterr().out



def test_sldprt_base_part_is_kept_when_only_the_rib_pattern_changes(tmp_path, capsys, monkeypatch):
    """A rib pattern edit builds the SolidWorks pieces again but keeps the wing base part (it holds only the
    lofts and cylinders); a loft edit builds both again."""
    import sys
    import types

    import wingcad.backends
    from wingcad import cli
    calls = []

    def build_base(recipes, path, verbose=False, app=None):
        calls.append("base")
        Path(path).write_text("base")
        return path

    def build_to_file(recipe, path, verbose=False, tick=None, keep_open=False, base=None, mirrored=None, app=None):
        calls.append(recipe.name)
        for f in (path, mirrored):
            if f:
                Path(f).write_text("part")
        return 1
    fake = types.ModuleType("wingcad.backends.solidworks")
    fake.build_to_file, fake.build_base = build_to_file, build_base
    fake.main_app = lambda: ("app", 1)
    fake._close = lambda app, path: None
    fake.still_views = lambda app, own=False: contextlib.nullcontext()
    monkeypatch.setattr(cli, "sw_sessions", lambda requested, jobs: min(jobs, 1))
    monkeypatch.setitem(sys.modules, "wingcad.backends.solidworks", fake)
    monkeypatch.setattr(wingcad.backends, "solidworks", fake, raising=False)
    monkeypatch.setattr(cli, "solidworks_available", lambda: True)
    spec_path, out = tmp_path / "wing.yaml", tmp_path / "out"
    spec = load_spec(EXAMPLES / "quick_test.yaml")

    def build():
        calls.clear()
        save_spec(spec, spec_path)
        assert cli.main(["build", str(spec_path), "--sldprt", "--no-stl", "--out", str(out)]) == 0
        return capsys.readouterr().out
    build()
    assert calls == ["base", "quick_test_piece1", "quick_test_piece2"]
    spec.ribs.front_pitch += 2
    log = build()
    assert calls == ["quick_test_piece1", "quick_test_piece2"]  # every piece, but not the base part
    assert "quick_test_base.SLDPRT  (unchanged since the last build, kept)" in log
    spec.ribs.height_root += 1  # the rib bodies' lofts change: a new base part, and the pieces linked to it
    build()
    assert calls == ["base", "quick_test_piece1", "quick_test_piece2"]


def test_sldprt_piece_solidworks_fails_on_is_built_once_more(tmp_path, capsys, monkeypatch):
    """A piece SolidWorks fails on (a Combine it makes the next time: bullshit5 piece 2) is built once more after
    the other pieces, in a new part; it fails the build only if it fails again."""
    import sys
    import types

    import wingcad.backends
    from wingcad import cli
    calls, fails = [], {}

    def build_base(recipes, path, verbose=False, app=None):
        Path(path).write_text("base")
        return path

    def build_to_file(recipe, path, verbose=False, tick=None, keep_open=False, base=None, mirrored=None, app=None):
        calls.append(recipe.name)
        if fails.get(recipe.name, 0):
            fails[recipe.name] -= 1
            raise RuntimeError("holes and slits: Combine failed")
        for f in (path, mirrored):
            if f:
                Path(f).write_text("part")
        return 1
    fake = types.ModuleType("wingcad.backends.solidworks")
    fake.build_to_file, fake.build_base = build_to_file, build_base
    fake.main_app = lambda: ("app", 1)
    fake._close = lambda app, path: None
    fake.still_views = lambda app, own=False: contextlib.nullcontext()
    monkeypatch.setattr(cli, "sw_sessions", lambda requested, jobs: min(jobs, 1))
    monkeypatch.setitem(sys.modules, "wingcad.backends.solidworks", fake)
    monkeypatch.setattr(wingcad.backends, "solidworks", fake, raising=False)
    monkeypatch.setattr(cli, "solidworks_available", lambda: True)
    args = ["build", str(EXAMPLES / "quick_test.yaml"), "--sldprt", "--no-stl"]
    fails["quick_test_piece1"] = 1
    assert cli.main(args + ["--out", str(tmp_path / "once")]) == 0
    out = capsys.readouterr().out
    assert calls == ["quick_test_piece1", "quick_test_piece2", "quick_test_piece1"]  # after the others
    assert "SolidWorks failed (holes and slits: Combine failed): built again after the other pieces" in out
    assert "built again: SolidWorks made it this time" in out and "FAILED" not in out
    assert (tmp_path / "once" / "quick_test_piece1.SLDPRT").exists()
    # kept by the next build, like any piece built and saved
    calls.clear()
    assert cli.main(args + ["--out", str(tmp_path / "once")]) == 0
    assert calls == []
    capsys.readouterr()
    calls.clear()
    fails["quick_test_piece2"] = 2
    assert cli.main(args + ["--out", str(tmp_path / "twice")]) == 1
    assert calls == ["quick_test_piece1", "quick_test_piece2", "quick_test_piece2"]
    assert "SolidWorks FAILED again: holes and slits: Combine failed" in capsys.readouterr().out


RIB_PATTERN_EDITS = {
    "front_pitch": lambda s: setattr(s.ribs, "front_pitch", s.ribs.front_pitch + 2),
    "angle": lambda s: setattr(s.ribs, "angle", 50.0),
    "pattern": lambda s: setattr(s.ribs, "pattern", "diamond" if s.ribs.pattern != "diamond" else "truss"),
    "pillar_lines": lambda s: setattr(s.ribs, "pillar_lines", [0.0, 60.0]),
    "pillar_node_radius": lambda s: setattr(s.ribs, "pillar_node_radius", 8.0),
    "pillar_bands": lambda s: setattr(s.ribs, "pillar_bands", [[20.0, 40.0]]),
    "origin_z": lambda s: setattr(s.ribs, "origin_z", 5.0),
}
LOFT_EDITS = {
    "ribs.height_root": lambda s: setattr(s.ribs, "height_root", s.ribs.height_root + 1),
    "root_chord": lambda s: setattr(s, "root_chord", s.root_chord + 5),
    "spar.rod": lambda s: setattr(s.spar, "rod", s.spar.rod + 1),
}


@pytest.mark.parametrize("example", ["mk3_right", "tailplane"])
def test_base_bodies_change_with_the_lofts_but_not_with_the_rib_pattern(example):
    """The SolidWorks base part's key (the fingerprint of base_bodies) is the same for two loads of a spec and
    after any rib pattern edit, and changes when a loft or cylinder does."""
    from wingcad.backends.sections import base_bodies
    from wingcad.reuse import fingerprint

    def key(edit=None):
        spec = load_spec(EXAMPLES / f"{example}.yaml")
        if edit:
            edit(spec)
        wing = Wing(spec)
        return fingerprint(base_bodies([piece_recipe(wing, q, smooth=True) for q in layout(spec)]))
    k = key()
    assert key() == k
    for name, edit in RIB_PATTERN_EDITS.items():
        assert key(edit) == k, name
    for name, edit in LOFT_EDITS.items():
        assert key(edit) != k, name


def _solidworks_module(monkeypatch):
    """wingcad.backends.solidworks, imported with empty stand-ins for the COM modules it needs (not on this
    machine), for the parts of it that don't talk to SolidWorks. It is not left imported."""
    import importlib
    import sys
    import types

    import wingcad.backends
    for name in ("pythoncom", "win32com", "win32com.client"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["win32com.client"].VARIANT = None
    monkeypatch.delitem(sys.modules, "wingcad.backends.solidworks", raising=False)
    try:
        return importlib.import_module("wingcad.backends.solidworks")
    finally:
        sys.modules.pop("wingcad.backends.solidworks", None)
        if hasattr(wingcad.backends, "solidworks"):
            monkeypatch.delattr(wingcad.backends, "solidworks")


def test_slivers_are_found_without_measuring_bodies_their_box_rules_out(monkeypatch):
    """The SolidWorks build's sliver check reads a body's volume only where its bounding box can't decide, and
    finds the same bodies as with every volume read. Every body that stays is read, as before."""
    sw = _solidworks_module(monkeypatch)
    rng = np.random.default_rng(1)

    def check(vols, boxes):
        read = []

        def volume(i):
            read.append(i)
            return vols[i]
        found = sw._slivers(boxes, volume)
        want = [i for i, v in enumerate(vols) if v < sw.SLIVER * max(vols)]
        assert [i for i, _, _ in found] == want
        assert set(read) >= set(range(len(vols))) - set(want)  # what stays was measured
        for i, mm3, measured in found:
            assert measured == (i in read) and (mm3 == vols[i] if measured else mm3 == boxes[i] >= vols[i])
        assert len(read) == len(set(read))
        return read
    assert sw._slivers([], None) == []
    assert check([5000.0], [9000.0]) == [0]  # one body: no sliver, but measured (SolidWorks saves it differently if not)
    assert check([5000.0, 0.004], [9000.0, 0.02]) == [0]  # MK3 piece 2: the sliver's volume isn't read
    assert sorted(check([5000.0, 0.004], [9000.0, 2.0])) == [0, 1]  # a long thin sliver: its box can't tell
    assert sorted(check([5000.0, 4000.0], [9000.0, 8000.0])) == [0, 1]  # two real bodies: none is a sliver
    assert sorted(check([0.3, 5000.0, 0.01], [9000.0, 6000.0, 0.011])) == [0, 1, 2]  # the largest box is a sliver: all read
    for _ in range(300):
        vols = list(10 ** rng.uniform(-3, 4, rng.integers(1, 6)))
        check(vols, [v * 10 ** rng.uniform(0, 3) for v in vols])


def test_view_animation_is_off_during_a_solidworks_build_and_put_back(tmp_path, monkeypatch):
    """still_views turns SolidWorks' view animation off and puts the user's speed back, also after a build that
    was killed left it off (the note), and the build that owns the note removes it."""
    sw = _solidworks_module(monkeypatch)
    note = tmp_path / "note.txt"
    monkeypatch.setattr(sw, "ANIMATION_NOTE", note)

    class App:
        speed = 0.5

        def GetUserPreferenceDoubleValue(self, which):
            assert which == sw.VIEW_ANIMATION
            return self.speed

        def SetUserPreferenceDoubleValue(self, which, value):
            assert which == sw.VIEW_ANIMATION
            self.speed = value
    app = App()
    with sw.still_views(app):
        assert app.speed == 0 and float(note.read_text()) == 0.5
        with sw.still_views(app):  # a second session, or a worker under the build: the note stays
            assert app.speed == 0
        assert note.exists() and app.speed == 0.5
        app.speed = 0.0
    assert app.speed == 0.5 and not note.exists()
    with pytest.raises(RuntimeError):  # a failed build puts it back too
        with sw.still_views(app):
            raise RuntimeError
    assert app.speed == 0.5 and not note.exists()
    note.write_text("0.5")  # a killed build: the views left still, its note left behind
    app.speed = 0.0
    with sw.still_views(app):
        assert app.speed == 0 and note.exists()  # not its note: another session may still build
    assert app.speed == 0.5 and note.exists()
    app.speed = 0.0
    with sw.still_views(app, own=True):
        pass
    assert app.speed == 0.5 and not note.exists()
    app.speed = 0.0  # the user's own choice, no note: it stays
    with sw.still_views(app):
        assert float(note.read_text()) == 0.0
    assert app.speed == 0.0 and not note.exists()
    note.write_text("0.5")  # a stale note, but the user has set another speed since: theirs counts
    app.speed = 0.25
    with sw.still_views(app, own=True):
        assert app.speed == 0 and float(note.read_text()) == 0.25
    assert app.speed == 0.25 and not note.exists()


def test_sw_sessions():
    """SolidWorks sessions at once: one per core but one, as many as the free memory holds, never more than
    pieces; --jobs overrides."""
    from wingcad import cli
    assert cli.sw_sessions(0, 1) == 1 and cli.sw_sessions(0, 0) == 0 and cli.sw_sessions(2, 3) == 2
    cores = os.cpu_count() or 1
    free = cli.free_memory()
    want = max(1, cores - 1) if free is None else min(max(1, cores - 1), 1 + free // cli.SW_SESSION_MEMORY)
    assert cli.sw_sessions(0, 99) == min(want, 99)


def test_progress_weights_step():
    from wingcad.progress import BuildState, clock, time_left
    st = BuildState()
    st.feed({"event": "start", "pieces": [1, 2], "step": True})
    st.feed({"event": "stage", "piece": 2, "stage": "step-cut"})
    st.feed({"event": "progress", "done": 50, "total": 100})
    assert 0.5 < st.fraction < 1  # second of two pieces, halfway through its longest stage
    assert st.describe() == "Piece 2 of 2: STEP: cutting ribs and slits, 50 of 100"
    assert clock(65) == "1:05" and clock(3725) == "1:02:05"
    assert time_left(10, 0.5) == "" and time_left(600, 0.5) == "about 10 min left"


def test_settings_remember_recent(tmp_path):
    from wingcad.desktop import Settings
    specs = [tmp_path / f"w{i}.yaml" for i in range(3)]
    for p in specs:
        p.write_text("name: w\n")
    s = Settings(tmp_path / "cfg" / "settings.json")
    for p in specs + [specs[0]]:
        s.add_recent(p)
    specs[1].unlink()
    again = Settings(tmp_path / "cfg" / "settings.json")
    assert again.recent == [str(specs[0].resolve()), str(specs[2].resolve())]


def _aileron(**changes):
    """quick_test (cut at 100 mm) with an aileron from 40 to 180 mm, split at the cut."""
    base = {"aileron__enabled": True, "aileron__start": 40.0, "aileron__span": 140.0,
            "aileron__chord_start": 50.0, "aileron__chord_end": 45.0}
    return _variant(**{**base, **changes})


@pytest.mark.parametrize("changes", [
    {},
    {"aileron__start": 120.0, "aileron__span": 80.0},  # tip piece only, cut-out runs to the tip
    {"incidence_tip": 0.0, **_preset("wide")},         # twist, and full depth to the TE
    {"aileron__hinge_line": "square"},
])
def test_aileron_and_wing_pass_layer_check(changes):
    wing = _aileron(**changes)
    assert hole_clearance(wing)[0] > 1.0
    for recipe in [piece_recipe(wing, p) for p in layout(wing.spec)] + aileron_recipe(wing):
        part = mesh.build(recipe, wing.spec.resolution.section_points)
        result = check_layers(mesh.saved(part), 0.25)
        assert result.ok, f"{recipe.name}: {result.summary()}"


def test_aileron_shape_matches_mk3():
    """Round nose on the hinge line, touching both skins; wing cove `gap` clear of it all round."""
    wing = _aileron()
    ail, a = Aileron(wing), wing.spec.aileron
    for z in (50.0, 110.0, 170.0):
        x, y, r = wing.nose(z)
        nose = ail.outline(z)
        assert abs(nose.bounds[0] - (x - r)) < 0.05                               # semicircle ahead of the hinge
        assert abs(nose.bounds[2] - wing.airfoil_outline(z).bounds[2]) < 1e-6     # runs to the TE
        cove = wing.outline(z, notched=True)
        assert abs(cove.distance(nose) - a.gap) < 0.05
        assert cove.distance(Point(x, y)) > r + a.gap - 0.05
    # chord from the hinge line to the TE at both ends, and a straight axle through the nose centres
    for z, c in ((a.start, a.chord_start), (a.end, a.chord_end)):
        assert abs(wing.airfoil_outline(z).bounds[2] - wing.nose(z)[0] - c) < 1e-6
        assert np.allclose(wing.hole_center("axle", z), wing.nose(z)[:2])


def test_aileron_is_split_at_the_cuts():
    wing = _aileron()
    parts = aileron_layout(wing.spec)
    assert [(p.z0, p.z1, p.plug, p.sleeve) for p in parts] == [(40, 120, False, True), (100, 180, True, False)]
    assert wing.notch_span() == (35.0, 185.0) and wing.sockets() == [(5.0, 35.0), (185.0, 200.0)]
    assert [h.name for h in wing.holes(20.0, 0)][-1] == "axle" and "axle" not in [h.name for h in wing.holes(60.0, 0)]
    assert not aileron_layout(_variant().spec)  # off by default


def test_aileron_spec_is_checked():
    with pytest.raises(ValueError, match="too short"):
        _aileron(**{"aileron__start": 70.0, "aileron__span": 50.0})  # 70-100 can't hold a 20 mm sleeve
    with pytest.raises(ValueError, match="chord_end"):
        _aileron(**{"aileron__chord_end": 150.0})
    with pytest.raises(ValueError, match="inside the wing"):
        _aileron(**{"aileron__span": 300.0})


def test_build_writes_aileron_parts(tmp_path, capsys):
    from wingcad.cli import main
    from wingcad.progress import BuildState, parse
    wing = _aileron()
    spec_path = tmp_path / "wing.yaml"
    wing.spec.airfoil = "naca2415"
    save_spec(wing.spec, spec_path)
    assert main(["build", str(spec_path), "--piece", "a2", "--piece", "2", "--progress", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert (tmp_path / "quick_test_aileron2.stl").exists() and (tmp_path / "quick_test_piece2.stl").exists()
    assert "print it tip end down" in out
    state = BuildState()
    for line in out.splitlines():
        if parse(line):
            state.feed(parse(line))
    assert state.pieces == [2, "A2"] and state.results["A2"]["check"] is True


def test_build_writes_both_wing_halves(tmp_path, capsys):
    """pieces.sides both: the right half under the plain names and the left as its mirror image, built once."""
    import trimesh
    from wingcad.check import check_file
    from wingcad.cli import main
    spec = load_spec(EXAMPLES / "quick_test.yaml")
    spec.pieces.sides = "both"
    save_spec(spec, tmp_path / "wing.yaml")
    assert main(["build", str(tmp_path / "wing.yaml"), "--piece", "1", "--out", str(tmp_path)]) == 0
    assert "(both halves: mirror images)" in capsys.readouterr().out
    right = trimesh.load(tmp_path / "quick_test_piece1.stl")
    left = trimesh.load(tmp_path / "quick_test_left_piece1.stl")
    rows = lambda v: v[np.lexsort(v.T)]  # noqa: E731  (the mirror may list the corners in another order)
    assert np.array_equal(rows(right.vertices * [-1, 1, 1]), rows(left.vertices))
    assert left.is_volume and right.is_volume
    # built with X to the TE, Y up and Z along the span, a part is a left half: the right one is mirrored
    assert left.bounds[1][0] > 100 and right.bounds[0][0] < -100  # trailing edges
    assert check_file(tmp_path / "quick_test_left_piece1.stl").ok
    spec.pieces.sides = "top"
    with pytest.raises(ValueError, match="pieces.sides"):
        validate(spec)


def test_progress_follows_the_rounds():
    """All the STLs first (built at once), then STEP piece by piece: the bar never runs backwards."""
    from wingcad.progress import BuildState
    st = BuildState()
    st.feed({"event": "start", "pieces": [1, 2], "step": True})
    seen = []
    for piece, stage in [(1, "stl"), (1, "check"), (2, "stl"), (2, "check"), (1, "step-prep"), (1, "step-cut"),
                         (1, "step-write"), (2, "step-prep"), (2, "step-cut"), (2, "step-write")]:
        st.feed({"event": "stage", "piece": piece, "stage": stage})
        seen.append(st.fraction)
    st.feed({"event": "file", "piece": 2, "kind": "step", "path": "x", "seconds": 1})
    assert seen == sorted(seen) and seen[0] == 0 and st.fraction == 1.0


def test_hinge_line_options():
    a0, a1 = 40.0, 180.0
    te = lambda w, z: w.airfoil_outline(z).bounds[2]  # noqa: E731
    w = _aileron(**{"aileron__hinge_line": "te"})
    assert abs(te(w, a1) - w.nose(a1)[0] - 50.0) < 1e-6  # chord_start all along, chord_end ignored
    assert np.allclose(w.aileron_chords(), (50.0, 50.0))
    w = _aileron(**{"aileron__hinge_line": "square", "aileron__chord_end": 1.0})
    assert abs(w.nose(a0)[0] - w.nose(a1)[0]) < 1e-9 and te(w, a1) - w.nose(a1)[0] < 50.0
    # the axle runs along the hinge line (the centre of the nose) whichever way the hinge line is set
    for mode in ("chords", "te", "square"):
        w = _aileron(**{"aileron__hinge_line": mode})
        for z in np.linspace(a0 - 30, a1 + 20, 9):
            assert abs(w.hole_center("axle", z)[0] - w.nose(z)[0]) < 1e-9
    with pytest.raises(ValueError, match="hinge_line"):
        _aileron(**{"aileron__hinge_line": "curved"})
    with pytest.raises(ValueError, match="outboard end"):  # square hinge behind the tip's TE
        _aileron(**{"aileron__hinge_line": "square", "aileron__chord_start": 20.0})


def test_theme_modes():
    from wingcad.theme import DARK, LIGHT, MODES, palette
    assert palette("dark") is DARK and palette("light") is LIGHT
    assert palette("system") in (DARK, LIGHT)  # follows Windows; light elsewhere
    assert [m for m, _ in MODES] == ["system", "light", "dark"]


def test_snapshot_spec_is_self_contained(tmp_path):
    """A build folder gets the spec plus its airfoil file, and the copy loads on its own."""
    from wingcad.spec import snapshot_spec
    spec = load_spec(EXAMPLES / "mk3_right.yaml")
    path = snapshot_spec(spec, tmp_path / "trial A")
    assert path == tmp_path / "trial A" / "mk3_right.yaml"
    assert (tmp_path / "trial A" / "mk3.dat").exists()
    again = load_spec(path)
    assert again.airfoil == "mk3.dat" and again.span == spec.span


# ---- airfoil library ---------------------------------------------------------------------------
@pytest.fixture
def settings_home(tmp_path, monkeypatch):
    """Point the settings folder (and with it My airfoils) at a temporary folder."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    return tmp_path


def _write_selig(path, foil):
    o = foil.outline()
    path.write_text(f"{foil.name}\n" + "".join(f" {x:.6f} {y:.6f}\n" for x, y in np.r_[o, o[:1]]))


def _write_lednicer(path, foil):
    rows = lambda ys: "".join(f" {x:.6f} {y:.6f}\n" for x, y in zip(foil.x, ys))  # noqa: E731
    path.write_text(f"{foil.name}\n{len(foil.x)}.  {len(foil.x)}.\n\n{rows(foil.upper)}\n{rows(foil.lower)}")


def test_builtin_airfoils_load():
    from wingcad.airfoil import BUILTIN, builtin_dir, find_airfoil, is_naca, load_airfoil, thickness
    files = {p.stem for p in builtin_dir().glob("*.dat")}
    assert files == {k for k in BUILTIN if not is_naca(k)}  # every file is listed, every listed name loads
    for key in BUILTIN:
        foil = load_airfoil(key)
        t, xt, _ = thickness(foil)
        assert 0.08 < t < 0.16 and 0.15 < xt < 0.45, key
        assert foil.x[0] == 0 and foil.x[-1] == 1
        assert (find_airfoil(key) is None) == is_naca(key)


def test_selig_and_lednicer_give_the_same_airfoil(tmp_path):
    from wingcad.airfoil import load_dat
    foil = naca4("4412")
    _write_selig(tmp_path / "s.dat", foil)
    _write_lednicer(tmp_path / "l.dat", foil)
    a, b = load_dat(tmp_path / "s.dat"), load_dat(tmp_path / "l.dat")
    assert a.name == b.name == "NACA 4412"
    assert np.abs(a.upper - foil.upper).max() < 1e-4 and np.abs(b.lower - foil.lower).max() < 1e-4
    assert np.abs(a.upper - b.upper).max() < 1e-4


def test_bad_airfoil_files_are_refused(tmp_path):
    from wingcad.airfoil import load_dat
    (tmp_path / "short.dat").write_text("too short\n1 0\n0 0\n1 0\n")
    (tmp_path / "words.dat").write_text("solid:\nnot an airfoil at all\n" * 20)
    for name in ("short.dat", "words.dat"):
        with pytest.raises(ValueError, match="coordinate rows"):
            load_dat(tmp_path / name)


def test_naca_names():
    from wingcad.airfoil import is_naca, load_airfoil, naca5, thickness
    assert is_naca("naca2412") and is_naca("NACA 23012")
    assert not is_naca("naca241") and not is_naca("naca230120") and not is_naca("nacaxyz")
    f = naca5("23012")
    t, _, _ = thickness(f)
    assert abs(t - 0.12) < 0.002
    assert 0.12 < f.x[np.argmax(f.camber)] < 0.18  # 230: max camber at 15 % chord
    assert load_airfoil("naca23012").name == "NACA 23012"
    with pytest.raises(ValueError, match="standard"):
        naca5("23112")  # reflexed camber line


def test_library_names_resolve(tmp_path, settings_home):
    from wingcad.airfoil import builtin_dir, find_airfoil, load_airfoil
    assert find_airfoil("clarky", tmp_path) == builtin_dir() / "clarky.dat"
    assert find_airfoil("ClarkY.dat", tmp_path) == builtin_dir() / "clarky.dat"
    _write_selig(tmp_path / "clarky.dat", naca4("2412"))  # a file next to the spec wins
    assert find_airfoil("clarky.dat", tmp_path) == tmp_path / "clarky.dat"
    assert load_airfoil("clarky", builtin_dir()).name == "CLARK Y AIRFOIL"
    with pytest.raises(FileNotFoundError, match="not in the library"):
        find_airfoil("no_such_foil", tmp_path)


def test_import_dat_copies_into_my_airfoils(tmp_path, settings_home):
    from wingcad.airfoil import find_airfoil, import_dat, load_airfoil, user_dir
    assert "config" in str(user_dir()) and not str(user_dir()).startswith(str(EXAMPLES.parent))
    src = tmp_path / "My Foil.dat"
    _write_lednicer(src, naca4("6409"))
    key = import_dat(src)
    assert key == "my_foil" and (user_dir() / "my_foil.dat").read_bytes() == src.read_bytes()
    assert import_dat(src) == key                      # the same file again: same name
    other = tmp_path / "sub" / "my_foil.dat"
    other.parent.mkdir()
    _write_selig(other, naca4("2412"))
    assert import_dat(other) == "my_foil-2"            # another file with that name: numbered
    clash = tmp_path / "clarky.dat"
    _write_selig(clash, naca4("2412"))
    assert import_dat(clash) == "clarky-2"             # never shadows a built-in
    assert find_airfoil("my_foil", tmp_path / "elsewhere") == user_dir() / "my_foil.dat"
    assert abs(load_airfoil("my_foil").upper.max() - naca4("6409").upper.max()) < 1e-4
    bad = tmp_path / "bad.dat"
    bad.write_text("nothing here\n")
    with pytest.raises(ValueError):
        import_dat(bad)
    assert not (user_dir() / "bad.dat").exists()


def test_snapshot_copies_library_airfoils(tmp_path, settings_home):
    from wingcad.spec import snapshot_spec
    spec = load_spec(EXAMPLES / "mk3_right.yaml")
    spec.tip_airfoil = "mk3"  # built-in copy, same file name as the root's airfoils/mk3.dat
    path = snapshot_spec(spec, tmp_path / "build")
    again = load_spec(path)
    assert again.airfoil == "mk3.dat" and again.tip_airfoil == "mk3.dat"  # same content: one copy
    spec.airfoil, spec.tip_airfoil = "naca2412", "e387"
    again = load_spec(snapshot_spec(spec, tmp_path / "build2"))
    assert again.airfoil == "naca2412" and again.tip_airfoil == "e387.dat"
    assert (tmp_path / "build2" / "e387.dat").exists()


def test_gui_rebase_keeps_library_names(tmp_path):
    pytest.importorskip("tkinter")
    pytest.importorskip("matplotlib")
    from wingcad.gui import rebase
    assert rebase("clarky", EXAMPLES, tmp_path) == "clarky"
    assert rebase("naca2412", EXAMPLES, tmp_path) == "naca2412"
    assert rebase("airfoils/mk3.dat", EXAMPLES, EXAMPLES.parent) == "examples/airfoils/mk3.dat"


def test_mk3_tip_matches_the_end_piece_stl():
    """Span and tip chord measured on the MK3 end piece: at the tip its LE sits 50.2 mm ahead of the spar
    centre and its TE 129.2 mm behind (STL frame, spar at x = 69.69), about 3 mm of wall above the spar."""
    wing = Wing(load_spec(EXAMPLES / "mk3_right.yaml"))
    b = wing.outline(wing.spec.span).bounds
    assert abs(b[0] + 50.2) < 0.3 and abs(b[2] - 129.2) < 0.3
    assert 2.9 < hole_clearance(wing)[0] < 3.4


def test_spar_room_reports_limits():
    from wingcad.room import spar_room
    spec = load_spec(EXAMPLES / "mk3_right.yaml")
    room = spar_room(Wing(spec))
    assert room.ok and room.hole == "front_spar"
    assert spec.span < room.max_span < 1.2 * spec.span
    assert room.min_tip_chord < spec.tip_chord
    lo, hi = room.dihedral
    assert lo < 0 < hi < 0.5  # MK3's tip barely holds the spar: hardly any dihedral fits
    # the old placeholder tip (1100 mm span, 159 mm tip) leaves 1.7 mm: too thin, and the limits say how to fix it
    spec.span, spec.tip_chord, spec.pieces.cuts = 1100.0, 159.0, [300.0, 700.0]
    room = spar_room(Wing(spec))
    assert not room.ok and 1.5 < room.wall < 2.0
    assert room.max_span < 1100 and room.min_tip_chord > 159
    assert "tip chord of at least" in room.describe(spec) and "spar.min_wall" in room.describe(spec)
    for change in ({"tip_chord": room.min_tip_chord + 0.1}, {"span": room.max_span - 1,
                   "tip_chord": 362.75 - (362.75 - 159.0) / 1100 * (room.max_span - 1)}):
        fixed = load_spec(EXAMPLES / "mk3_right.yaml")
        fixed.span, fixed.tip_chord = 1100.0, 159.0
        for k, v in change.items():
            setattr(fixed, k, v)
        assert spar_room(Wing(fixed)).wall >= 2.0 - 0.01, change


def test_dihedral_range_matches_the_wall():
    from wingcad.room import spar_room
    wing = _variant()
    lo, hi = spar_room(wing).dihedral
    assert spar_room(_variant(dihedral=hi - 0.02)).ok and not spar_room(_variant(dihedral=hi + 0.05)).ok
    assert spar_room(_variant(dihedral=lo + 0.02)).ok and not spar_room(_variant(dihedral=lo - 0.05)).ok
    assert spar_room(_variant(**{"spar__min_wall": 0.5})).dihedral[1] > hi
    with pytest.raises(ValueError, match="min_wall"):
        _variant(**{"spar__min_wall": -1.0})


def test_build_refuses_a_thin_spar_wall(tmp_path, capsys):
    from wingcad.cli import main
    wing = _variant(dihedral=2.0)
    path = tmp_path / "thin.yaml"
    wing.spec.airfoil = "naca2415"
    save_spec(wing.spec, path)
    assert main(["build", str(path), "--out", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "spar.min_wall" in out and "dihedral between" in out
    assert not list(tmp_path.glob("*.stl"))


def _servo(**changes):
    """_aileron() with a small servo pocket at the inboard end of the cut-out (10-35 mm, piece 1)."""
    base = {"aileron__chord_start": 60.0, "servo__enabled": True, "servo__end": "inboard", "servo__width": 14.0,
            "servo__height": 5.0, "servo__cable_width": 3.0, "servo__cable_height": 2.0, "servo__axle_drop": 1.0}
    return _aileron(**{**base, **changes})


@pytest.mark.parametrize("changes", [{}, _preset("wide"), {"servo__cable_width": 0.0}])
def test_servo_pocket_passes_layer_check(changes):
    wing = _servo(**changes)
    assert wing.ail.servo_span() == (10.0, 35.0)
    p = layout(wing.spec)[0]
    part = mesh.build(piece_recipe(wing, p), wing.spec.resolution.section_points)
    saved = mesh.saved(part)
    result = check_layers(saved, 0.25)
    assert result.ok, result.summary()
    # the pocket is empty all along its depth, and the wing is whole either side of it
    inside = wing.pocket().representative_point()
    for z, empty in ((5.0, False), (12.0, True), (30.0, True)):
        polys = [Polygon(r) for r in saved.slice(z).to_polygons()]
        covered = sum(pl.contains(inside) for pl in polys) % 2 == 1
        assert covered != empty, z


def test_servo_section_preview_shows_pocket():
    wing = _servo()
    sec = section(wing, 20.0)
    assert sec.pocket is not None and sec.pocket.equals(wing.pocket())
    assert section(wing, 60.0).pocket is None
    assert planform(wing).surfaces[0].servo[2:] == (10.0, 35.0)


def test_servo_spec_is_checked():
    with pytest.raises(ValueError, match="aileron"):
        _variant(servo__enabled=True)
    with pytest.raises(ValueError, match="breaks through the skin"):
        _servo(servo__height=20.0)
    with pytest.raises(ValueError, match="past the tip"):
        _servo(servo__end="outboard")
    with pytest.raises(ValueError, match="inside one piece"):  # 100-125 mm: into piece 2's plug
        _servo(aileron__start=130.0, aileron__span=60.0, aileron__chord_end=50.0)
    with pytest.raises(ValueError, match="axle hole"):
        _servo(servo__axle_gap=1.0)


def _freehand(**changes):
    """quick_test with its truss copied into freehand ribs."""
    from wingcad.planform import grid_as_freehand
    wing = _variant(**changes)
    lines, discs = grid_as_freehand(wing)
    return _variant(**changes, ribs__pattern="freehand", ribs__lines=lines, ribs__pillar_discs=discs)


def test_grid_copied_into_freehand_draws_the_same_ribs():
    grid = _variant()
    free = _freehand()
    assert free.spec.ribs.lines and free.spec.ribs.pillar_discs
    a, b = planform(grid), planform(free)
    assert abs(sum(r.length for r in a.ribs) - sum(r.length for r in b.ribs)) < 1.0
    assert abs(a.full_depth.area - b.full_depth.area) < 0.01 * a.full_depth.area


def test_freehand_ribs_pass_layer_check():
    """Edited freehand ribs: lines that end inside the wing, a spanwise line, the steepest allowed
    line, lines crossing a hole, discs and a band."""
    wing = _freehand(ribs__pillar_bands=[[30.0, 45.0]])
    r = wing.spec.ribs
    r.lines = r.lines[::2] + [[-20.0, 30.0, 40.0, 90.0], [70.0, 10.0, 70.0, 190.0], [-30.0, 120.0, 140.0, 150.0],
                              [0.0, 20.0, 5.0, 60.0]]
    r.pillar_discs = r.pillar_discs[:3] + [[90.0, 150.0, 15.0]]
    validate(wing.spec)
    for p in layout(wing.spec):
        part = mesh.build(piece_recipe(wing, p), wing.spec.resolution.section_points)
        result = check_layers(part, 0.25)
        assert result.ok, result.summary()


def test_freehand_lines_are_checked():
    with pytest.raises(ValueError, match="80"):
        _variant(ribs__pattern="freehand", ribs__lines=[[0.0, 50.0, 100.0, 55.0]])
    with pytest.raises(ValueError, match="shorter"):
        _variant(ribs__pattern="freehand", ribs__lines=[[0.0, 50.0, 0.2, 50.2]])
    with pytest.raises(ValueError, match="radius"):
        _variant(ribs__pattern="freehand", ribs__pillar_discs=[[0.0, 50.0, 0.0]])


def _dxf(*entities, units=4):
    """A minimal ASCII DXF: a header with $INSUNITS and the entities as (type, {code: value}) pairs."""
    rows = ["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", str(units), "0", "ENDSEC",
            "0", "SECTION", "2", "ENTITIES"]
    for kind, codes in entities:
        rows += ["0", kind]
        for code, value in codes:
            rows += [str(code), str(value)]
    return "\n".join(rows + ["0", "ENDSEC", "0", "EOF"]) + "\n"


def test_rib_design_reads_dxf(tmp_path):
    from wingcad.rib_import import read_drawing
    path = tmp_path / "ribs.dxf"
    path.write_text(_dxf(("LINE", [(10, 0), (20, 0), (11, 100), (21, -50)]),
                         ("LWPOLYLINE", [(90, 3), (70, 0), (10, 0), (20, -50), (42, 0.5), (10, 50), (20, -50),
                                         (10, 100), (20, 0)]),
                         ("ARC", [(10, 50), (20, 0), (40, 20), (50, 180), (51, 360)]),
                         ("CIRCLE", [(10, 50), (20, -25), (40, 5)]),
                         ("SPLINE", [(71, 2), (10, 0), (20, -10), (10, 50), (20, 10), (10, 100), (20, -10)]),
                         ("TEXT", [(1, "hello")])))
    d = read_drawing(path)
    assert d["skipped"] == ["TEXT"] and d["discs"] == [[50.0, 25.0, 5.0]]  # y runs down from the top edge
    xs = [v for l in d["lines"] for v in (l[0], l[2])]
    assert min(xs) == 0.0 and abs(max(xs) - 100.0) < 1e-6
    assert len(d["lines"]) > 10  # the bulge, arc and spline came in as runs of short lines
    inch = tmp_path / "inch.dxf"
    inch.write_text(_dxf(("LINE", [(10, 0), (20, 0), (11, 2), (21, -1)]), units=1))
    assert read_drawing(inch)["lines"] == [[0.0, 0.0, 50.8, 25.4]]


def test_rib_design_reads_svg(tmp_path):
    from wingcad.rib_import import read_drawing
    path = tmp_path / "ribs.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200mm" height="100mm" viewBox="0 0 400 200">'
                    '<g transform="translate(10,0)"><path d="M0 0 L400 200 m-400 0 l400 -200 M0 100 C100 0 300 '
                    '200 400 100"/><circle cx="200" cy="100" r="10"/></g><text>x</text></svg>')
    d = read_drawing(path)
    assert d["skipped"] == ["text"]
    assert d["discs"] == [[100.0, 50.0, 5.0]]  # viewBox units are half a mm here
    assert [0.0, 0.0, 200.0, 100.0] in d["lines"]


def test_imported_ribs_pass_layer_check(tmp_path):
    """A drawn design, scaled and placed: diagonals, a wave, a circle; a chordwise line is left out."""
    from wingcad.rib_import import imported_note, place, read_drawing
    path = tmp_path / "ribs.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="400mm" height="150mm" viewBox="0 0 400 150">'
                    '<path d="M0 0 L400 150 M0 150 L400 0 M0 75 C100 0 300 150 400 75 M200 0 L201 150"/>'
                    '<circle cx="100" cy="75" r="8"/></svg>')
    d = read_drawing(path)
    wing = _variant(ribs__pattern="imported", ribs__drawing_lines=d["lines"], ribs__drawing_discs=d["discs"],
                    ribs__drawing_file=d["file"], ribs__drawing_scale=0.5, ribs__drawing_x=-50.0)
    r = wing.spec.ribs
    lines, discs, dropped = place(r)
    assert dropped == 1 and discs == [[-12.5, 50.0, 4.0]]
    assert all(line_angle(l) <= 80.0 for l in lines)
    assert "1 piece left out" in imported_note(r)
    plan = planform(wing)
    assert plan.ribs and plan.full_depth.contains(Point(-12.5, 50.0))
    copied, copied_discs = grid_as_freehand(wing)  # editing it in the planform starts from this copy
    assert copied and copied_discs
    for p in layout(wing.spec):
        part = mesh.build(piece_recipe(wing, p), wing.spec.resolution.section_points)
        result = check_layers(part, 0.25)
        assert result.ok, result.summary()
    with pytest.raises(ValueError, match="import"):
        _variant(ribs__pattern="imported")


def test_rib_editor_drags():
    from wingcad import rib_editor as ed
    from wingcad.spec import line_angle
    ribs = {"lines": [[0.0, 0.0, 50.0, 50.0]], "pillar_discs": [[20.0, 100.0, 10.0]], "pillar_bands": [[60.0, 80.0]]}
    assert ed.hit(ribs, (50.5, 50.0), 1.0) == ed.Hit("line", 0, "b")
    assert ed.hit(ribs, (25.0, 25.5), 1.0) == ed.Hit("line", 0, "mid")
    assert ed.hit(ribs, (25.0, 105.0), 1.0) == ed.Hit("disc", 0, "mid")
    assert ed.hit(ribs, (80.5, 200.0), 1.0) == ed.Hit("band", 0, "hi")
    # a new rib snaps onto an existing end and is held at 80 degrees from the span
    d = ed.Drag(ribs, "rib", (49.5, 50.5), 1.0)
    new = d.apply((200.0, 52.0))["lines"][-1]
    assert new[:2] == [50.0, 50.0] and abs(line_angle(new) - 80.0) < 0.05 and d.note
    # dragging an end, moving a disc and a band edge
    assert ed.Drag(ribs, "move", (50, 50), 1.0, ed.Hit("line", 0, "b")).apply((10, 60))["lines"][0] == [0, 0, 10, 60]
    assert ed.Drag(ribs, "move", (20, 100), 1.0, ed.Hit("disc", 0, "mid")).apply((25, 90))["pillar_discs"][0] == [25, 90, 10]
    assert ed.Drag(ribs, "move", (80, 0), 1.0, ed.Hit("band", 0, "hi")).apply((50, 0))["pillar_bands"][0] == [60, 61]
    assert ed.delete(ribs, ed.Hit("line", 0, "mid"))["lines"] == []
    assert ribs["lines"]  # edits never change the ribs they started from


def test_rear_spar_into_the_aileron_cove_is_named():
    """quick_test's rear spar (to 40 mm) with a 70 mm deep aileron from 40 mm: the hole runs into the cove
    (cut out from 35 mm), which used to build an island at 35-40 mm. The spar's room check now says so."""
    from wingcad.room import spar_room
    wing = _aileron(aileron__chord_start=70.0)
    room = spar_room(wing)
    assert not room.ok and room.hole == "rear_spar" and room.cove == wing.notch_span()
    assert "aileron cove" in room.describe(wing.spec) and "before 35 mm" in room.describe(wing.spec)
    assert spar_room(_aileron(aileron__chord_start=70.0, spar__rear__depth=30.0)).ok
    assert spar_room(_aileron()).cove is None  # 50 mm deep: clear of it


def test_cached_sections_stay_apart():
    """The wing and its aileron cache their sections separately, and the spar's room (which tries other
    planforms on a copy of the wing) leaves the wing's own sections alone."""
    from wingcad.room import spar_room
    wing = _aileron()
    z = 100.0
    before = wing.inset(z, True).area
    assert Aileron(wing).inset(z).area < 0.5 * before
    spar_room(wing)
    assert wing.inset(z, True).area == before
    assert wing.airfoil_outline(wing.spec.span).equals(Wing(wing.spec).airfoil_outline(wing.spec.span))


def _plain(x):
    """A preview as plain data that compares exactly: geometry as WKB."""
    import dataclasses
    if hasattr(x, "wkb"):
        return x.wkb
    if dataclasses.is_dataclass(x):
        return {f.name: _plain(getattr(x, f.name)) for f in dataclasses.fields(x)}
    if isinstance(x, (list, tuple, np.ndarray)):
        return [_plain(v) for v in x]
    return x


def _edits(s):
    """One change to every part of the spec, as {dotted field: value}."""
    on = {"aileron__enabled": True, "aileron__start": 0.2 * s.span, "aileron__span": 0.5 * s.span,
          "aileron__chord_start": 0.3 * s.tip_chord, "aileron__chord_end": 0.25 * s.tip_chord}
    single = [
        ("name", "other"), ("span", s.span + 20), ("root_chord", s.root_chord + 5), ("tip_chord", s.tip_chord - 5),
        ("airfoil", "naca4412"), ("tip_airfoil", "naca2410"), ("incidence_root", s.incidence_root + 1),
        ("incidence_tip", 1.5), ("dihedral", 3.0), ("root_dihedral", 4.0), ("scale_center", [10.0, 2.0]),
        ("tip_le", 25.0), ("sections", [Section(z=s.span / 2, chord=(s.root_chord + s.tip_chord) / 2)]),
        ("weight", 900.0), ("print_thickness", 0.6),
        ("spar__chord_fraction", s.spar.chord_fraction + 0.02), ("spar__height_fraction", 0.03),
        ("spar__rod", 12.0), ("spar__rear", None), ("spar__min_wall", 1.5), ("spar__rear__offset", 70.0),
        ("spar__rear__depth", 50.0), ("spar__rear__rod", 10.0),
        ("pieces__cuts", [c + 10 for c in s.pieces.cuts] or [s.span / 2]), ("pieces__adjoining_length", 15.0),
        ("pieces__sleeve_offset", 0.8), ("pieces__max_print_height", 150.0), ("pieces__bed_x", 200.0),
        ("pieces__sides", "both"),
        ("ribs__pattern", "diamond"), ("ribs__pattern", "honeycomb"), ("ribs__angle", 50.0),
        ("ribs__front_pitch", 15.0), ("ribs__rear_pitch", 30.0), ("ribs__offset", 5.0), ("ribs__origin_z", 7.0),
        ("ribs__wall", 10.0), ("ribs__height_root", 4.0), ("ribs__height_tip", 2.0),
        ("ribs__pillar_lines", [0.0, 50.0]), ("ribs__pillar_node_radius", 8.0), ("ribs__pillar_bands", [[20.0, 40.0]]),
        ("aileron__enabled", False), ("aileron__start", s.aileron.start + 10), ("aileron__span", s.aileron.span - 10),
        ("aileron__chord_start", s.aileron.chord_start + 3), ("aileron__chord_end", s.aileron.chord_end + 2),
        ("aileron__gap", 1.5), ("aileron__end_gap", 4.0), ("aileron__axle", 2.5), ("aileron__socket", 20.0),
        ("aileron__hinge_line", "te"),
        ("servo__enabled", not s.servo.enabled), ("servo__end", "outboard"), ("servo__width", 12.0),
        ("servo__height", 4.0), ("servo__depth", 20.0), ("servo__cable_width", 0.0), ("servo__axle_gap", 5.0),
        ("caps__enabled", True), ("caps__wall", 1.5), ("caps__horn_depth", 6.0),
        ("thin__rib", 0.12), ("thin__slit", 0.12), ("thin__camber_split", 0.08), ("thin__spar_clearance", 0.1),
        ("thin__poke", 0.6), ("resolution__section_points", 300), ("resolution__station_spacing", 8.0)]
    return [on, {**on, "servo__enabled": True}] + [{k: v} for k, v in single]


@pytest.mark.parametrize("base", ["quick_test", "mk3_right", "tailplane", "servo"])
def test_preview_keeps_only_sections_that_stay_the_same(base):
    """The window hands the last preview's sections on to the next when the spec's section key is unchanged:
    after any one edit, the preview worked out with them must be the one worked out afresh."""
    import copy
    from wingcad.planform import NOT_IN_SECTIONS, keep_sections, section_key
    from wingcad.spec import SpecError
    spec = _servo().spec if base == "servo" else load_spec(EXAMPLES / f"{base}.yaml")
    zs = [0.0, 0.37 * spec.span, 0.71 * spec.span]

    def preview(wing):
        plan = planform(wing)
        return _plain(plan), [_plain(section(wing, z, plan)) for z in zs + [wing.spec.span]]

    wing = Wing(spec)
    memo = keep_sections(wing, None)
    preview(wing)
    kept = 0
    for edit in _edits(spec):
        changed = copy.deepcopy(spec)
        try:
            for key, value in edit.items():
                obj = changed
                *path, last = key.split("__")
                for k in path:
                    obj = getattr(obj, k)
                setattr(obj, last, value)
            validate(changed)
            fresh = Wing(changed)
        except (AttributeError, SpecError, ValueError):
            continue  # not an edit this spec can take (a rear spar's field with none, a servo with no aileron)
        reused = Wing(changed)
        if keep_sections(reused, memo)[0] != memo[0]:
            continue  # a new key: the sections start afresh
        kept += 1
        assert preview(reused) == preview(fresh), edit
    assert kept >= 30 and section_key(spec) == memo[0]
    assert all(name in (vars(spec) if not part else vars(getattr(spec, part)))
               for part, names in NOT_IN_SECTIONS.items() for name in names)


def test_window_layout_is_solved_only_when_it_can_change(monkeypatch):
    """The preview figure solves its layout again on a resize, new axes or new limits, not on every draw."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.layout_engine import ConstrainedLayoutEngine
    from wingcad.gui import LazyLayout
    solved = []
    solve = ConstrainedLayoutEngine.execute
    monkeypatch.setattr(ConstrainedLayoutEngine, "execute", lambda self, fig: solved.append(1) or solve(self, fig))
    fig = Figure(figsize=(6, 4), layout=LazyLayout())
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_subplot(2, 1, 1)
    fig.add_subplot(2, 1, 2).set_title("section")
    canvas.draw()
    placed = ax.get_position().bounds
    canvas.draw()
    assert len(solved) == 1 and ax.get_position().bounds == placed
    ax.set_ylim(0, 100000)  # wider tick labels
    canvas.draw()
    assert len(solved) == 2 and ax.get_position().x0 > placed[0]
    fig.set_size_inches(8, 5)
    canvas.draw()
    fig.clear()
    fig.add_subplot(1, 1, 1)
    canvas.draw()
    canvas.draw()
    assert len(solved) == 4


def test_preview_worker_keeps_the_newest():
    """The window's background preview: specs handed in while it is busy replace the one waiting, and every
    result names the generation it belongs to."""
    import queue as q
    from wingcad.gui import PreviewWorker
    worker = PreviewWorker()
    spec = load_spec(EXAMPLES / "quick_test.yaml")
    for gen in range(1, 6):
        worker.submit(gen, spec)
    seen = []
    while not seen or seen[-1][0] != 5:
        seen.append(worker.done.get(timeout=60))
    wing, plan, room = seen[-1][1]
    assert len(seen) <= 2 and wing.spec is spec and plan.frame and room.ok
    bad = load_spec(EXAMPLES / "quick_test.yaml")
    bad.airfoil = "no_such_airfoil"
    worker.submit(6, bad)
    gen, result = worker.done.get(timeout=60)
    assert gen == 6 and isinstance(result, FileNotFoundError)
    with pytest.raises(q.Empty):
        worker.done.get(timeout=0.2)


def test_preview_shows_the_aileron_axle_and_ribs():
    """The planform carries the axle across the aileron and the aileron's own ribs; its section, the slits."""
    wing = _aileron()
    plan = planform(wing)
    a = wing.aileron
    (sp,) = plan.surfaces
    (_, z0), (_, z1) = sp.axle
    assert z0 < a.start and z1 > a.end - 1e-9
    assert sp.ribs and sp.notch.area > 0
    s = section(wing, 70.0, plan)
    assert s.aileron is not None and s.aileron_slits and [h.name for h in s.aileron_holes] == ["axle"]


def test_hole_sizes_from_rod_and_print_thickness(tmp_path):
    """Defaults keep the 17 mm spar and 4 mm axle holes; old specs giving the holes load with the same holes."""
    spec = load_spec(EXAMPLES / "quick_test.yaml")
    assert spec.spar_hole == 17.0 and spec.rear_hole == 17.0 and spec.axle_hole == 4.0
    spec.print_thickness, spec.spar.rear.rod = 0.6, 10.0
    assert spec.spar_hole == 16.6 and spec.rear_hole == 10.6 and spec.axle_hole == 3.6
    old = (EXAMPLES / "quick_test.yaml").read_text().replace("rod: 16.0", "diameter: 17.45")
    old = old.replace("depth: 40.0", "depth: 40.0\n    diameter: 12.0") + "aileron:\n  axle_diameter: 5.0\n"
    (tmp_path / "old.yaml").write_text(old)
    spec = load_spec(tmp_path / "old.yaml")
    assert (spec.spar_hole, spec.rear_hole, spec.axle_hole) == pytest.approx((17.45, 12.0, 5.0))
    assert Wing(spec).holes(10.0, 0)[0].diameter == pytest.approx(17.45)


@pytest.mark.parametrize("make", [_aileron, _servo])
def test_end_caps_fit_over_their_ends(make):
    from wingcad.caps import cap_parts
    wing = make(caps__enabled=True)
    caps = dict(cap_parts(wing))
    assert set(caps) == {"WC", "AC"}
    c, a = wing.spec.caps, wing.aileron
    for key, part, z, plate in (("WC", wing, wing.spec.span, c.wing_plate),
                                ("AC", Aileron(wing), a.start,  # no servo, or one inboard
                                 c.aileron_plate)):
        cap = mesh.build(caps[key], 200)
        assert len(cap.decompose()) == 1
        # the rim's inside clears the part's end by the clearance (a little more where the part grows under the
        # rim), the plate is closed apart from its hole
        rim = cap.slice(plate + c.depth / 2).to_polygons()
        inner = min((Polygon(r) for r in rim), key=lambda q: q.area)
        end = part.outline(z) if key == "AC" else part.outline(z, wing.notched(z - 1e-3))
        assert inner.buffer(1e-3).contains(end.buffer(c.clearance - 0.05))
        assert not inner.contains(end.buffer(c.clearance + 0.5))
        hole = wing.hole_center("front_spar" if key == "WC" else "axle", z)
        holes = [Polygon(r) for r in cap.slice(plate / 2).to_polygons()]
        assert len(holes) == 2 and min(holes, key=lambda q: q.area).contains(Point(*hole))


def test_end_caps_off_or_without_aileron():
    from wingcad.caps import cap_parts
    assert cap_parts(_variant()) == []
    assert [n for n, _ in cap_parts(_variant(caps__enabled=True))] == ["WC"]


def test_build_writes_and_checks_end_caps(tmp_path, capsys):
    from wingcad.cli import main
    wing = _aileron(caps__enabled=True)
    path = tmp_path / "caps.yaml"
    save_spec(wing.spec, path)
    assert main(["build", str(path), "--out", str(tmp_path), "--piece", "WC", "--piece", "ac"]) == 0
    out = capsys.readouterr().out
    assert "not vase mode" in out and out.count("PASS: one closed solid") == 2
    files = sorted(p.name for p in tmp_path.glob("*.stl"))
    assert files == ["quick_test_aileron_cap.stl", "quick_test_wing_cap.stl"]
    assert main(["check", *map(str, tmp_path.glob("*.stl"))]) == 0


# ---- XFLR5 import ------------------------------------------------------------------------------
def _xflr5_xml(path, sections, unit=0.001, tilt=0.0, plane=True):
    """A minimal XFLR5 XML export; sections are (y, chord, x_offset, dihedral, twist, foil)."""
    secs = "".join(
        f"<Section><y_position>{y}</y_position><Chord>{c}</Chord><xOffset>{x}</xOffset><Dihedral>{d}</Dihedral>"
        f"<Twist>{t}</Twist><Left_Side_FoilName>{f}</Left_Side_FoilName><Right_Side_FoilName>{f}"
        "</Right_Side_FoilName></Section>" for y, c, x, d, t, f in sections)
    wing = (f"<wing><Name>Test Wing</Name><Type>MAINWING</Type><Tilt_angle>{tilt}</Tilt_angle>"
            f"<Symetric>true</Symetric><Sections>{secs}</Sections></wing>")
    body = f"<Plane><Name>Test</Name>{wing}</Plane>" if plane else wing
    path.write_text(f"<!DOCTYPE explane>\n<explane version=\"1.0\"><Units><length_unit_to_meter>{unit}"
                    f"</length_unit_to_meter><mass_unit_to_kg>1</mass_unit_to_kg></Units>{body}</explane>")
    return path


def test_xflr5_sample_imports_and_fits(settings_home):
    from wingcad.room import spar_room
    from wingcad.spec import _build, WingSpec
    from wingcad.xflr5 import spec_from_xflr5
    data, notes = spec_from_xflr5(EXAMPLES / "xflr5" / "glider.xml")
    assert data["name"] == "glider_main_wing" and data["airfoil"] == "clarky" and data["tip_airfoil"] is None
    assert (data["span"], data["root_chord"], data["tip_chord"]) == (700, 280, 220)
    assert (data["incidence_root"], data["incidence_tip"]) == (2.0, 0.5)  # tilt 2 plus twist 0 and -1.5
    assert data["pieces"]["cuts"] == [] and data["sections"] == [] and any("were merged" in n for n in notes)
    spec = _build(WingSpec, data)
    spec.base_dir = EXAMPLES / "xflr5"
    wing = Wing(spec)
    assert spar_room(wing).ok
    # the tip's leading edge comes out 17.5 mm behind the root's, as in XFLR5
    le = lambda z: wing.airfoil_outline(z).bounds[0]  # noqa: E731
    assert abs(le(700) - le(0) - 17.5) < 0.3
    tip = wing.airfoil_outline(700).bounds
    assert abs(tip[2] - tip[0] - 220) < 0.5
    elevator, _ = spec_from_xflr5(EXAMPLES / "xflr5" / "glider.xml", which="ELEVATOR")
    assert elevator["airfoil"] == "naca0009" and elevator["span"] == 250


def test_xflr5_units_sweep_dihedral_and_dat_foils(tmp_path, settings_home):
    from wingcad.airfoil import user_dir
    from wingcad.spec import _build, WingSpec
    from wingcad.xflr5 import spec_from_xflr5
    _write_selig(tmp_path / "root.dat", naca4("4415"))  # title line "NACA 4415"
    xml = _xflr5_xml(tmp_path / "w.xml", [(0, 0.3, 0, 0.2, 1.0, "NACA 4415"), (0.5, 0.2, 0.05, 0.2, -1.0, "MY TIP")],
                     unit=1.0, tilt=0.5, plane=False)  # metres
    with pytest.raises(FileNotFoundError, match="MY TIP"):
        spec_from_xflr5(xml)
    other = tmp_path / "foils" / "my_tip.dat"
    other.parent.mkdir()
    _write_selig(other, naca4("2412"))
    data, notes = spec_from_xflr5(xml, [other])
    assert data["name"] == "test_wing" and (data["span"], data["root_chord"], data["tip_chord"]) == (500, 300, 200)
    assert data["airfoil"] == "root" and data["tip_airfoil"] == "my_tip" and (user_dir() / "my_tip.dat").is_file()
    assert (data["incidence_root"], data["incidence_tip"], data["dihedral"]) == (1.5, -0.5, 0.2)
    assert any(n.startswith("Dihedral:") for n in notes)
    wing = Wing(_build(WingSpec, data))
    le = lambda z: wing.airfoil_outline(z).bounds[0]  # noqa: E731
    assert abs(le(500) - le(0) - 50) < 0.5


def test_xflr5_multi_panel_and_untapered_sweep_import(tmp_path, settings_home):
    from wingcad.spec import _build, WingSpec
    from wingcad.xflr5 import spec_from_xflr5

    def wing(data):
        spec = _build(WingSpec, data)
        validate(spec)
        return Wing(spec)

    crank = _xflr5_xml(tmp_path / "crank.xml", [(0, 300, 0, 0, 0, "NACA 2415"), (150, 300, 0, 0, 0, "NACA 2415"),
                                                (300, 300, 0, 0, 0, "NACA 2415"), (600, 200, 40, 0, -2, "NACA 4412")])
    data, notes = spec_from_xflr5(crank)
    assert data["sections"] == [{"z": 300, "chord": 300, "le": 0, "airfoil": "naca2415", "incidence": 0}]
    assert (data["tip_chord"], data["tip_le"], data["tip_airfoil"], data["incidence_tip"]) == (200, 40, "naca4412", -2)
    assert any("bends at 300 mm" in n for n in notes) and any("1 XFLR5 section" in n for n in notes)
    w = wing(data)
    le = lambda z: w.airfoil_outline(z).bounds[0]  # noqa: E731
    assert abs(le(300) - le(0)) < 0.01 and abs(le(150) - le(0)) < 0.01  # the inner panel is a plain rectangle
    assert abs(w.spec.chord(150) - 300) < 1e-9 and abs(w.spec.chord(450) - 250) < 1e-9
    assert w.foil(200).name == w.root_foil.name and abs(w.spec.incidence(450) + 1) < 1e-9
    swept = _xflr5_xml(tmp_path / "swept.xml", [(0, 250, 0, 0, 0, "NACA 2415"), (400, 250, 30, 0, 0, "NACA 2415")])
    data, _ = spec_from_xflr5(swept)
    w = wing(data)
    le = lambda z: w.airfoil_outline(z).bounds[0]  # noqa: E731
    assert data["tip_le"] == 30 and abs(le(400) - le(0) - 30) < 0.01
    poly = _xflr5_xml(tmp_path / "poly.xml", [(0, 300, 0, 0, 0, "NACA 2415"), (300, 250, 0, 5, 0, "NACA 2415"),
                                              (600, 200, 0, 5, 0, "NACA 2415")])
    with pytest.raises(ValueError, match="at 300 mm it changes from 0 to 5 deg"):
        spec_from_xflr5(poly)
    (tmp_path / "old.xml").write_text("<xflplane/>")
    with pytest.raises(ValueError, match="not an XFLR5 XML export"):
        spec_from_xflr5(tmp_path / "old.xml")


def test_cli_import_xflr5(tmp_path, settings_home, capsys):
    import shutil
    from wingcad import cli
    shutil.copy(EXAMPLES / "xflr5" / "glider.xml", tmp_path)
    assert cli.main(["import-xflr5", str(tmp_path / "glider.xml")]) == 0
    spec = load_spec(tmp_path / "glider_main_wing.yaml")
    assert spec.span == 700 and spec.airfoil == "clarky"
    assert cli.main(["import-xflr5", str(tmp_path / "glider.xml")]) == 2  # won't overwrite without --force
    assert "exists" in capsys.readouterr().out


def test_rib_body_per_zone(quick):
    """Each rib zone is one RibBody cutter; as plain CSG it is the rib-height and full-depth ribs per side."""
    from wingcad.csg import RibBody
    piece = piece_recipe(quick, layout(quick.spec)[0])
    zones = [c for c in piece.cutters if isinstance(c, RibBody)]
    assert [z.name for z in zones] == ["ribs 0-40", "ribs 40-100"]  # split where the rear spar ends
    assert [p.name for p in zones[0].parts()] == ["ribs 0-40 upper", "ribs 0-40 upper full depth",
                                                  "ribs 0-40 lower", "ribs 0-40 lower full depth"]


def test_rib_planform():
    """The CAD backends merge a zone's ribs in 2D before extruding them as one solid (no OpenCascade needed)."""
    from wingcad.backends.sections import planform
    from wingcad.csg import Box, Cylinder, Intersection, Union, placement
    slab = Box((0.1, 600, 100), placement(0, 0, 50, 45))
    shape = planform(Intersection([Union([slab, Box((0.1, 600, 100), placement(0, 0, 50, -45))]),
                                   Box((40, 600, 40), placement(0, 0, 50))]))
    assert abs(shape.area - 2 * 0.1 * 40 * 2 ** 0.5 + 0.01) < 0.01  # an X, the crossing counted once
    assert abs(planform(Cylinder((5, -600, 7), (5, 600, 7), 2)).area - np.pi * 4) < 0.02
    with pytest.raises(ValueError, match="not a prism along Y"):
        planform(Cylinder((0, 0, 0), (0, 0, 10), 1, "spar"))


def test_te_band_follows_the_trailing_edge():
    """A pillar band to the TE keeps its root depth all along the span, its front edge parallel to the TE."""
    from shapely.geometry import LineString
    from wingcad.backends.sections import planform
    from wingcad.csg import Union as CsgUnion
    from wingcad.planform import planform as planform_view
    from wingcad.recipe import full_depth_zones
    depth = 40.0
    te0 = _variant().outline(0.0).bounds[2]
    wing = _variant(**_preset("wide", pillar_bands=[[te0 - depth, None]]))
    for p in layout(wing.spec):
        band = planform(CsgUnion(full_depth_zones(wing, p.z0, p.z1)))
        for z in (p.z0 + 1, p.z1 - 1):
            te = wing.outline(z).bounds[2]
            cut = band.intersection(LineString([(te - depth - 5, z), (te, z)]))
            assert abs(cut.bounds[0] - (te - depth)) < 0.1, (z, cut.bounds, te - depth)
    # the window's planform shows it too (it once raised on the TE band, and the preview stayed blank)
    shown = planform_view(wing).full_depth
    for z in (5.0, wing.spec.span - 5):
        te = wing.outline(z).bounds[2]
        cut = shown.intersection(LineString([(te - depth - 5, z), (te - 1, z)]))
        assert abs(cut.bounds[0] - (te - depth)) < 0.5, (z, cut.bounds, te - depth)


GOOD = "name: a\nairfoil: naca2415\nspan: 200\nroot_chord: 200\ntip_chord: 160\n"


@pytest.mark.parametrize("text, message", [
    ("", "the file is empty"),
    ("- just\n- a list\n", "not a wing spec"),
    ("name: a\nspan: 300\n  tip_chord: 80\n", "not valid YAML: line 3"),
    ("name: a\nspan: 300\nroot_chord: 100\ntip_chord: 80\n", "needs airfoil"),
    (GOOD.replace("200\nroot", '"200"\nroot'), "span must be a number, got '200' (remove the quotes)"),
    (GOOD + "spar: 5\n", "spar must be a block of fields"),
    (GOOD + "spar:\n  rodd: 5\n", "unknown field 'spar.rodd': did you mean 'rod'?"),
    (GOOD + "pieces:\n  cuts: 100\n", "pieces.cuts must be a list"),
    (GOOD + "pieces:\n  cuts: [50, x]\n", "pieces.cuts[1] must be a number"),
    (GOOD + "caps:\n  enabled: 1\n", "caps.enabled must be true or false"),
    (GOOD + "resolution:\n  section_points: 99.5\n", "section_points must be a whole number"),
    (GOOD + "resolution:\n  section_points: 5\n", "section_points must be 60 to 4000"),
    (GOOD + "sections:\n  - {z: 100}\n", "sections[0] needs sections[0].chord"),
    (GOOD.replace("name: a", "name: ../a"), "names the output files"),
    (GOOD + "format: 99\n", "saved by a newer wingcad"),
])
def test_bad_spec_says_what_to_fix(tmp_path, capsys, text, message):
    """A broken spec stops the build with one line naming the field, never a traceback."""
    from wingcad.cli import main
    path = tmp_path / "wing.yaml"
    path.write_text(text)
    assert main(["build", str(path), "--out", str(tmp_path / "out")]) == 2
    out = capsys.readouterr().out
    assert message in out and "Traceback" not in out and len(out.strip().splitlines()) == 1
    assert not (tmp_path / "out").exists()


def test_spec_format_is_written_and_old_specs_still_load(tmp_path):
    from wingcad.spec import FORMAT
    spec = load_spec(EXAMPLES / "quick_test.yaml")  # no format line: format 0, upgraded as before
    save_spec(spec, tmp_path / "w.yaml")
    assert (tmp_path / "w.yaml").read_text().startswith(f"format: {FORMAT}\n")
    again = load_spec(tmp_path / "w.yaml")
    assert spec_to_dict(again) == spec_to_dict(spec)
    old = tmp_path / "old.yaml"  # pre-print_thickness hole sizes are still upgraded
    old.write_text(GOOD + "spar:\n  diameter: 17\n")
    assert load_spec(old).spar.rod == 16


def test_rebuild_removes_parts_the_wing_no_longer_has(tmp_path, capsys):
    """Fewer pieces, or the other wing half: the folder ends up with this build's parts only."""
    from wingcad.cli import main
    path = tmp_path / "wing.yaml"
    wing = GOOD + "spar:\n  rear: null\nresolution:\n  section_points: 120\n"
    path.write_text(wing + "pieces:\n  cuts: [100]\n  sides: both\n")
    out = tmp_path / "out"
    assert main(["build", str(path), "--out", str(out), "--no-check", "--jobs", "1"]) == 0
    (out / "a_piece1.step").write_text("kept: STEP isn't built this time")
    (out / "other_piece1.stl").write_text("another wing's: kept")
    path.write_text(wing)
    assert main(["build", str(path), "--out", str(out), "--no-check", "--jobs", "1", "--piece", "1"]) == 0
    assert (out / "a_left_piece2.stl").exists()  # a one-piece build removes nothing
    assert main(["build", str(path), "--out", str(out), "--no-check", "--jobs", "1"]) == 0
    assert sorted(f.name for f in out.iterdir()) == ["a_parts.txt", "a_piece1.step", "a_piece1.stl", "build.log",
                                                     "other_piece1.stl", "wingcad-built.json"]
    assert "removed a_left_piece2.stl" in capsys.readouterr().out


def test_licence_files(tmp_path):
    """MIT in pyproject and LICENSE; the installer's notices list what is installed, with the LGPL texts."""
    import runpy
    import tomllib
    import wingcad
    root = Path(__file__).parent.parent
    assert tomllib.loads((root / "pyproject.toml").read_text())["project"]["license"] == wingcad.LICENCE == "MIT"
    assert (root / "LICENSE").read_text().startswith("MIT License\n\nCopyright (c) ")
    assert (Path(wingcad.__file__).parent / "airfoils" / "SOURCES.txt").is_file()
    notices = runpy.run_path(str(root / "installer" / "notices.py"))["notices"]()
    assert "numpy" in notices and "shapely" in notices and "LICENSE_GEOS" in notices
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in notices


def test_weight_is_still_checked():
    """`weight` fed the wing's numbers, now removed; older specs with it still load and are checked."""
    spec = load_spec(EXAMPLES / "mk3_right.yaml")
    spec.weight = -1
    with pytest.raises(ValueError, match="weight"):
        validate(spec)


def test_fit_cuts_to_the_printer():
    """The fewest pieces within the height, even where nothing is in the way; a servo pocket moves a cut."""
    from wingcad.cuts import fit_cuts
    spec = load_spec(EXAMPLES / "mk3_right.yaml")
    assert fit_cuts(spec, 1000) == []
    for limit in (200, 250, 350, 500):
        spec.pieces.cuts = fit_cuts(spec, limit)
        heights = [p.z1 - p.z0 for p in layout(spec)]
        assert max(heights) <= limit and len(heights) == -(-(spec.span - 20) // (limit - 20))
        assert max(heights) - min(heights) < 1                  # nothing in the way: all the same height
    spec.aileron.enabled, spec.servo.enabled, spec.servo.end = True, True, "inboard"
    spec.aileron.start, spec.aileron.span, spec.aileron.chord_start, spec.aileron.chord_end = 350, 590, 100, 60
    spec.pieces.cuts = fit_cuts(spec, 350)                   # the even cut at 320 would cut the pocket
    Wing(spec)
    assert spec.pieces.cuts != [320.0, 640.0] and max(p.z1 - p.z0 for p in layout(spec)) <= 350
    with pytest.raises(ValueError, match="adjoining"):
        fit_cuts(spec, 20)


def test_spar_moved_lands_where_dragged():
    """Dragging the front spar hole in a section moves it exactly that far relative to that section, also on a
    wing whose panel break and tip set their leading edges (they move with chord_fraction too)."""
    import copy
    spec = load_spec(EXAMPLES / "mk3_right.yaml")
    spec.sections, spec.tip_le, spec.incidence_tip = [Section(z=500, chord=260, le=40)], 90, 2.0

    def from_le(w, z):
        pts = np.asarray(w.airfoil_outline(z).exterior.coords)
        return np.asarray(w.hole_center("front_spar", z)) - pts[np.argmin(pts[:, 0])]
    wing = Wing(spec)
    for z in (0.0, 300.0, 700.0, 950.0):
        cf, hf = wing.spar_moved(z, (7.0, -3.0))
        moved = copy.deepcopy(spec)
        moved.spar.chord_fraction, moved.spar.height_fraction = cf, hf
        assert np.allclose(from_le(Wing(moved), z) - from_le(wing, z), (7.0, -3.0), atol=1e-6)


def test_unchanged_parts_are_kept(tmp_path, capsys):
    """A second build into the same folder keeps the parts that didn't change; an edit to one part's file,
    a change to the wing there, or --rebuild builds it again."""
    from wingcad.cli import main
    KEPT = "unchanged since the last build, kept"
    spec = load_spec(EXAMPLES / "quick_test.yaml")
    save_spec(spec, tmp_path / "w.yaml")
    args = ["build", str(tmp_path / "w.yaml"), "--out", str(tmp_path / "out"), "--jobs", "1"]
    assert main(args) == 0
    assert KEPT not in capsys.readouterr().out
    assert main(args) == 0
    out = capsys.readouterr().out
    assert out.count(KEPT) == 2 and out.count("PASS") == 2
    piece1 = tmp_path / "out" / "quick_test_piece1.stl"
    piece1.write_bytes(piece1.read_bytes())  # rewritten (e.g. by a slicer): no longer the file the build wrote
    os.utime(piece1, ns=(1, 1))
    assert main(args) == 0
    assert capsys.readouterr().out.count(KEPT) == 1
    spec.spar.rear.depth = 30.0  # the rear spar is only in piece 1
    save_spec(spec, tmp_path / "w.yaml")
    assert main(args) == 0
    out = capsys.readouterr().out
    assert out.count(KEPT) == 1 and "quick_test_piece2.stl  (unchanged" in out
    assert main(args + ["--rebuild"]) == 0
    assert KEPT not in capsys.readouterr().out


def test_viewer_layer_marks_what_breaks_the_rule():
    """The part viewer's layer: the main outline, plus the extra outline (and holes) the layer check counts."""
    import manifold3d as mf
    from wingcad.viewer import layer
    body = mf.Manifold.cube([40, 20, 10], True)
    outer, extras, holes = layer(body, 0.0)
    assert outer is not None and not extras and not holes
    two = body + mf.Manifold.cube([4, 4, 10], True).translate([40, 0, 0])
    holed = body - mf.Manifold.cube([4, 4, 20], True)
    assert len(layer(two, 0.0)[1]) == 1 and len(layer(holed, 0.0)[2]) == 1


def test_viewer_skin_follows_the_outline():
    """The light skin shown while the 3D view turns: quads between the outlines (slits closed), facing out, from
    the max-X point round counter-clockwise; heights with no outline are left out."""
    import manifold3d as mf
    from wingcad.viewer import _shaded, skin
    body = mf.Manifold.cube([40, 20, 10], True) - mf.Manifold.cube([10, 0.3, 20], True).translate([-15, 0, 0])
    quads = skin(body, [-4.0, 0.0, 4.0, 50.0], n=48)
    assert quads.shape == (2 * 48, 4, 3)
    xy = quads.reshape(-1, 3)[:, :2]
    on_edge = np.minimum(20 - np.abs(xy[:, 0]), 10 - np.abs(xy[:, 1]))
    assert np.all(np.abs(on_edge) < 1e-3)  # on the box's sides: never down the slit
    assert quads[0, 0, :2] == pytest.approx([20, 10]) and quads[0, 1, 0] < 20  # top max-X corner, then CCW
    normal = np.cross(quads[:, 2] - quads[:, 0], quads[:, -1] - quads[:, 1])
    assert np.all(np.einsum("ij,ij->i", normal[:, :2], quads.mean(axis=1)[:, :2]) > 0)
    assert _shaded(quads, "#336699").shape == (2 * 48, 3)


@pytest.mark.parametrize("angle", [8.0, -6.0])
def test_root_dihedral_cuts_the_root_face_and_prints(angle):
    """Dihedral at the root: piece 1's root face is cut at half the angle, the piece is written tip end down
    with that face on top, and it still passes the layer check. Other pieces keep square faces."""
    wing = _variant(root_dihedral=angle)
    first, second = layout(wing.spec)[:2]
    assert piece_recipe(wing, first).root_tilt == angle / 2
    assert piece_recipe(wing, second).root_tilt == 0.0
    assert wing.root_wedge() > 1.0
    part = mesh.build(piece_recipe(wing, first), wing.spec.resolution.section_points)
    assert part.status().name == "NoError"
    result = check_layers(mesh.saved(part), 0.25)
    assert result.ok, result.summary()
    # the top faces facing up and tilted by half the angle about X: the root face
    m = part.to_mesh()
    v, f = np.asarray(m.vert_properties)[:, :3], np.asarray(m.tri_verts)
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(n, axis=1)
    n = n / (area[:, None] + 1e-12)
    top = (n[:, 2] > 0.9) & (tri[:, :, 2].min(axis=1) > part.bounding_box()[5] - 30)
    normal = (n[top] * area[top, None]).sum(axis=0)
    normal /= np.linalg.norm(normal)
    assert abs(np.degrees(np.arccos(normal[2])) - abs(angle) / 2) < 0.2
    assert abs(normal[0]) < 1e-3


def test_old_spec_with_a_flap_still_loads(tmp_path):
    """Flaps were removed: a spec saved with a `flap` block loads with it dropped, the aileron kept."""
    import yaml
    data = yaml.safe_load((EXAMPLES / "quick_test.yaml").read_text())
    data.update(format=5, aileron={"enabled": True, "start": 110.0, "span": 80.0, "chord_start": 50.0,
                                   "chord_end": 45.0, "socket": 10.0},
                flap={"enabled": True, "start": 10.0, "span": 50.0, "chord_start": 70.0, "servo": True,
                      "servo_end": "outboard"})
    path = tmp_path / "old.yaml"
    path.write_text(yaml.safe_dump(data))
    spec = load_spec(path)
    assert not hasattr(spec, "flap") and spec.aileron.enabled
    assert [s.kind for s in Wing(spec).surfaces] == ["aileron"]


@pytest.mark.parametrize("name", ["tailplane", "fin"])
def test_tail_examples_load_and_have_room(name):
    """The tail starting points: symmetric, the surface from the root, room for the spar and axle; the
    elevator is thinner than two rib heights, so its inset is a sliver, not nothing."""
    from wingcad.room import spar_room
    wing = Wing(load_spec(EXAMPLES / f"{name}.yaml"))
    assert spar_room(wing).ok and wing.aileron.start == 0 and wing.notch_span()[0] == 0
    ail = Aileron(wing)
    for z in (0.0, 100.0, wing.aileron.end):
        inner = ail.inset(z)
        assert not inner.is_empty and ail.outline(z).contains(inner)


def test_bed_fit_square_turned_and_too_big():
    """A 300 x 40 mm strip: fits a 310 mm bed square, a 260 x 260 bed only turned (the smallest turn that does,
    named), a 200 x 200 bed no way round; the height counts first."""
    from wingcad.fit import Footprint, bed_fit
    strip = Footprint(300.0, 40.0, 100.0, [[0, 0], [300, 0], [300, 40], [0, 40]])
    assert bed_fit(strip, 310, 310) == (True, "fits")
    assert bed_fit(strip, 41, 310) == (True, "turned 90 deg")
    ok, how = bed_fit(strip, 260, 260)
    turn = int(how.split()[1])
    assert ok and how.startswith("turned") and 0 < turn < 90
    sx, sy = strip.turned(turn)
    assert sx <= 260 and sy <= 260 and max(strip.turned(turn - 1)) > 260
    assert bed_fit(strip, 200, 200)[0] is False
    assert bed_fit(strip, None, None) == (True, "fits")
    assert bed_fit(strip, 310, 310, max_height=90) == (False, "100 mm tall, the printer takes 90")


def test_build_writes_the_parts_list_and_checks_the_bed(tmp_path, capsys):
    """The parts list names the rods, axle and caps per half and every printed part; a bed too small for
    piece 1 is warned about and the list says so."""
    from wingcad.cli import main
    wing = _aileron(caps__enabled=True, pieces__sides="both", pieces__bed_x=150.0, pieces__bed_y=150.0)
    path = tmp_path / "w.yaml"
    save_spec(wing.spec, path)
    assert load_spec(path).pieces.bed_x == 150.0
    assert main(["build", str(path), "--out", str(tmp_path / "out"), "--piece", "1", "--piece", "WC"]) == 0
    out = capsys.readouterr().out
    text = (tmp_path / "out" / "quick_test_parts.txt").read_text()
    assert text.splitlines()[0] == "Parts list for quick_test: both halves" and text in out.replace(
        f" (also in {tmp_path / 'out' / 'quick_test_parts.txt'})", "")
    assert "Front spar rod  16 mm, 200 mm long (root to tip), or one 400 mm rod through both halves" in text
    assert "Rear spar rod" in text and "Aileron axle    3 mm" in text and "wing cap, aileron cap" in text
    piece1 = next(line for line in text.splitlines() if line.strip().startswith("piece 1"))
    assert "both halves" in piece1 and "120 mm tall" in piece1 and "Turned" in piece1  # 200 x 30 mm
    assert "NOTE: fits the 150 x 150 mm bed turned" in out
    assert "wing end cap" in text and "aileron part" not in text  # only the parts this build wrote
    with pytest.raises(ValueError, match="go together"):
        _variant(pieces__bed_x=200.0)
    wing.spec.pieces.bed_x = wing.spec.pieces.bed_y = 120.0
    save_spec(wing.spec, path)
    assert main(["build", str(path), "--out", str(tmp_path / "out"), "--piece", "1"]) == 0
    out = capsys.readouterr().out
    assert "WARNING: does not fit the printer" in out and "DOES NOT FIT" in out


def test_printer_checks_off_by_default(tmp_path, capsys):
    """No printer details unless the user gives them: new specs and the examples leave them blank, and such a
    build reports no fit at all (no warning, no fit event, no Fits column in the parts list)."""
    from wingcad.cli import main
    from wingcad.gui import default_spec
    from wingcad.spec import WingSpec, printer_set
    assert not printer_set(WingSpec(name="w", airfoil="naca2412", span=600, root_chord=300, tip_chord=200).pieces)
    assert not any(default_spec()["pieces"][k] for k in ("max_print_height", "bed_x", "bed_y"))
    for example in sorted(EXAMPLES.glob("*.yaml")):
        assert not printer_set(load_spec(example).pieces), example.name
    wing = _variant()
    path = tmp_path / "w.yaml"
    save_spec(wing.spec, path)
    assert main(["build", str(path), "--out", str(tmp_path / "out"), "--piece", "1", "--progress"]) == 0
    out = capsys.readouterr().out
    assert "fit the printer" not in out and "mm bed" not in out and '"fit"' not in out and "Fits" not in out
