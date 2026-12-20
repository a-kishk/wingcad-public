# Changelog

What changed in each wingcad release. Numbers like (#47) are the pull requests.

## 0.3.0 (2026-12-19)

### New

* **Root dihedral.** `root_dihedral` cuts each root face at half the angle between the two halves. (#48)
* **Part viewer** with the layers that fail the vase-mode check marked, and a slider through the layers. (#48, #60)
* **Spar holes you can drag** in the preview (snapping), as well as typing their position. (#47)
* **Printer checks**, off by default. Tick "Check against my printer" on the Pieces tab to set the print
  height and bed size: wingcad then fits the piece cuts to the print height and warns when a part's footprint
  doesn't fit the bed (`pieces.max_print_height`, `pieces.bed_x`, `pieces.bed_y`). (#47, #50, #71)
* **Parts list** (`<name>_parts.txt`) in every build folder: what to print, buy and cut. (#50)
* **Import a rib design** from a DXF or SVG file (rib pattern "imported", with scale and place fields), and
  drag it around the wing in the planform. (#58, #59)
* **Tailplane and fin examples** (`examples/tailplane.yaml`, `examples/fin.yaml`). (#49)
* **Undo for every field** in the window. (#51)
* **STEP for the aileron parts.** (#51)
* **SolidWorks parts (`--sldprt`)**: right-half parts to match the STL and STEP, the base part found with a relative `--out`, several
  SolidWorks sessions at once, unchanged parts kept between builds, and a failed piece built once more. (#51,
  #52, #56, #61, #64)
* **The Wing Design Guide** ships as `docs/wing-design-guide.pdf`; every guide reference in the app now
  points to its steps 1.1 to 1.8. (#69)

### Faster

* Unchanged parts are kept between builds instead of built again (`--rebuild` builds everything). (#47)
* STL parts and STEP parts built in parallel worker processes (`--jobs`). (#55)
* Faster outline resampling, preview (about 0.35 s after an edit) and STL build (MK3: 8.7 s to 5.6 s). (#51, #60)
* SolidWorks builds: base part kept on rib edits, view animation off while building, slivers found by
  bounding box (MK3 on a laptop: about 536 s to 246 s). (#61, #62, #63)
* STEP no longer needs build123d (OpenCascade only), and `wingcad check --fast` checks a fine mesh of a STEP
  file instead of the exact solid. (#54)
* Smaller installers: the full (STEP) installer is now about 83 MB. (#54, #55)

### Changed

* Flaps are gone: ailerons only. Old `flap:` keys in a spec are dropped when it's loaded. (#57)
* Airfoil picker shows names only. (#66)
* Shorter, plainer window text and tooltips. (#70)
* Linux and macOS install steps in the README, and a clear message when tkinter or matplotlib is missing
  for the window. (#65)
* Author credited as Ali Kishk in the package, README, About box and installer. (#67, #68)

### Fixed

* The preview showed a blank wing when a rib zone ran to the trailing edge. (#45)
* SolidWorks build couldn't find its base part when `--out` was a relative path. (#52)

### Licence

* MIT licence, third-party notices in the installers, and airfoil credits. (#44)

## 0.2.0 (2026-10-31)

First numbered release: STL and STEP export of a vase-mode wing from a YAML spec, the window (GUI), rib
patterns, ailerons with servo pocket and end caps, the airfoil library, XFLR5 import, multi-panel wings and
the Windows installers.
