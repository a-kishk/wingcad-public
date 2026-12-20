"""Writes THIRD-PARTY-NOTICES.txt for an installer: every package installed in the Python that runs this
script (the installer's private copy), with its licence name and the full text of each licence file its
wheel carries, plus Python's own licence (which covers Tcl/Tk and the other libraries Python bundles).

OpenCascade (inside cadquery-ocp, full installer only) is LGPL-2.1 with the Open CASCADE exception; its wheel
doesn't carry the licence text, so it comes from installer/licenses. GEOS (inside shapely) is LGPL-2.1 too;
shapely's wheel carries its notice (LICENSE_GEOS). Both are separate DLLs in the install folder, which a user
can replace with their own build, as the LGPL asks.

    python installer/notices.py <output file>
"""
from __future__ import annotations

import sys
from importlib.metadata import distributions
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULE = "=" * 78
SOURCES = {  # where the LGPL libraries' source is (the LGPL asks for a pointer to it)
    "shapely": "GEOS (LGPL-2.1), bundled in shapely: source at https://libgeos.org and https://github.com/libgeos/geos",
    "cadquery-ocp": "OpenCascade Technology (LGPL-2.1 with the Open CASCADE exception), bundled in cadquery-ocp: "
                    "source at https://github.com/Open-Cascade-SAS/OCCT",
}


def licence_name(meta) -> str:
    expression = meta.get("License-Expression")
    if expression:
        return expression
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    text = (meta.get("License") or "").strip()
    return text.splitlines()[0][:80] if text else "see the licence text below"


def licence_files(dist) -> list:
    keys = ("licen", "copying", "notice", "authors")
    return sorted({f for f in dist.files or [] if any(k in f.name.lower() for k in keys)
                   and ".dist-info" in str(f) and not f.name.endswith((".py", ".pyc"))}, key=str)


def notices() -> str:
    dists = sorted((d for d in distributions() if d.metadata["Name"].lower() != "wingcad"),
                   key=lambda d: d.metadata["Name"].lower())
    names = {d.metadata["Name"].lower().replace("_", "-") for d in dists}
    out = ["wingcad bundles the software below. wingcad itself is MIT licensed (see LICENSE.txt). Each of these",
           "is used under its own licence, given in full after the list.", ""]
    for d in dists:
        out.append(f"  {d.metadata['Name']} {d.version}: {licence_name(d.metadata)}")
    out.append(f"  Python {sys.version.split()[0]}: PSF License (with the licences of the libraries it bundles, "
               "such as Tcl/Tk)")
    lgpl = [text for key, text in SOURCES.items() if any(n.startswith(key) for n in names)]
    if lgpl:
        out += ["", "LGPL libraries (their full licence text is at the end of this file):"]
        out += [f"  {text}" for text in lgpl]
    for d in dists:
        out += ["", RULE, f"{d.metadata['Name']} {d.version}", RULE]
        files = licence_files(d)
        if not files:
            out.append(f"Licence: {licence_name(d.metadata)} (the package carries no licence file)")
        for f in files:
            try:
                out += [f"--- {f.name} ---", Path(d.locate_file(f)).read_text(encoding="utf-8", errors="replace").rstrip()]
            except OSError:
                pass
    python_licence = Path(sys.base_prefix) / "LICENSE.txt"
    if python_licence.is_file():
        out += ["", RULE, f"Python {sys.version.split()[0]}", RULE,
                python_licence.read_text(encoding="utf-8", errors="replace").rstrip()]
    if lgpl:
        out += ["", RULE, "GNU Lesser General Public License, version 2.1 (GEOS, OpenCascade)", RULE,
                (HERE / "licenses" / "LGPL-2.1.txt").read_text(encoding="utf-8").rstrip()]
    if any(n.startswith("cadquery-ocp") for n in names):
        out += ["", RULE, "Open CASCADE exception to the LGPL 2.1", RULE,
                (HERE / "licenses" / "OCCT_LGPL_EXCEPTION.txt").read_text(encoding="utf-8").rstrip()]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(notices(), encoding="utf-8")
    print(f"wrote {sys.argv[1]}")
