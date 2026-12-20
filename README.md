# wingcad

Turns a wing spec (airfoil, span, taper, spars) into print-ready wing pieces for vase-mode
("spiralize outer contour") printing in LW-PLA. It follows Ali Kishk's SolidWorks
method, the Wing Design Guide (*Designing a New Internal Rib Structure For Lightweight UAV
Fixed-Wings – An Instructional Manual*, [docs/wing-design-guide.pdf](docs/wing-design-guide.pdf)),
but builds the geometry directly in code. Section numbers below ("guide 1.4") are that guide's.

Ailerons (guide 1.6), the servo pocket (1.7) and the end caps are optional; aileron parts are STL
only for now.

## What it makes

Every step in the design guide serves one rule: **each print layer must be a single closed
outline with no holes**, so the slicer can print it as one continuous extrusion. wingcad builds
each piece as a solid body with thin slits cut in from the skin; the slicer prints every slit as
a double-walled rib.

| Guide step | In wingcad |
| --- | --- |
| 1.1 Wing separation | `pieces.cuts`; each piece keeps the 20 mm adjoining section past its cut |
| 1.2 Adjoining sections | tip side: plain solid sleeve. Base side: plug shrunk by 1 mm, ribbed like the rest |
| 1.3 Ribs | `ribs.pattern` (see below). Thin feature 0.1 mm |
| 1.4 Rib height (boundary cuts) | ribs reach `height_root` (5 mm) in from the skin, tapering to `height_tip` (2.5 mm). Full depth in the pattern's pillars and wherever the airfoil is thinner than two ribs (near the TE) |
| 1.4 Spar holes | hole through the body, ring 0.05 mm larger through the ribs, one 0.1 mm slit from the hole up through the skin. Rear spar only in the base piece, `depth` mm deep |
| 1.5 Combining | 0.05 mm camber split along a line through the LE, every hole centre and the TE |
| 1.6 Aileron design | `aileron` (off by default): cut out of the wing with a cove around its round nose, built as parts of its own, see below |
| 1.7 Servo placement | `servo` (off by default): a pocket behind the hinge axle at one end of the aileron cut-out, see below |
| End caps (not in the guide) | `caps` (off by default): a cap on the wing tip and one on the aileron with the push-rod horn, see below |

## Install on Windows (installer)

Download the installer from the newest release on the repo's Releases page and run it.
No admin rights and no Python needed: it brings its own Python 3.12 and the window.

* [wingcad-setup.exe](https://github.com/a-kishk/wingcad/releases/latest/download/wingcad-setup.exe):
  STL export, the usual pick.
* [wingcad-setup-full.exe](https://github.com/a-kishk/wingcad/releases/latest/download/wingcad-setup-full.exe):
  the same plus STEP export (OpenCascade), a bigger download. Without it the
  window greys out the STEP tick box.

Both include pywin32, so on a PC with SolidWorks installed the window also offers an SLDPRT tick box.

The newest build of main, made after every merge and not yet released, is the "dev" pre-release:
[wingcad-setup.exe](https://github.com/a-kishk/wingcad/releases/download/dev/wingcad-setup.exe),
[wingcad-setup-full.exe](https://github.com/a-kishk/wingcad/releases/download/dev/wingcad-setup-full.exe).

To update, or to switch between the two, download one again and run it over the old install.

* It installs for your user only into `%LOCALAPPDATA%\Programs\wingcad`, and adds a "wingcad"
  Start menu shortcut (desktop shortcut and the `wingcad` command on PATH are tick boxes).
* The window starts in `Documents\wingcad`, which gets a copy of the examples; specs and `out\`
  builds go there. An update never overwrites those examples, an uninstall (Settings > Apps) leaves
  the folder alone. Window settings and imported airfoils stay in `%APPDATA%\wingcad` as before.
* It never touches a git clone. The Start menu shortcut has the same name as the one
  `wingcad shortcut` makes, so it replaces the development shortcut; run `wingcad shortcut` from the
  venv to point it back at the clone.
* Windows SmartScreen may warn that the publisher is unknown (the installer isn't code-signed):
  "More info" > "Run anyway".

The installer is built by `installer/build.ps1` (a copy of Python with wingcad installed into it,
packed by Inno Setup; `-Full` adds STEP) on GitHub Actions, which lists each part's size in the
run's summary. Every merge to main that changes the code, the examples
or the installer rebuilds it, tests it and replaces the "dev" pre-release (version
`<pyproject version>.<run number>`, shown in Settings > Apps). To release: raise the version in
`pyproject.toml` and `wingcad/__init__.py` and add a section to `CHANGELOG.md` in a PR, merge it, then tag that commit `v<version>` and push the
tag; that publishes the numbered release the links above point to.

## Install on Linux or macOS

There's no installer; pip installs wingcad into a Python 3.12 or 3.13 environment:

```
python3 -m venv ~/.venvs/wingcad && . ~/.venvs/wingcad/bin/activate
pip install "wingcad[gui] @ git+https://github.com/a-kishk/wingcad"           # add ",step" inside the brackets for STEP
wingcad-gui                                                                     # or: wingcad build spec.yaml
```

The window needs tkinter: it comes with the python.org installers; on Debian/Ubuntu install `python3-tk`,
on Fedora `python3-tkinter`. The examples are in the repo's `examples` folder.

## Install for development

Needs Python 3.12 or 3.13 (numpy 2.5 needs 3.12+; CI tests both).
An older system Python such as 3.9 will not work. The Python environment lives outside this
folder (in `%USERPROFILE%\.venvs\wingcad`), so the folder only ever holds the code and `out\`.

In PowerShell:

```
winget install -e --id Python.Python.3.12 --scope user   # or the python.org installer
py -3.12 -m venv "$env:USERPROFILE\.venvs\wingcad"
& "$env:USERPROFILE\.venvs\wingcad\Scripts\Activate.ps1"
python -m pip install --upgrade pip
git clone https://github.com/a-kishk/wingcad.git      # or download the code as a zip from the repo page
cd wingcad
pip install -e ".[step,gui,dev]"      # drop "step" if you only need STL, "gui" if you don't want the window
pip install -e ".[solidworks]"        # optional, with SolidWorks installed: pywin32 for SolidWorks parts
Remove-Item -Recurse -Force wingcad.egg-info                  # install leftover, not needed
Set-Content "$env:USERPROFILE\.venvs\wingcad\Lib\site-packages\no_pycache.pth" "import sys; sys.dont_write_bytecode = True"
pytest                                # about 20 s
wingcad shortcut                      # adds wingcad to the Start menu and the desktop
```

From then on, start the window from the Start menu or the desktop icon: no terminal, no
activating. It opens the spec you had open last. The shortcut runs
`%USERPROFILE%\.venvs\wingcad\Scripts\wingcad-gui.exe` in this folder; the window's
Help > "Add Start menu and desktop shortcuts" does the same as `wingcad shortcut`. Dropping a
`.yaml` file on the desktop icon opens that spec.

* The install is editable: after a `git pull` the new code is used straight away. It points at
  this folder by its path, so if the folder is moved or renamed, run the `pip install -e` line
  again from the new place (with the venv activated), then `wingcad shortcut` again.
* The `no_pycache.pth` line stops Python writing `__pycache__` folders into the code.
* Keep the quotes around `".[step,gui,dev]"`: PowerShell splits the unquoted form at the commas.
* For the command line, in a new terminal run the `Activate.ps1` line again before `wingcad`. If
  PowerShell refuses to run it, allow local scripts once with
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
* If pip says `File "setup.py" or "setup.cfg" not found ... editable mode currently requires a
  setuptools-based build`, it is the old pip of the system Python: activate the venv first.

## Use

```
wingcad build examples/mk3_right.yaml                # STL per piece + layer check, seconds
wingcad build examples/mk3_right.yaml --step         # also STEP per piece, about 2-3 min per piece
wingcad build examples/mk3_right.yaml --sldprt       # also a native SolidWorks part per wing piece (Windows, SolidWorks)
wingcad build examples/mk3_right.yaml --sldprt --no-stl   # SolidWorks parts only (--no-stl works with --step too)
wingcad build examples/mk3_right.yaml --piece 1      # one piece only (A1, A2... aileron parts, WC/AC end caps)
wingcad check some_part.stl --axis z                 # layer-check any STL (axis = print direction)
wingcad check out/mk3_right/mk3_right_piece1.step    # layer-check a STEP file's exact geometry (minutes)
wingcad compare part.step part.stl                   # a STEP piece against its STL, section by section
wingcad import-xflr5 examples/xflr5/glider.xml      # new spec from an XFLR5 wing or plane XML export
wingcad-gui examples/mk3_right.yaml                  # edit, preview and build in a window (or: wingcad gui)
wingcad shortcut                                     # Start menu and desktop shortcut for the window
```

Output goes to `out/<name>/`. Pieces are written standing up: span along +Z, base end on the
bed at Z = 0.

`pieces.sides` (the window's "Wing" buttons under Build) picks the wing halves: `right` (the default),
`left` or `both`. The two are mirror images: the right half's files keep the plain names
(`mk3_right_piece1.stl`), the left half's get `_left` after the spec name (`mk3_right_left_piece1.stl`).
Every part is built once and written for each half, and a mirror image layer-checks the same, so `both` costs
hardly more than one. Aileron parts and end caps come in both halves too. SolidWorks parts follow the same
names: each is built as the left half, and the right half is that part mirrored about the Right Plane (a
Mirror feature at the end of its tree, the built body deleted), so `both` builds each piece once. Builds from
before this saved the left half under the plain name.

Until this setting, every build was a left half under its plain name: X to the trailing edge, Y up and Z along
the span make a left wing. A plain build now writes the true right half.

A build into a folder that already holds one keeps the parts that haven't changed (their geometry, the
settings that make them and wingcad itself), so changing one piece, or the aileron in one, only builds that
piece again: the log says "unchanged since the last build, kept". STEP files are kept the same way, which saves
minutes per piece, and so are SolidWorks parts, as long as the wing base part they are linked to is unchanged too
(the base part is built again only when the wing's shape, holes or rib height change, and then every SolidWorks
piece is built again; a change to the rib pattern keeps it and builds only the pieces again). The folder's `wingcad-built.json` records what was built; a file changed or replaced since
is built again. `--rebuild` builds everything.

In the window, double-click a piece in the list under Build (or pick it and press View part) to see its STL:
a 3D view on one side, its print layers one by one on the other, with a slider through them. Extra outlines and
holes, what fails the layer check, are drawn in red, and "Problem >" jumps from one failing layer to the next.

The STL parts (and their layer checks) are built at once, one worker process per part (`--jobs`, at most 4 by
default; `--jobs 1` builds them one after another). Then the STEP files, several at once too: one part per two CPU
cores (OpenCascade keeps two to three cores busy on one part), and only as many as the free memory holds (about
2 GB each); `--jobs` sets the number here as well. On 4 cores that is 2 at once: MK3's three STEP pieces took 7 min
instead of 8; with 8 or more cores the gain is bigger. The SolidWorks parts come last: while your SolidWorks
session makes the wing base part, the build starts more SolidWorks sessions (one per CPU core but one, and only
as many as the free memory holds, about 2 GB each), and then every session builds pieces at the same time.
SolidWorks makes one feature at a time on one core, so this is where several cores help most. Those extra
sessions close when the build is done; `--jobs 1` builds the pieces one after another in your session. While
it builds, SolidWorks' view animation is switched off (entering each sketch otherwise waits half a second for the
view to turn, which was over half of the base part's time) and your own speed is put back when the build ends. If
a build is killed while the animation is off, the next build puts it back (or set it yourself under Tools >
Options > System Options > View).

## The spec

See `examples/mk3_right.yaml` (measured from the MK3 STLs) and `wingcad/spec.py` for every
field and its default. Coordinates: Z along the span from the root face, X along the chord towards
the trailing edge, Y up. The front spar centre is the origin and the spar is always straight;
dihedral tilts the holes, not the spar.

### Hole sizes

Each hole is its rod's diameter plus `print_thickness` (1.0 mm by default): `spar.rod` 16 mm gives the
guide's 17 mm spar hole, `aileron.axle` 3 mm the 4 mm axle hole. `spar.rear.rod` blank uses the front
spar's. Specs from before this, which gave the hole diameters (`spar.diameter`, `axle_diameter`), load
with the same holes.

### Pieces that fit the printer

The printer checks are off by default: new specs and the examples give no printer, and a build without one
checks nothing against it (no warnings, no Printer column, no fit in the parts list). Tick "Check against my
printer" on the Pieces tab, or set any of the fields below in the spec, to turn them on.

`pieces.max_print_height` is the printer's build height. A build warns about any taller piece and names cuts
that fit; the window's "Fit cuts to max print height" button (Pieces tab) sets them: the fewest pieces no
taller than that, each counting its adjoining section, as even as the wing allows. A cut that would leave an
aileron part too short or split the servo pocket moves to the nearest station that works, in 5 mm steps.

`pieces.bed_x` and `bed_y` are the printer's bed (Bed X and Bed Y on the Pieces tab; leave both blank for no
check). Every part's footprint is measured on its STL as written, standing as it prints. A part that fits
only turned on the bed gets a note with the smallest turn that works ("fits the 256 x 256 mm bed turned 37
deg"); one that fits no way round gets a warning. The window's Results list shows the same in its Printer
column, red when a part is too tall or too big.

### Parts list

Every build writes `<name>_parts.txt` into the build folder and ends its log with the same list:

* for each wing half: the front spar rod (diameter, root to tip; with both halves and no dihedral, also
  as one rod through both), the rear spar rod and how far it goes into piece 1, the aileron axle
  (diameter, socket to socket), each servo pocket's size and end, the end caps and their screw, and the
  joiner's bend for a dihedral at the root;
* every printed part of the build: which half, its height, its footprint and, when a printer is given, whether
  it fits it.

### Moving the spars in the section view

The section under the planform takes the spar holes by the mouse: drag the front spar's hole and the Spar tab's
position (x/c) and height (y/c) follow, worked out so the hole lands where it was dropped in that section (the
spar is straight, so its place in the chord changes along the span). A drag moves along the section's chord
line or square to it, whichever way the mouse went further, so one of the two changes at a time; hold Shift to
move both ways. Along the chord, a spar on the camber line (blank height) stays on it. The rear spar's hole
moves along the root chord line, setting its offset. Typing the numbers works as before.

### Room for the spar

Because the spar is straight, taper and dihedral bring its hole closer to the skin towards the tip
(the guide assumes a straight spar, 1.1). `spar.min_wall` (2 mm by default: the hole's wall and the skin as two separate vase
lines; MK3's tip has about 3 mm) is the thinnest skin allowed between any hole and the outside.
`wingcad build` stops before building a wing that goes below it, and says what would fit: the span
this taper reaches, the smallest tip chord at this span, and the dihedral range. The window shows
the same on the Spar tab and shades the part of the planform where the wall is too thin. MK3's tip
holds the spar with hardly any room: about -0.07 to 0.14 degrees of dihedral fit.

Airfoils (`airfoil`, and `tip_airfoil` to blend to another section at the tip) can be:

* a built-in library name: `clarky`, `e205`, `e214`, `e387`, `sd7037`, `sd7062`, `s3021`, `s1223`,
  `fx63137`, `mh32`, `mh45`, `rg15`, `ag35`, `mk3` (coordinates from the UIUC airfoil database);
* a NACA section, generated: `naca2412` (4-digit) or `naca23012` (5-digit, camber lines 210 to 250);
* a Selig or Lednicer `.dat` file, relative to the spec file;
* the name of an airfoil imported in the window ("My airfoils", kept in the settings folder,
  `%APPDATA%\wingcad\airfoils`, not in the code folder).

In the window, the `...` button next to an airfoil opens the picker: the library with a preview of
each shape, the spar hole drawn to scale and a warning when it doesn't fit, a NACA box, and
"Import .dat..." for your own files. A build folder always gets a copy of the airfoil files used.

### Import from XFLR5

Design and analyse the wing in XFLR5, then export it to XML (wing editor or plane: Export to XML)
and export its airfoils as `.dat` files (airfoil design view: File > Export foil).
`wingcad import-xflr5 wing.xml` (or the window's File > Import XFLR5) makes a new spec from it:

* from XFLR5: span, chords, sweep (the leading-edge offsets), dihedral, twist (plus the wing's tilt
  angle) as incidence, and the airfoils. Every section where the planform bends becomes a panel break
  (see Multi-panel wings below); sections on a straight taper with their neighbours are merged. The
  `.dat` files are found next to the XML or given with `--foil`, matched on their name, and copied into
  My airfoils; NACA and library airfoils need no file. `--wing Elevator` picks another wing of a plane
  export.
* wingcad's defaults: spar, ribs, pieces (no cuts yet), ailerons, servo and caps. XFLR5 knows
  nothing about printing, so set those on their tabs. The import ends with the spar room check.

wingcad builds one straight spar through the whole wing, so a few things don't come across:

* A wing whose dihedral changes partway out (polyhedral) is refused, naming where: the spar can't
  bend. Import the panels as separate wings, or give every panel the same dihedral.
* wingcad's dihedral keeps one spar straight across both halves and tilts the holes through the
  sections, so only a small angle fits. If each half gets its own spar, set it to 0
  and put the angle in `root_dihedral` instead.
* Only the right half is imported. XFLR5 file versions from before the `<explane>` XML can't be read.

### Multi-panel wings

A wing can bend at panel breaks (`sections` in the spec, "Panel breaks" on the Wing tab). Each break
is a span station with its chord, and if wanted its leading edge (`le`, mm behind the root's, before
incidence), airfoil and incidence. Between breaks each panel tapers straight and the airfoil blends
linearly; a blank airfoil or incidence carries on from the stations either side. `tip_le` sets the
tip's leading edge the same way, so a swept wing needs no taper. The front spar stays straight
through every panel, so check the spar room: a crank that sweeps the leading edge back moves the spar
forward in the section.

```yaml
sections:
  - {z: 350, chord: 250, le: 8.75}
  - {z: 600, chord: 200, le: 30, airfoil: sd7037, incidence: -1}
tip_le: 45
```

### Dihedral at the root

`root_dihedral` ("Dihedral at the root" on the Wing tab) is the angle between the two halves, made
at the root joint instead of along the span: each half keeps its own straight spar, and the two
spars are joined by a joiner bent to that angle. Each root face is cut at half the angle (through
the bottom edge for dihedral, the top edge for anhedral) so the faces meet flat. Piece 1 is then
written tip end down, with the slanted root face as its last layers, and has no ribs in the short
wedge at the root, so every layer stays one outline. SolidWorks parts keep a square root face; cut
it there. Up to 20 degrees either way.

```yaml
root_dihedral: 6
```

### Rib patterns

Vase mode can only print ribs that run along the span or diagonally: a chordwise rib would be a
flat slit inside one layer. Every pattern is built from diagonals at `angle` degrees either side of
the span axis (at most 80). They cross at nodes that sit in columns along the span: one column
`offset` mm behind the front spar, then a column every `front_pitch` mm ahead of it and every
`rear_pitch` mm behind it. A diamond is twice the column spacing wide, so `10` gives the guide's
20 mm squares; at 45° the cells are square. `origin_z` slides the pattern along the span.

`ribs.pattern` picks what goes on top of the diagonals:

| pattern | ribs |
| --- | --- |
| `diamond` | the diagonals only |
| `truss` (default) | plus a spanwise rib along every node column (guide 1.3, figure 9) |
| `honeycomb` | hexagonal cells instead: see below |

A honeycomb uses the same columns, with its nodes at the cell corners. Spanwise walls `wall` mm long
sit on every node column, taking turns from one column to the next, and slanted walls at `angle`
from the span join the end of each to the nearest wall ends on both neighbouring columns. A cell is
twice the column spacing wide across its spanwise walls. `wall: null` (blank in the window) makes
every wall as long as the slanted ones, so 60° gives regular hexagons; a longer `wall` stretches the
cells along the span. Where `front_pitch` and `rear_pitch` differ, the two honeycombs meet on a
spanwise rib along the `offset` column. Node discs (below) go around every corner on the node
column nearest each `pillar_lines` station. Rib thickness, rib height, full-depth zones and the
camber split are the same as for the other patterns.

Ribs reach `height_root` in from the skin, tapering to `height_tip`. They go full depth (skin to
camber split) in `pillar_bands`, `[from, to]` mm behind the spar (`to: null` runs to the TE), and in
discs of `pillar_node_radius` around the nodes on the `pillar_lines` chord stations.

Presets, as starting points (the window's "Start from" menu, values in `RIB_PRESETS` in `spec.py`):

| preset | layout |
| --- | --- |
| Truss | the defaults: truss at 45°, 20 mm columns ahead of the spar, 40 mm behind, full-depth nodes on lines 0, 80 and 200 mm |
| Diamond | diamond, 10 mm columns (20 mm squares), no full-depth zones besides the TE |
| Wide diamond | measured from the MK3 base part's STL: diamond, 25 mm columns (50 mm squares), node column 8.2 mm behind the spar, bands at -12 to 12, 70 to 82 and 160 mm to the TE |
| Honeycomb | honeycomb at 60°, 10 mm columns (regular hexagons 20 mm across, 11.5 mm walls), full depth in 3 mm discs at the corners on lines 0, 80 and 200 mm |

The MK3 part also has a few ribs that go deep but not quite full depth around 60-70 mm behind the
spar; the Wide diamond preset leaves those at normal rib height.

#### Freehand ribs

`pattern: freehand` builds your own straight ribs instead of a grid: `lines`, each
`[x0, z0, x1, z1]` (mm behind the front spar, mm from the root), plus full-depth discs in
`pillar_discs`, each `[x, z, radius]`, and the usual `pillar_bands`. The grid fields and
`pillar_lines` are not used then (they stay in the file, so switching back to a grid finds them).
A rib may run at most 80° from the span and must be at least 1 mm long; loading a spec checks this.
Ribs can end anywhere, cross anything and run into the adjoining sections (they are only cut in the
ribbed zones), and every layer stays one outline: the camber split keeps the upper and lower cuts
apart, as for the grids.

In the window you draw them in the planform. The row above it picks what the mouse does:

| tool | |
| --- | --- |
| Section | click to move the section (as before) |
| Move | drag a rib, or one of its ends (ends snap onto other ribs' ends), a disc, or the edge of a band; Delete removes the rib picked last |
| Rib | drag to draw a rib |
| Disc | click to add a full-depth disc, sized by Node disc radius |
| Band | drag across the chord to add a full-depth band |
| Erase | click a rib, disc or band to delete it (right-click does this with any tool) |

The first edit on a grid switches the pattern to Freehand and copies the grid in as lines, and its
node discs as discs, so you start from any preset or edited grid. Picking a preset under "Start
from" while on Freehand replaces the ribs with a copy of that preset. A rib dragged past 80° is held
there, with a note in the status line.

#### Imported rib designs

`pattern: imported` builds a rib design drawn in another program. On the Ribs tab, Import DXF or
SVG... reads the file (a DXF saved as ASCII text, from any CAD program, or an SVG, e.g. from
Inkscape). Draw it as the planform shows the wing: root on the left, leading edge at the top, in mm.
Lines, polylines, arcs, splines, ellipses and paths become ribs (curves as runs of short straight
pieces); circles become full-depth discs. Text, blocks and the like are skipped, and the status line
names them.

The design keeps its own shape in the spec (`drawing_lines`, `drawing_discs`, in the drawing's mm
with y running down from its top edge, and `drawing_file` as a note), so the spec needs no other
file. Three fields place it: `drawing_scale` (1 = as drawn), `drawing_x` (its top edge sits this far
behind the front spar) and `drawing_z` (its left edge sits this far from the root). An import starts
at 1:1 with its top left corner on the root's leading edge, or scaled to the span when it is less
than half or more than twice as long; Fit to span scales it to run root to tip. The planform and
section previews show it as you type. With the Move tool, drag the design in the planform to move all of it around
the wing; the two placement fields follow (Ctrl+Z undoes).

Pieces more than 80° from the span run along the chord, where vase mode can't print ribs: they are
left out, and the Ribs tab and the build log say how many. Everything outside the wing is cut off
as for any pattern. Editing ribs in the planform with the other tools switches to Freehand,
starting from a copy of the design as it sits on the wing.

Undo (the button, Edit > Undo or Ctrl+Z) steps back through every edit in the window: a field
(one step per burst of typing), a tick box or choice, a rib edit, a dragged spar hole. It reaches
back 100 edits, also past a save. Redo is Ctrl+Y (or Ctrl+Shift+Z).

### Ailerons

Set `aileron.enabled: true` (or tick Ailerons under Build in the window) and give `start` (mm from
the root), `span`, and the aileron chord at each end, `chord_start` and `chord_end`, measured from the
hinge line to the trailing edge. `hinge_line` sets how the hinge line runs: `chords` (default)
through both chords, `te` parallel to the trailing edge (`chord_start` all along), or `square`
straight along the span, perpendicular to the chord direction (set by `chord_start` at the inboard
end). The shape follows the MK3 aileron and middle part STLs:

* The aileron is the wing section behind a straight hinge line, plus a semicircular nose centred
  mid-thickness on the hinge line (radius half the thickness there).
* The wing keeps a cove around the nose, `gap` (2 mm) wider all round, and the cut-out runs
  `end_gap` (5 mm) past each end of the aileron. Ribs keep a rib height clear of the cove.
* A straight axle hole (`axle` 3 mm + `print_thickness` 1 mm = 4 mm) runs through the nose with one slit up to the skin,
  like a spar hole, and on `socket` mm (30) into the wing past each end of the cut-out.
* The aileron is split at the wing's cuts into parts `<name>_aileron1`, `_aileron2`..., with the
  same sleeve and plug as the wing pieces.

Every aileron part and every cut wing piece goes through the layer check. Where the cut-out ends
inside a wing piece the trailing edge comes back at full chord in one layer, so the build log says to
print that piece tip end down. STEP builds still write the wing pieces (with the cut-out) and skip
the aileron parts.

### Servo pocket

Set `servo.enabled: true` (or tick Servo pocket on the Aileron tab) to cut a pocket for the aileron
servo. It follows the MK3 middle part: a straight pocket along the span in the full-chord wing past
one `end` of the aileron cut-out (`outboard` on MK3, or `inboard`), open at the cut-out face so the
servo's shaft points at the aileron. Its section is a `width` x `height` box square to the chord line
with a `cable_width` x `cable_height` cable notch centred on its front (hinge side) edge, placed from
the axle: the front edge `axle_gap` behind the axle centre, the top edge `axle_drop` below it. It
runs `depth` mm into the wing. The MK3 defaults (an EMAX ES08MA II) are 24 x 13 mm, 25 mm deep, a
4 x 3.9 mm notch, 4 mm behind and 0.2 mm below the axle.

As with a spar hole, ribs stop 0.05 mm short of the pocket and one thin slit runs from the middle of
its top edge up through the skin. No rib crosses the gap between the axle hole and the pocket (that
would give the pocket a second way out to the skin), and the camber split runs level through the
pocket so full-depth ribs end on it from above and below. The spec is refused, with the reason, when
the pocket would break through the skin or come within 0.5 mm of it, run into the axle hole or the
wing ahead of the cove, or not fit inside one piece clear of its adjoining sections. Thin wings may
only have room at the inboard end, or for a smaller servo.

### Tail parts

`examples/tailplane.yaml` and `examples/fin.yaml` are starting points for a tail: a symmetric
NACA 0010, a 6 mm spar rod, no rear spar, and the elevator or rudder built as an aileron that starts
at the root (`aileron.start: 0`), so its parts are named `aileron1`... The tailplane builds both
halves (`pieces.sides: both`); join the elevator halves across the fuselage. The fin is one half.
Where a control surface is thinner than two rib heights, its ribs run in to a sliver at the
thickest point instead of the rib height.

### End caps

Set `caps.enabled: true` (or tick End caps under Build in the window) to build the two caps of MK3
(parts 06 and 07) as well. Both are an end plate the size of the part's end plus `clearance` and
`wall` all round, and a rim `depth` mm long that slides over the part's end, `clearance` clear of it.
The MK3 defaults: 1 mm clearance, 1 mm wall, 4 mm rim.

* `<name>_wing_cap` (piece `WC`) goes on the wing tip: a `wing_plate` (2 mm) plate with a
  `screw_hole` (4 mm) on the spar centre, for the screw into the insert in the spar's end.
* `<name>_aileron_cap` (piece `AC`, only with an aileron) goes on the aileron's end at the servo
  (inboard without a servo pocket, as on MK3): an `aileron_plate` (1 mm) plate with the axle hole
  through it, and a horn for the push rod under its lower edge, its tip `horn_from_te` (17.4 mm)
  ahead of the trailing edge, `horn_depth` (8 mm) deep, `horn_width` (12.5 mm) wide at the cap,
  a `horn_tip` (2.1 mm) round tip and `horn_thickness` (2 mm) along the span.

The caps are built in their own frame, plate on the bed and rim up, X and Y as in the wing's section
at that end. They print solid in an ordinary slicer (the wing cap on the tip in plain PLA), so they skip the
vase layer check: the build, and `wingcad check` on a `*_cap` file, check that each is one closed
solid instead. STEP builds write them too.

Older specs still open: `lattice` loads as `truss`, `squares` as `diamond` (`square_pitch` was the
diamond's width, so it becomes half that as the column spacing) and `mk3` as the Wide diamond preset.
Saving writes the new names.

## The window

The Start menu shortcut, `wingcad-gui` or `wingcad gui spec.yaml` opens every spec field in tabs (Wing, Spar, Ribs,
Aileron, End caps, Pieces, Advanced). On the Ribs tab, pick a pattern, start from a preset and edit any of its
values: angle, column spacing, node column, full-depth bands and nodes, rib height, or draw your own
ribs in the planform (see Freehand ribs). The preview redraws as you type, worked out in the
background so the window never waits for it: the planform shows every rib, the full-depth zones, cuts
and adjoining sections, and the section below it shows the slits at one span station (type the position
in mm next to the slider, drag the slider or click the planform). The section view keeps one frame for
the whole wing, so sections along the span compare at the same scale. The Spar tab shows how much room the straight spar has (see Room for the spar), and
the window won't build while a hole comes closer to the skin than `spar.min_wall`.
"Save spec" (Ctrl+S) writes the YAML only. "Save and build" (F5) also builds the pieces into a
build folder, `<output folder>/<build name>` (blank output folder: `out` next to the spec; blank
build name: the spec name). The folder gets a copy of the spec and its airfoil files beside the
STL and STEP files, so each build keeps a record of what it was made from; building into a folder
that already holds a build asks before replacing its files. The build runs in the background, so the window
stays usable; the Output tick boxes pick any mix of STL, STEP and (only where SolidWorks is installed)
SLDPRT, and the Ailerons box next to it
cuts the ailerons out and builds them too (sizes on the Aileron tab; the first tick fills in a
starting aileron). While it runs, the strip along the
bottom shows the piece and step it is on (building STL, layer check, then for STEP: shaping the
cutters, cutting ribs and slits, writing the file), a progress bar, the time so far and a rough time
left; the window title shows the percentage, so it is visible on the taskbar. A table under the
Build box fills in per piece: STL time, layer check pass or FAIL, STEP time and any slit bits the
STEP could not cut. When the build ends the window beeps (and on Windows flashes its taskbar
button if it is in the background). Stop cancels the build.

Theme picks Light, Dark or "Same as Windows" (the default, which follows the Windows app colour
setting and switches when it changes). Dark mode covers the menu bar (drawn by the window itself,
since the Windows one cannot change colour), the forms, the log, the previews and, on Windows 10 and
11, the title bar. Alt plus a menu's first letter opens it.

The window remembers the last specs (File > Open recent), the Output choice, the theme and its size, in
`%APPDATA%\wingcad` (`~/.config/wingcad` on Linux), never in the code folder.

Needs tkinter, which the python.org installers include, and matplotlib (`pip install -e ".[gui]"`).

## Checking results

* `wingcad build` runs the layer check on every piece: it reads back the STL it just wrote, slices
  at 0.2 mm and fails if any layer has more than one outline or a hole bigger than 0.5 mm². It checks
  the file rather than the exact part because an STL stores its corners less precisely, which can
  matter where slits meet. `wingcad check part.stl` runs the same check on an STL.
* `wingcad check part.step` runs the same check on a STEP file by cutting the exact geometry at
  every layer, on every CPU core (`--jobs` to choose, at most 8 by default; each holds a copy of the
  part): an MK3 piece takes about 6 min on 4 cores. `--every 2` checks every 2nd layer only.
  `--fast` checks a mesh of the STEP made to within 0.01 mm instead: the same layers in seconds (pull
  requests use it in CI; the exact check runs on every merge).
* `wingcad compare part.step part.stl` compares the section area of a STEP piece and its STL at 60
  heights (within 0.5%): a cut that went wrong in OpenCascade shows there in a minute (`--fast`: seconds).
* `tools/preview.py part.stl preview.png` draws a few layers and a planform map of the slits.
* `tools/compare_reference.py` compares a generated piece's skin with a reference STL.
* `wingcad build spec.yaml --sldprt` (Windows with SolidWorks, `pip install -e ".[solidworks]"`; the
  installers include it) also builds each wing piece as a native SolidWorks part with a feature tree,
  following the guide's recipe (`wingcad/backends/solidworks.py`), and saves `<piece>.SLDPRT` next to
  the STL (for each half `pieces.sides` asks for, named as the STLs); the last piece stays open in SolidWorks. Every piece starts from `<wing>_base.SLDPRT`, the
  wing base part saved next to them that holds all the lofts (linked: keep it with the pieces). It
  starts SolidWorks if it isn't open, and more sessions to build the pieces at the same time (see above).
  MK3 took about 4 min one piece after another: the base part, then under a minute a piece. Aileron parts and end caps are skipped, and pieces after the first sit at their place along
  the span. `tools/sw_build.py examples/mk3_right.yaml --piece 1 --out out/sw` builds one piece the same
  way and also saves SolidWorks' STEP and STL exports of it. That STEP export has loose trailing-edge
  edges that `wingcad check` can't slice; check its STL instead.
* `tools/fuzz.py --count 40 --seed 7` builds random wings (airfoils, chords, taper, incidence, panel
  breaks, rib presets, spar sizes, ailerons) to STL and layer-checks them; failing specs are kept for a rerun.
* GitHub Actions (`.github/workflows/ci.yml`) runs in three tiers:
  * every PR and push to main: `pytest`, then `mk3_right` and four variants (aileron with end caps,
    servo pocket, freehand ribs, honeycomb) built to STL with `wingcad check` on every file;
  * PRs that change the geometry, the STEP backend, the checks or the pinned versions, and every
    push to main: `ci/step_test.yaml` (two short pieces with a plug, sleeve, rear spar end, pillars,
    a panel break, aileron cut-out and servo pocket) to STL and STEP, the STEP layer-checked and compared with the
    STL; a build that left slit bits out fails;
  * nightly when main changed: `tools/fuzz.py` on 4 runners; Sundays also every MK3 piece to STEP
    on its own runner with the full check. Any tier runs by hand: Actions > CI > Run workflow.
  A failed job keeps its build outputs for 3 days under the run's Artifacts (passing runs keep none, to save
  artifact storage); Actions > Clean up artifacts deletes every stored artifact at once.
* CI and both installers install the versions in `ci/constraints.txt`. A new OpenCascade can change
  how booleans behave (8.0 broke the old one-boolean STEP cut), so upgrade them in a PR of their own.

## Status

* MK3 base part: generated skin matches the SolidWorks export to a median of 0.06-0.10 mm.
* STL: a 300-400 mm piece builds in about 6 s and passes the layer check.
* STEP: built the way the guide builds the part in SolidWorks: each rib zone's ribs are one extruded
  body, combined with the wing and cut to rib height as a whole, then subtracted with the holes in two
  booleans. An MK3 piece takes 2-3 min on a 4-core machine. A cutting failure falls back to batches
  and names any slit bits it had to skip.

* Ailerons (guide 1.6) go to STL and STEP, like the wing pieces and end caps. SolidWorks
  (`--sldprt`) builds only the wing pieces.

## Licence

wingcad is MIT licensed (see [LICENSE](LICENSE)): free to use, change and share, including commercially,
as long as the copyright notice stays with it. The parts you build with it are yours.

The installers bundle other open-source software under its own licences, listed in full in
`THIRD-PARTY-NOTICES.txt` in the install folder (written by `installer/notices.py`). Two of them are
LGPL-2.1: GEOS (inside shapely) and, in the full installer, OpenCascade.

The library airfoils come from the UIUC Airfoil Coordinates Database, and the MK3 example and airfoil
from the DroneTeam's MK3 wing, published with their permission: see `wingcad/airfoils/SOURCES.txt`.

## Credits

wingcad and the vase-mode wing design method it follows are by Ali Kishk.
