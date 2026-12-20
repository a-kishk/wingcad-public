# wingcad

wingcad turns a wing spec (airfoil, span, taper, spars, ribs) into print-ready wing pieces for vase-mode
("spiralized outer contours") printing in LW-PLA. It follows Ali Kishk's SolidWorks method, described in the
Wing Design Guide (*Designing a New Internal Rib Structure For Lightweight UAV Fixed-Wings – An Instructional
Manual*, [docs/wing-design-guide.pdf](docs/wing-design-guide.pdf)), but builds the geometry directly in code.
Section numbers in this README refer to that guide.

Every step of the method serves one rule: **each print layer must be a single closed outline with no holes**,
so that the slicer can print it as one continuous extrusion. wingcad builds each piece as a solid body with
thin slits cut in from the skin, and the slicer prints every slit as a double-walled rib. The guide explains
the reasoning behind each design choice and shows how to build the same parts by hand in SolidWorks.

Ailerons (guide 1.6), a servo pocket (1.7) and end caps are optional extras.

## Commands

```
wingcad-gui [spec.yaml]                  open the editor window (same as: wingcad gui [spec.yaml])
wingcad build spec.yaml                  build every piece to STL and layer-check it
    --step                               also write STEP files (needs OpenCascade; 2-3 min per piece)
    --step-only                          STEP files only (same as --step --no-stl)
    --sldprt                             also build each wing piece as a SolidWorks part (Windows with SolidWorks)
    --no-stl                             skip the STL files and their check (use with --step or --sldprt)
    --piece N                            build only this piece: 1, 2..., A1, A2... (aileron parts),
                                         WC or AC (wing or aileron end cap); repeat for several
    --out DIR                            output folder (default out/<name>)
    --rebuild                            build every part again, including unchanged ones
    --jobs N                             parts built at once (1 builds them one after another)
    --no-check                           skip the layer check
    --layer-height MM                    layer height for the check (default 0.2)
    -v, --verbose                        more detail in the log
wingcad check FILE...                    layer-check STL or STEP files
    --axis x|y|z                         print direction of the file (default z)
    --fast                               STEP: check a fine mesh instead of the exact surfaces (seconds, not minutes)
    --every N                            STEP: check only every Nth layer
    --jobs N                             STEP: worker processes (default one per core, at most 8)
    --layer-height MM                    default 0.2
wingcad compare PIECE.step PIECE.stl     compare a STEP piece with its STL, section by section
    --stations N                         sections along the span (default 60)
    --fast                               slice a fine mesh of the STEP instead of its exact surfaces
wingcad import-xflr5 WING.xml            make a spec from an XFLR5 wing or plane XML export
    --foil FILE.dat                      an airfoil the wing uses, if it isn't next to the XML (repeatable)
    --wing NAME                          which wing of a plane export (default: the main wing)
    --out FILE.yaml                      spec file to write (default <name>.yaml next to the XML)
    --force                              overwrite an existing spec file
wingcad shortcut                         add Start menu and desktop shortcuts (Linux: app menu)
wingcad --version
```

For example, `wingcad build examples/mk3_right.yaml --step` builds the MK3 example wing to STL and STEP.

## Install

### Windows

Download an installer from the [latest release](https://github.com/a-kishk/wingcad-public/releases/latest)
and run it. It needs no admin rights and no Python, since it brings its own Python 3.12.

* [wingcad-setup.exe](https://github.com/a-kishk/wingcad-public/releases/latest/download/wingcad-setup.exe)
  exports STL and is the one most people want.
* [wingcad-setup-full.exe](https://github.com/a-kishk/wingcad-public/releases/latest/download/wingcad-setup-full.exe)
  adds STEP export (OpenCascade) and is a bigger download.

Both can build SolidWorks parts on a PC that has SolidWorks installed. The newest build of main, made after
every merge but not yet released, is in the [dev pre-release](https://github.com/a-kishk/wingcad-public/releases/tag/dev).
To update, or to switch between the two installers, run the new one over the old install.

wingcad installs for your user only, into `%LOCALAPPDATA%\Programs\wingcad`, with a Start menu shortcut
(a desktop shortcut and the `wingcad` command on PATH are optional). It works in `Documents\wingcad`, which
gets a copy of the examples and holds your specs and builds; updates and uninstalling leave that folder
alone. Window settings and imported airfoils are kept in `%APPDATA%\wingcad`. Because the installer isn't
code-signed, SmartScreen may warn about an unknown publisher: choose "More info", then "Run anyway".

### Linux and macOS

There is no installer, so install wingcad with pip into a Python 3.12 or 3.13 environment:

```
python3 -m venv ~/.venvs/wingcad && . ~/.venvs/wingcad/bin/activate
pip install "wingcad[gui] @ git+https://github.com/a-kishk/wingcad-public"    # "wingcad[gui,step]" for STEP
wingcad-gui
```

The window needs tkinter, which comes with the python.org installers; on Debian or Ubuntu install
`python3-tk`, on Fedora `python3-tkinter`. The examples are in the repo's [examples](examples) folder.

### For development

This needs Python 3.12 or 3.13; older versions such as 3.9 won't work. The environment lives outside the
code folder (in `%USERPROFILE%\.venvs\wingcad`), so the folder only ever holds the code and `out\`. In
PowerShell:

```
winget install -e --id Python.Python.3.12 --scope user   # or the python.org installer
py -3.12 -m venv "$env:USERPROFILE\.venvs\wingcad"
& "$env:USERPROFILE\.venvs\wingcad\Scripts\Activate.ps1"
python -m pip install --upgrade pip
git clone https://github.com/a-kishk/wingcad-public.git wingcad
cd wingcad
pip install -e ".[step,gui,dev]"      # drop "step" for STL only, "gui" for no window
pip install -e ".[solidworks]"        # optional, with SolidWorks installed
Remove-Item -Recurse -Force wingcad.egg-info
Set-Content "$env:USERPROFILE\.venvs\wingcad\Lib\site-packages\no_pycache.pth" "import sys; sys.dont_write_bytecode = True"
pytest                                # about 20 s
wingcad shortcut                      # Start menu and desktop shortcuts
```

After this, the shortcut opens the window straight from the clone, and since the install is editable a
`git pull` takes effect immediately. If you move or rename the folder, run the `pip install -e` line again
from its new place, followed by `wingcad shortcut`. The `no_pycache.pth` line keeps `__pycache__` folders
out of the code. Keep the quotes around `".[step,gui,dev]"`, because PowerShell splits the unquoted form at
the commas. If PowerShell refuses to run `Activate.ps1`, allow local scripts once with
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

## Using wingcad

Most people will work in the window: edit the spec on its tabs (hover over any field for what it does),
watch the planform and section previews update, then press "Save and build" (F5). Specs are plain YAML, so
they can also be written by hand and built with `wingcad build`; [examples/mk3_right.yaml](examples/mk3_right.yaml)
is a complete wing measured from the MK3, and [wingcad/spec.py](wingcad/spec.py) lists every field with its
default.

Each build goes into its own folder, `out/<name>/` by default, together with a copy of the spec and its
airfoil files and a `<name>_parts.txt` list of the rods, axles, servos and printed parts the wing needs.
Pieces are written standing up, with the span along +Z and the root end on the bed at Z = 0. Building
into a folder that already holds a build keeps every part whose geometry and settings haven't changed, so
editing one piece only rebuilds that piece (use `--rebuild` to build everything). STL parts are built in
parallel, and STEP and SolidWorks builds run several parts at once when there are enough cores and memory.

`pieces.sides` chooses the right half (the default), the left half or both. The left half's files get
`_left` after the spec name, and since the halves are mirror images, building both costs little more than
building one.

### Coordinates and the spar

Z runs along the span from the root face, X along the chord towards the trailing edge, and Y up, with the
front spar centre at the origin. The spar is always straight (guide 1.1), so dihedral tilts the holes
rather than the spar, and taper or dihedral bring the hole closer to the skin towards the tip. When the skin
around a hole would be thinner than `spar.min_wall`, the build stops and reports the span, tip chord and
dihedral range that would fit; the window shows the same on the Spar tab. In the section view you can drag
the spar holes with the mouse (hold Shift to move both ways at once).

### Airfoils

`airfoil` (and `tip_airfoil`, to blend into another section towards the tip) accepts a library name
(`ag35`, `clarky`, `e205`, `e214`, `e387`, `fx63137`, `mh32`, `mh45`, `mk3`, `rg15`, `s1223`, `s3021`,
`sd7037`, `sd7062`), a generated NACA 4- or 5-digit section such as `naca2412` or `naca23012`, a Selig or
Lednicer `.dat` file relative to the spec, or the name of an airfoil imported in the window.

### Multi-panel wings and root dihedral

Panel breaks (`sections`) let the planform bend at given span stations, each with its own chord and
optionally its leading edge position, airfoil and incidence. Between breaks each panel tapers straight
and the airfoil blends linearly; `tip_le` sets sweep at the tip in the same way. The spar still runs
straight through every panel, so check the spar room after adding a crank.

```yaml
sections:
  - {z: 350, chord: 250, le: 8.75}
  - {z: 600, chord: 200, le: 30, airfoil: sd7037, incidence: -1}
tip_le: 45
```

`root_dihedral` puts the dihedral at the root joint instead: each half keeps its own straight spar, the
two spars are joined by a bent joiner, and each root face is cut at half the angle (up to 20 degrees
either way). Piece 1 is then printed tip end down. SolidWorks parts keep a square root face, which you
cut yourself.

### Import from XFLR5

Export the wing or plane from XFLR5 to XML and its airfoils as `.dat` files, then run
`wingcad import-xflr5 wing.xml` or use File > Import XFLR5 in the window. The spec takes span, chords,
sweep, dihedral, twist and airfoils from XFLR5, with each bend in the planform becoming a panel break, and
uses wingcad's defaults for everything to do with printing. Since wingcad builds one straight spar, a wing
whose dihedral changes partway out is refused; import its panels as separate wings or give them all the
same dihedral. Only the right half is imported, and XFLR5 files older than the `<explane>` format can't
be read.

### Rib patterns

Vase mode can only print ribs that run along the span or diagonally, because a chordwise rib would be a
flat slit inside a single layer. The grid patterns are built from diagonals at `angle` degrees either side
of the span (at most 80), crossing at nodes that sit in columns: one column `offset` mm behind the front
spar, then a column every `front_pitch` mm ahead of it and every `rear_pitch` mm behind it. A diamond is
twice the column spacing wide, so a spacing of 10 gives the guide's 20 mm squares. `origin_z` shifts the
whole pattern along the span.

* `diamond` uses the diagonals only.
* `truss` (default) adds a spanwise rib along every node column (guide 1.3, figure 9).
* `honeycomb` uses the same columns as cell corners, with spanwise walls `wall` mm long on alternate
  columns joined by slanted walls; leaving `wall` blank gives regular hexagons at 60 degrees.
* `freehand` takes your own straight ribs, drawn in the window's planform or listed in the spec as
  `lines: [[x0, z0, x1, z1], ...]` (mm behind the front spar, mm from the root) with full-depth discs in
  `pillar_discs: [[x, z, radius], ...]`. Editing a grid in the planform switches it to freehand.
* `imported` reads a design from an ASCII DXF or an SVG file, drawn as the planform shows the wing (root
  on the left, leading edge at the top, in mm). Lines, arcs, splines and paths become ribs and circles
  become full-depth discs. The design is stored in the spec, and any piece more than 80 degrees from the
  span is left out.

Ribs reach `height_root` in from the skin, tapering to `height_tip`. They go full depth (from the skin
to the camber split) inside `pillar_bands`, given as `[from, to]` mm behind the spar with `to: null`
running to the trailing edge, and in discs of `pillar_node_radius` around the nodes on the
`pillar_lines` stations. The window's presets (Truss, Diamond, Wide diamond from the MK3 part, Honeycomb)
are good starting points.

### Ailerons, servo pocket and end caps

With `aileron.enabled`, the wing gets a cove behind a straight hinge line and the aileron is built as
separate parts (`A1`, `A2`...), split at the wing's cuts, with a round nose and a straight axle hole
that runs on into the wing past each end. Where the cut-out ends inside a wing piece, the build log says
to print that piece tip end down. `servo.enabled` adds a servo pocket at one end of the cut-out; specs
where the pocket would break through the skin, hit the axle hole or not fit inside one piece are refused
with the reason. `caps.enabled` builds the wing tip cap (`WC`) and, with ailerons, the aileron cap with
its push-rod horn (`AC`). The caps print solid in plain PLA, so they are checked as closed solids instead
of with the vase layer check.

[examples/tailplane.yaml](examples/tailplane.yaml) and [examples/fin.yaml](examples/fin.yaml) are starting
points for a tail, with the elevator or rudder built as an aileron that starts at the root.

### SolidWorks parts

`--sldprt` (Windows with SolidWorks) builds each wing piece as a native part with a full feature tree,
following the guide's recipe. Every piece is linked to a `<wing>_base.SLDPRT` saved alongside it, so keep
the files together. Right halves are the left-half part mirrored at the end of its tree. Aileron parts and
end caps are skipped. `tools/sw_build.py examples/mk3_right.yaml --piece 1 --out out/sw` builds one piece
and also saves SolidWorks' own STEP and STL exports of it; check that STL rather than the STEP, whose
trailing-edge edges `wingcad check` can't slice.

## Checking results

`wingcad build` reads back every STL it writes, slices it at 0.2 mm and fails if any layer has more than
one outline or a hole larger than 0.5 mm². It checks the file rather than the in-memory part because an
STL stores corners less precisely, which can matter where slits meet. `wingcad check part.step` runs the
same check on the exact STEP geometry (an MK3 piece takes about 6 minutes on 4 cores, or seconds with
`--fast`), and `wingcad compare` compares the section area of a STEP piece with its STL at 60 heights to
catch a cut that went wrong in OpenCascade.

The [tools](tools) folder holds a few more scripts: `preview.py part.stl preview.png` draws some layers and
a planform map of the slits, `compare_reference.py` compares a piece's skin with a reference STL, and
`fuzz.py --count 40 --seed 7` builds and checks random wings, keeping any that fail for a rerun.

## Continuous integration and releases

GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs `pytest` on every pull request
and push to main, builds `mk3_right` and four variants to STL and checks every file. Changes to the
geometry, the STEP backend, the checks or the pinned versions also build
[ci/step_test.yaml](ci/step_test.yaml) to STEP and check and compare it. A nightly run fuzzes random wings
when main has changed, and on Sundays every MK3 piece is built to STEP and fully checked. Any tier can be
started by hand from Actions > CI > Run workflow. CI and both installers use the versions pinned in
[ci/constraints.txt](ci/constraints.txt); upgrade those in a pull request of their own, since a new
OpenCascade can change how booleans behave.

Every merge to main rebuilds and tests both installers and replaces the dev pre-release. To make a
release, raise the version in `pyproject.toml` and `wingcad/__init__.py` and add a section to
[CHANGELOG.md](CHANGELOG.md) in a pull request, merge it, then tag that commit `v<version>` and push the
tag.

## Licence

wingcad is MIT licensed (see [LICENSE](LICENSE)): you are free to use, change and share it, including
commercially, as long as the copyright notice stays with it. The parts you build with it are yours.

The installers bundle other open-source software under its own licences, listed in full in
`THIRD-PARTY-NOTICES.txt` in the install folder. Two of them are LGPL-2.1: GEOS (inside shapely) and, in
the full installer, OpenCascade.

The library airfoils come from the UIUC Airfoil Coordinates Database, and the MK3 example and airfoil from
the DroneTeam's MK3 wing, published with their permission (see
[wingcad/airfoils/SOURCES.txt](wingcad/airfoils/SOURCES.txt)).

## Credits

wingcad and the vase-mode wing design method it follows are by Ali Kishk.
