"""Command line: `wingcad build spec.yaml`, `wingcad check part.stl` (or part.step), `wingcad compare part.step part.stl`,
`wingcad import-xflr5 wing.xml`, `wingcad gui` and `wingcad shortcut`."""
from __future__ import annotations

import argparse
import contextlib
import multiprocessing
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

from . import SOLIDWORKS_MISSING, STEP_MISSING, solidworks_available, step_available, system_line, version_line
from .caps import CAPS, cap_notes, cap_parts
from .check import check_file, check_solid, check_step, check_step_fast, compare_step_stl
from .cuts import fit_cuts
from .geometry import Aileron, Wing, aileron_layout, layout
from .fit import Footprint, bed_fit, footprint
from .parts_list import parts_list
from .progress import PREFIX, Reporter
from .recipe import piece_recipe
from .reuse import Built, fingerprint
from .room import spar_room
from .rib_import import imported_note
from .spec import dump_spec, load_spec, printer_set


def _overhang(wing: Wing, p) -> str:
    """Where the aileron cut-out ends inside a wing piece the full chord comes back in one layer: fine
    printed one way up, an overhang the other."""
    notes = []
    for s in wing.surfaces:
        inside = [z for z in s.notch_span() if p.z0 + 1e-6 < z < p.z1 - 1e-6]
        if len(inside) == 2:
            notes.append(f"the {s.kind} cut-out starts and ends inside this piece ({inside[0]:.0f} and "
                         f"{inside[1]:.0f} mm), so the trailing edge overhangs at one end whichever way up it prints")
        elif inside and inside[0] == s.notch_span()[1]:
            notes.append(f"the {s.kind} cut-out ends inside this piece at {inside[0]:.0f} mm: print it tip end down")
    return "; ".join(notes)


class BuildLog:
    """Copies everything a build prints into build.log in its build folder (the window's progress lines left
    out), so the folder records how it was built and can be sent along with a bug report."""
    NAME = "build.log"

    def __init__(self, folder: Path, argv: list[str]):
        self.file = open(folder / self.NAME, "w", encoding="utf-8")
        self.stdout, self.part, self.argv = sys.stdout, "", argv

    def __enter__(self):
        argv = [a for a in self.argv if a != "--progress"]
        self.file.write(f"{version_line()}\n{system_line()}\n{time.strftime('%Y-%m-%d %H:%M:%S')}  "
                        f"> wingcad {' '.join(argv)}\n\n")
        sys.stdout = self
        return self

    def write(self, text: str) -> int:
        self.stdout.write(text)
        *lines, self.part = (self.part + text).split("\n")
        for line in lines:
            if not line.startswith(PREFIX):
                self.file.write(line + "\n")
        return len(text)

    def flush(self):
        self.stdout.flush()
        self.file.flush()

    def __getattr__(self, name):  # encoding, isatty, fileno...: the real stdout's
        return getattr(self.stdout, name)

    def __exit__(self, exc, value, tb):
        sys.stdout = self.stdout
        if self.part and not self.part.startswith(PREFIX):
            self.file.write(self.part + "\n")
        if exc is not None and not issubclass(exc, (KeyboardInterrupt, SystemExit)):
            import traceback
            self.file.write("".join(traceback.format_exception(exc, value, tb)))
        self.file.close()
        return False


def cmd_build(args) -> int:
    try:  # what the spec asks for is checked here: a message to act on, not a traceback
        spec = load_spec(args.spec)
        wing = Wing(spec)
        # the spar is straight: refuse a wing that leaves it too little wall before building anything
        room = spar_room(wing)
    except FileNotFoundError as exc:  # the spec, or an airfoil it names
        print(f"error: {exc}")
        return 2
    except ValueError as exc:  # SpecError, and what the geometry finds (aileron, servo pocket)
        print(f"error: {args.spec}: {exc}")
        return 2
    if not room.ok:
        print(f"error: {room.describe(spec)} Change the wing, or lower spar.min_wall if you mean it.")
        return 2
    out = Path(args.out or Path("out") / spec.name)
    # wing pieces are numbered 1, 2, ...; aileron parts A1, A2, ...; end caps WC (wing) and AC (aileron)
    parts = [(p.index + 1, wing, p) for p in layout(spec)]
    for s in wing.surfaces:
        shape = Aileron(wing, s)
        parts += [(f"A{p.index + 1}", shape, p) for p in aileron_layout(spec)]
    caps = cap_parts(wing)
    parts += [(n, "cap", recipe) for n, recipe in caps]
    names = [n for n, _, _ in parts]
    wanted = {int(i) if i.isdigit() else i.upper() for i in args.piece} if args.piece else None
    if wanted and not wanted <= set(names):
        bad = ", ".join(map(str, sorted(wanted - set(names), key=str)))
        print(f"error: {spec.name} has pieces {', '.join(map(str, names))}, not {bad}")
        return 2
    parts = [x for x in parts if not wanted or x[0] in wanted]
    args.step = args.step or args.step_only  # --step-only is --step --no-stl
    args.no_stl = args.no_stl or args.step_only
    if args.no_stl and not (args.step or args.sldprt):
        print("error: nothing to write: --no-stl needs --step or --sldprt")
        return 2
    if args.step and not step_available():
        print(f"error: {STEP_MISSING}")
        return 2
    if args.sldprt and not solidworks_available():
        print(f"error: {SOLIDWORKS_MISSING}")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    with BuildLog(out, getattr(args, "argv", sys.argv[1:])):
        print(room.describe(spec))
        if spec.ribs.pattern == "imported":
            print(f"NOTE: {imported_note(spec.ribs)}")
        if any(shape == "cap" for _, shape, _ in parts):
            for note in cap_notes(wing):
                print(f"NOTE: {note}")
        return _write(args, spec, wing, out, parts)


def _write(args, spec, wing: Wing, out: Path, parts: list) -> int:
    """Every part's files, in rounds: all STLs (with their layer checks), then STEP, then SolidWorks."""
    report = Reporter(args.progress)
    report("start", pieces=[n for n, _, _ in parts], step=args.step, sldprt=args.sldprt, stl=not args.no_stl,
           check=not (args.no_stl or args.no_check))
    failed = False
    written: set[Path] = set()  # this build's STL and STEP files: older ones of the same parts are removed
    built = Built(out, not args.rebuild)  # parts unchanged since the last build here are kept
    told = set()  # parts whose heading is printed: the STL, STEP and SolidWorks rounds each go through every part
    measured = {}  # part -> its footprint on the bed (from the STL round)

    def heading(n, shape, p):
        if n in told:
            print(f"{CAPS[n]}:" if shape == "cap" else f"{_what(n, shape)}:")
            return
        told.add(n)
        if shape == "cap":
            print(f"{CAPS[n]}: {p.z1 - p.z0:g} mm tall, plate down")
            return
        height = p.z1 - p.z0
        limit = spec.pieces.max_print_height
        print(f"{_what(n, shape)}: span {p.z0:.0f}-{p.z1:.0f} mm ({height:.0f} mm tall)")
        if limit and height > limit:
            print(f"  WARNING: taller than max_print_height {limit:.0f} mm{_fitting(spec, limit)}")
        if shape is wing and _overhang(wing, p):
            print(f"  NOTE: {_overhang(wing, p)}")
        if shape is wing and p.index == 0 and spec.root_dihedral:
            print(f"  NOTE: written tip end down: its root face, cut at {spec.root_dihedral / 2:g} deg for the "
                  f"{spec.root_dihedral:g} deg root dihedral, is the top (no ribs in its last "
                  f"{wing.root_wedge():.1f} mm). Join the two spars with a joiner bent to {spec.root_dihedral:g} deg")

    if not args.no_stl:
        # every part's STL and layer check at once, a worker process each; the log keeps the part order
        recipes = [p if shape == "cap" else piece_recipe(shape, p) for n, shape, p in parts]
        jobs = [(r, spec.resolution.section_points, _outputs(spec, r.name, out, "stl"), not args.no_check,
                 args.layer_height, shape == "cap") for (n, shape, _), r in zip(parts, recipes)]
        keys = [fingerprint("stl", r, pts, [(f.name, m) for f, m in files], *rest) for r, pts, files, *rest in jobs]
        kept = [built.kept([f for f, _ in job[2]], key) for job, key in zip(jobs, keys)]
        results = _run_jobs(_stl_job, [job for job, k in zip(jobs, kept) if k is None], args.jobs)
        for (n, shape, p), job, key, old in zip(parts, jobs, keys, kept):
            heading(n, shape, p)
            report("stage", piece=n, stage="stl")
            if old is None:
                files, seconds, triangles, check, fp = next(results)
                built.store(files, key, [triangles, check, asdict(fp)])
                took = f"{seconds:.1f} s"
            else:
                (triangles, check, fp), files, seconds = old, [str(f) for f, _ in job[2]], 0.0
                fp = Footprint(**fp)
                took = "unchanged since the last build, kept"
            measured[n] = fp
            written.update(map(Path, files))
            for path in files:
                print(f"  STL  {path}  ({took}, {triangles} triangles)")
                report("file", piece=n, kind="stl", path=path, seconds=round(seconds, 1), kept=old is not None)
            if check:
                ok, summary, problems = check
                report("stage", piece=n, stage="check")
                print("  " + summary.replace("\n", "\n  ") + (" (both halves: mirror images)" if len(files) > 1 else ""))
                report("check", piece=n, ok=ok, problems=problems)
                failed |= not ok
            pp = spec.pieces
            if not printer_set(pp):  # no printer given: no fit check
                continue
            fits, how = bed_fit(fp, pp.bed_x, pp.bed_y, pp.max_print_height)
            if not fits and fp.height <= (pp.max_print_height or fp.height):  # a tall piece is warned about above
                print(f"  WARNING: does not fit the printer: {how} (pieces.bed_x, bed_y)")
            elif how.startswith("turned"):
                print(f"  NOTE: fits the {pp.bed_x:g} x {pp.bed_y:g} mm bed {how} ({fp.text()} as written)")
            report("fit", piece=n, ok=fits, how=how)
        _clear_stale(out, spec, "stl", written, args, built)
    if args.step:
        # every part's STEP at once where the machine has the cores and memory for it (step_workers), each in
        # its own process; the log and the progress lines keep the part order
        plan = []
        for n, shape, p in parts:
            if shape is wing:
                recipe = piece_recipe(wing, p, smooth=True)
            else:
                recipe = piece_recipe(shape, p, smooth=True) if isinstance(shape, Aileron) else p
            files = _outputs(spec, recipe.name, out, "step")
            key = fingerprint("step", recipe, spec.resolution, [(f.name, m) for f, m in files])
            plan.append((n, shape, p, recipe, files, key, built.kept([f for f, _ in files], key)))
        todo = [(n, recipe, next((f for f, m in files if not m), None), next((f for f, m in files if m), None),
                 spec.resolution.section_points, args.verbose)
                for n, _, _, recipe, files, _, old in plan if old is None]
        results = _run_step_jobs(todo, step_workers(args.jobs, len(todo)), report)
        for n, shape, p, recipe, files, key, old in plan:
            heading(n, shape, p)
            if old is None:
                missing, seconds = next(results)
                built.store([f for f, _ in files], key, missing)
                took, kept = f"{seconds:.1f} s", False
            else:
                missing, seconds, took, kept = old, 0.0, "unchanged since the last build, kept", True
            written.update(path for path, _ in files)
            for path, _ in files:
                print(f"  STEP {path}  ({took})")
                report("file", piece=n, kind="step", path=str(path), seconds=round(seconds, 1), missing=missing,
                       kept=kept)
        _clear_stale(out, spec, "step", written, args, built)
    if args.sldprt:
        failed |= _sldprt_round(wing, out, parts, args, report, built, heading)
    _write_parts_list(wing, out, [(CAPS[n] if shape == "cap" else _what(n, shape), measured.get(n))
                                  for n, shape, _ in parts])
    return 1 if failed else 0


def _write_parts_list(wing: Wing, out: Path, printed: list) -> None:
    """The parts list, into the build folder and at the end of the log."""
    text = parts_list(wing, printed)
    path = out / f"{wing.spec.name}_parts.txt"
    try:
        path.write_text(text, encoding="utf-8")
        where = f" (also in {path})"
    except OSError as exc:
        where = f" (could not write {path.name}: {exc.strerror})"
    print(f"\n{text.splitlines()[0]}{where}")
    print("\n".join(text.splitlines()[1:]))


def _clear_stale(out: Path, spec, ext: str, written: set, args, built: Built) -> None:
    """After a whole build (no --piece), remove the part files of this wing an earlier build left that this
    one didn't write (fewer pieces, the ailerons or caps turned off, the other wing half), so the folder
    holds only parts of the wing as it is now. Other kinds of file stay (an STL build keeps the STEP files)."""
    if args.piece:
        return
    part = re.compile(re.escape(spec.name) + r"(_left)?_(piece\d+|aileron\d+|wing_cap|aileron_cap)\." + ext + "$",
                      re.IGNORECASE)
    keep = {p.resolve() for p in written}
    for f in sorted(out.iterdir()):
        if f.is_file() and part.match(f.name) and f.resolve() not in keep:
            try:
                f.unlink()
                built.forget(f.name)
                print(f"removed {f.name}: from an earlier build, not part of this wing now")
            except OSError as exc:  # open in a slicer or CAD
                print(f"WARNING: {f.name} is from an earlier build and not part of this wing now, but could not "
                      f"be removed ({exc.strerror})")


def _fitting(spec, limit: float) -> str:
    """The cuts that would fit the printer, for the warning."""
    try:
        cuts = fit_cuts(spec, limit)
    except ValueError:
        return ""
    return f": pieces.cuts {[round(c, 1) for c in cuts]} would fit (the window's Fit cuts button sets them)"


def _what(n, shape) -> str:
    return f"{shape.part} part {n[1:]}" if isinstance(shape, Aileron) else f"piece {n}"


def _outputs(spec, name: str, out: Path, ext: str) -> list[tuple[Path, bool]]:
    """(file, mirrored) for each wing half `pieces.sides` asks for. The parts are built with X towards the TE, Y up
    and Z along the span, which makes them left halves: the right half is their mirror image. Its files keep the
    plain names; the left half's get "_left" after the spec name."""
    files = []
    if spec.pieces.sides in ("right", "both"):
        files.append((out / f"{name}.{ext}", True))
    if spec.pieces.sides in ("left", "both"):
        files.append((out / f"{spec.name}_left{name[len(spec.name):]}.{ext}", False))
    return files


def _stl_job(recipe, points: int, files, check: bool, layer_height: float, solid: bool):
    """One part's STL files and layer check (run in a worker process): the files written, seconds, triangles,
    (ok, summary, problems) or None without a check, and its footprint on the bed. The check reads the first file as written, not the exact
    part: its float32 corners can differ. A mirror image checks the same, so the other half isn't read again.
    End caps print solid: they're checked as one closed solid instead."""
    from .backends import mesh
    t0 = time.time()
    part = mesh.build(recipe, points)
    for path, mirror in files:
        mesh.export_stl(mesh.mirrored(part) if mirror else part, path)
    seconds = time.time() - t0
    result = None
    if check:
        r = check_solid(files[0][0]) if solid else check_file(files[0][0], layer_height)
        result = (r.ok, r.summary(), (0 if r.ok else 1) if solid else len(r.problems))
    return [str(f) for f, _ in files], seconds, part.num_tri(), result, footprint(part)


def _run_jobs(fn, jobs: list, workers: int = 0):
    """fn(*job) for every job, yielded in job order: in worker processes (`workers`, 0 = one per core, at most
    4: each holds a whole part in memory) when there is more than one job, else right here."""
    workers = min(workers or min(os.cpu_count() or 1, 4), len(jobs))
    if workers <= 1:
        for job in jobs:
            yield fn(*job)
        return
    # spawn, as on Windows, everywhere: forking a process that runs threads (the window's tests) can hang
    with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn"), initializer=_init_worker) as pool:
        futures = [pool.submit(fn, *job) for job in jobs]
        try:
            for f in futures:
                yield f.result()
        finally:
            for f in futures:
                f.cancel()


STEP_PIECE_MEMORY = 2 * 2**30  # bytes, kept free for each STEP part built at once (an MK3 piece peaks at about 1.1 GB)


def free_memory() -> int | None:
    """Bytes of memory free for new work on this machine, or None where it can't be told."""
    try:
        if sys.platform == "win32":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("available", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                            ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                            ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
            status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
            return status.available if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError):
        pass
    try:  # macOS and other Unix: half the physical memory, a fair guess at what is free
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 2
    except (OSError, ValueError, AttributeError):
        return None


def step_workers(requested: int, jobs: int) -> int:
    """How many STEP parts to build at once. OpenCascade's booleans keep two to three cores busy for one part,
    so one part per two cores, and only as many as the free memory holds; `requested` (--jobs) overrides."""
    if jobs <= 1:
        return max(jobs, 0)
    if requested:
        return min(requested, jobs)
    n = max(1, (os.cpu_count() or 1) // 2)
    mem = free_memory()
    if mem is not None:
        n = min(n, max(1, mem // STEP_PIECE_MEMORY))
    return min(n, jobs)


_EVENTS = None  # in a worker process: the queue its progress lines go to
_SESSION = None  # in a SolidWorks worker process: (process id, main session?) of the SolidWorks it builds in
_KEPT = None  # in the main SolidWorks session's worker: the part it left open


def _init_worker(events=None, sessions=None):
    """Every worker process: stop when the build stops. Stopping a build (the window's Stop, Ctrl+C, Task
    Manager) ends the build process only, and a STEP worker would otherwise run on for minutes. A SolidWorks
    worker takes a session of its own from `sessions`, and stops it with itself if this build started it."""
    import threading
    global _EVENTS, _SESSION
    _EVENTS = events
    if sessions is not None:
        _SESSION = sessions.get()
    parent = multiprocessing.parent_process()
    if parent is not None:
        def watch():
            parent.join()
            if _SESSION and not _SESSION[1]:
                from .backends import solidworks
                solidworks.kill_session(_SESSION[0])
            os._exit(1)
        threading.Thread(target=watch, daemon=True).start()


def _step_job(n, recipe, as_built, mirrored, points: int, verbose: bool):
    """One part's STEP file(s), in a worker process: (cutter solids it could not cut, seconds, its log). Its
    progress lines go to the build as (n, event, data); its log is handed back, so the build's log keeps the
    part order."""
    import contextlib
    import io
    from .backends import step
    t0 = time.time()
    log = io.StringIO()

    def report(event, **data):
        _EVENTS.put((n, event, data))
    with contextlib.redirect_stdout(log):
        missing = step.build_to_file(recipe, as_built, points, verbose=verbose, report=report, mirrored=mirrored)
    return missing, time.time() - t0, log.getvalue()


def _run_step_jobs(jobs: list, workers: int, report):
    """(missing, seconds) for every STEP job, in job order. One worker: right here, its log and progress live.
    More: in worker processes (_pool_parts)."""
    if workers <= 1:
        from .backends import step
        for n, recipe, as_built, mirrored, points, verbose in jobs:
            def tagged(event, n=n, **data):  # the STEP backend reports stages by piece number: give it this id
                report(event, **(dict(data, piece=n) if "piece" in data else data))
            t0 = time.time()
            yield step.build_to_file(recipe, as_built, points, verbose=verbose, report=tagged,
                                     mirrored=mirrored), time.time() - t0
        return
    print(f"STEP: {len(jobs)} parts, {workers} at once")
    yield from _pool_parts(_step_job, jobs, workers, report)


def _pool_parts(fn, jobs: list, workers: int, report, sessions=None):
    """(result, seconds) of fn(*job) for every job (n, ...), in job order, run in `workers` worker processes:
    fn returns (result, seconds, its log). Each part's log is printed once it is done, and the progress lines
    of the part the log is waiting on are passed on as they come (the others' are held back, so the window's
    bar follows one part at a time, as without workers). `sessions`: one SolidWorks session per worker."""
    import threading
    ctx = multiprocessing.get_context("spawn")
    events = ctx.Queue()
    queue = None
    if sessions is not None:
        queue = ctx.Queue()
        for s in sessions:
            queue.put(s)
    lock = threading.Lock()
    state = {"current": jobs[0][0], "stage": {}, "progress": {}}

    def forward():
        while True:
            item = events.get()
            if item is None:
                return
            n, event, data = item
            with lock:
                if event == "stage":
                    state["stage"][n] = data["stage"]
                    state["progress"].pop(n, None)
                elif event == "progress":
                    state["progress"][n] = data
                if n == state["current"]:
                    report(event, **(dict(data, piece=n) if "piece" in data else data))

    pump = threading.Thread(target=forward, daemon=True)
    pump.start()
    try:
        with ProcessPoolExecutor(workers, mp_context=ctx, initializer=_init_worker, initargs=(events, queue)) as pool:
            futures = [pool.submit(fn, *job) for job in jobs]
            try:
                for (n, *_), f in zip(jobs, futures):
                    with lock:  # this part's progress so far, then its live lines
                        state["current"] = n
                        if n in state["stage"]:
                            report("stage", piece=n, stage=state["stage"][n])
                        if n in state["progress"]:
                            report("progress", **state["progress"][n])
                    result, seconds, log = f.result()
                    print(log, end="", flush=True)
                    yield result, seconds
            finally:
                for f in futures:
                    f.cancel()
    finally:
        events.put(None)
        pump.join(timeout=5)


SW_SESSION_MEMORY = 2 * 2**30  # bytes kept free for each SolidWorks session building a piece
SW_START_TIME = 180  # seconds a new SolidWorks session gets to start


def sw_sessions(requested: int, jobs: int) -> int:
    """How many SolidWorks sessions build pieces at once. SolidWorks makes one feature at a time, on one core,
    so one session per core but one (left to the window and Windows), and only as many as the free memory
    holds; `requested` (--jobs) overrides."""
    if jobs <= 1:
        return max(jobs, 0)
    if requested:
        return min(requested, jobs)
    n = max(1, (os.cpu_count() or 1) - 1)
    mem = free_memory()
    if mem is not None:
        n = min(n, 1 + mem // SW_SESSION_MEMORY)  # the main session runs already
    return min(n, jobs)


def _sldprt_round(wing: Wing, out: Path, parts: list, args, report, built: Built, heading) -> bool:
    """Every wing piece as a native SolidWorks part, each starting from the wing base part. True if any failed.
    Where the machine has the cores and memory (sw_sessions), more SolidWorks sessions start while this one
    makes the base part, and then each session builds pieces: the log keeps the piece order. A piece unchanged
    since the last build here is kept, as long as the base part is too (the pieces are linked to it). The base
    part is kept while its lofts and cylinders are (base_bodies): a rib pattern edit builds only the pieces."""
    from .backends import solidworks
    from .backends.sections import base_bodies
    spec = wing.spec
    if spec.pieces.sides != "left":
        print("NOTE: the right half's SolidWorks parts are built as the left half, then mirrored about the Right "
              "Plane (a Mirror feature, the built body deleted)")
    if spec.root_dihedral:
        print("NOTE: SolidWorks parts have a square root face: cut it for the root dihedral in SolidWorks")
    base_path = (out / f"{spec.name}_base.SLDPRT").resolve()
    base_recipes = [piece_recipe(wing, q, smooth=True) for q in layout(spec)]
    # the base part's bodies, not the recipes: the rib lattice is not in it, so a rib pattern edit keeps it
    base_key = fingerprint("sldprt base", base_bodies(base_recipes))
    base_kept = built.kept([base_path], base_key) is not None
    plan = []
    for n, shape, p in parts:
        if shape is not wing:
            plan.append((n, shape, p, None, None, None, None))
            continue
        recipe = piece_recipe(wing, p, smooth=True)
        files = _outputs(spec, recipe.name, out, "SLDPRT")  # the right half is the mirror image, as for STL
        key = fingerprint("sldprt", base_key, recipe, [(f.name, m) for f, m in files])
        old = built.kept([f for f, _ in files], key) if base_kept else None
        plan.append((n, shape, p, recipe, files, key, old))
    todo = [(n, recipe, next((f for f, m in files if not m), None), next((f for f, m in files if m), None))
            for n, _, _, recipe, files, _, old in plan if recipe is not None and old is None]
    sessions, starting, app = sw_sessions(args.jobs, len(todo)), [], None
    if todo:
        app, main_pid = solidworks.main_app()
        for _, _, *files in todo:  # a file open in this session can't be saved over from another
            for f in filter(None, files):
                try:
                    solidworks._close(app, Path(f).resolve())
                except RuntimeError:
                    pass  # the build says so when it saves
        try:
            if sessions > 1 and not solidworks.end_with_build():
                print("NOTE: Windows won't tie the SolidWorks sessions to this build: if the build is killed "
                      "before the pieces start, close the extra SolidWorks windows by hand")
            for _ in range(sessions - 1):
                starting.append(solidworks.start_session(app))
        except OSError as exc:
            print(f"NOTE: no more SolidWorks sessions could be started ({exc}): building one piece after another")
    t_start = time.time()
    pids = []
    views = contextlib.ExitStack()
    try:
        if app is not None:  # the user's view animation speed is noted for the whole build, not by each session
            views.enter_context(solidworks.still_views(app, own=True))
        base = None
        if base_kept:
            base = base_path
            print(f"SLDPRT base part {base_path}  (unchanged since the last build, kept)")
        elif todo and _build_sw_base(base_recipes, base_path, args, app):
            base = base_path
            built.store([base_path], base_key, True)
        for proc in starting:
            if solidworks.app_of(proc.pid, max(1, t_start + SW_START_TIME - time.time())) is not None:
                pids.append(proc.pid)
                solidworks.dismiss_dialogs(proc.pid)
            else:
                print(f"NOTE: a SolidWorks session didn't start within {SW_START_TIME} s: building with fewer")
        jobs = [(n, recipe, as_built, mirrored, base, args.verbose) for n, recipe, as_built, mirrored in todo]
        if pids:
            solidworks._early_bound()  # made once here: the sessions' workers would race to write it
            print(f"SolidWorks: {len(jobs)} pieces, {len(pids) + 1} sessions at once")
            results = _pool_parts(_sldprt_job, jobs, len(pids) + 1, report,
                                  sessions=[(main_pid, True)] + [(pid, False) for pid in pids])
        else:
            results = _sldprt_here(jobs, app, report)
        failed = False
        again = []  # pieces SolidWorks failed on: built once more after the others
        for n, shape, p, recipe, files, key, old in plan:
            heading(n, shape, p)
            if isinstance(shape, Aileron):
                print(f"  SolidWorks skipped: {shape.part} parts are STL only for now")
                continue
            if shape == "cap":
                print("  SolidWorks skipped: end caps are STL only for now")
                continue
            if p.z0 != 0:
                print("  NOTE: the SolidWorks part sits at its place along the span, not moved down to z = 0")
            if old is not None:
                for path, _ in files:
                    print(f"  SLDPRT {path}  (unchanged since the last build, kept)")
                    report("file", piece=n, kind="sldprt", path=str(path), seconds=0.0, kept=True)
                continue
            left, seconds = next(results)
            if isinstance(left, str):  # a feature SolidWorks could not make, or a COM error
                # SolidWorks sometimes fails a Combine it makes the next time (bullshit5 piece 2, "holes and
                # slits", in a second session): once more, in a new part, when no other piece is building
                print(f"  SolidWorks failed ({left}): built again after the other pieces")
                again.append((n, shape, p, recipe, files, key))
                continue
            failed |= _sldprt_done(n, files, left, seconds, report, built, key if base is not None else None)
        results.close()  # the worker processes end here: the main session is free for the pieces built again
        retries = _sldprt_here([j for j in jobs if j[0] in {a[0] for a in again}], app, report)
        for n, shape, p, recipe, files, key in again:
            heading(n, shape, p)
            left, seconds = next(retries)
            if isinstance(left, str):
                print(f"  SolidWorks FAILED again: {left}")
                failed = True
                continue
            print("  built again: SolidWorks made it this time")
            failed |= _sldprt_done(n, files, left, seconds, report, built, key if base is not None else None)
        return failed
    finally:
        views.close()
        for proc in starting:  # the sessions this build started: their parts are saved and closed by now
            solidworks.end_session(proc.pid)


def _sldprt_done(n, files, left: int, seconds: float, report, built: Built, key) -> bool:
    """Log a SolidWorks piece that was built and saved, and keep its key (None: not kept). True if it failed."""
    for path, _ in files:
        print(f"  SLDPRT {path}  ({seconds:.1f} s)")
        report("file", piece=n, kind="sldprt", path=str(path), seconds=round(seconds, 1))
    if left != 1:
        print(f"  SolidWorks FAILED: {left} bodies left where one was expected, see the part's feature tree")
        return True
    if key is not None:
        built.store([f for f, _ in files], key, left)
    return False


def _sldprt_here(jobs: list, app, report):
    """(bodies left or the error, seconds) for every SolidWorks job, one after another in `app`, the log and
    progress live. The last part stays open in SolidWorks."""
    from .backends import solidworks
    for i, (n, recipe, as_built, mirrored, base, verbose) in enumerate(jobs):
        t0 = time.time()
        report("stage", piece=n, stage="sldprt")
        try:
            left = solidworks.build_to_file(recipe, as_built, verbose=verbose, tick=report.counter(),
                                            keep_open=i == len(jobs) - 1, base=base, mirrored=mirrored, app=app)
        except Exception as exc:  # a feature SolidWorks could not make, or a COM error
            left = str(exc) or type(exc).__name__
        yield left, time.time() - t0


def _sldprt_job(n, recipe, as_built, mirrored, base, verbose: bool):
    """One wing piece's SLDPRT file(s), in a worker process building in a SolidWorks session of its own: (bodies
    left or the error, seconds, its log). The worker in the build's own session leaves the last part it built
    open there; the other sessions close when the build is done."""
    import contextlib
    import io
    from .backends import solidworks
    global _KEPT
    t0 = time.time()
    log = io.StringIO()

    def report(event, **data):
        _EVENTS.put((n, event, data))
    pid, main = _SESSION
    with contextlib.redirect_stdout(log):
        try:
            app = solidworks.app_of(pid, 0 if main else 30)
            if app is None and main:  # the session Dispatch reaches, if it is this one
                other, other_pid = solidworks.main_app()
                app = other if other_pid == pid else None
            if app is None:
                raise RuntimeError(f"the SolidWorks session (process {pid}) can't be reached")
            if main and _KEPT:
                solidworks._close(app, _KEPT)
            if not main:  # its start-up message box, if it came up late
                solidworks.dismiss_dialogs(pid)
            report("stage", piece=n, stage="sldprt")
            left = solidworks.build_to_file(recipe, as_built, verbose=verbose,
                                            tick=lambda done, total: report("progress", done=done, total=total),
                                            keep_open=main, base=base, mirrored=mirrored, app=app)
            if main:
                _KEPT = Path(mirrored or as_built).resolve()
        except Exception as exc:  # a feature SolidWorks could not make, or a COM error
            left = str(exc) or type(exc).__name__
    return left, time.time() - t0, log.getvalue()


def _build_sw_base(recipes: list, path: Path, args, app=None):
    """The wing base part every SolidWorks piece starts from (all pieces' `recipes`, so pieces built earlier
    stay whole), made in the build's main session `app`; None if SolidWorks could not make it, and the pieces
    then make their own lofts."""
    from .backends import solidworks
    t = time.time()
    try:
        solidworks.build_base(recipes, path, args.verbose, app=app)
    except Exception as exc:  # a feature SolidWorks could not make, or a COM error
        print(f"SolidWorks base part FAILED ({exc}): each piece makes its own lofts")
        return None
    print(f"SLDPRT base part {path}  ({time.time() - t:.1f} s)")
    return path


def cmd_check(args) -> int:
    failed = False
    for f in args.files:
        is_step = f.lower().endswith((".step", ".stp"))
        if is_step and not step_available():
            print(f"error: {STEP_MISSING}")
            return 2
        if Path(f).stem.endswith("_cap"):  # end caps print solid, not in vase mode
            result = check_solid(f)
        elif is_step and args.fast:
            result = check_step_fast(f, args.layer_height)
        elif is_step:
            result = check_step(f, args.layer_height, jobs=args.jobs, every=args.every)
        else:
            result = check_file(f, args.layer_height, "xyz".index(args.axis))
        print(f"{f}: " + result.summary())
        failed |= not result.ok
    return 1 if failed else 0


def cmd_compare(args) -> int:
    if not step_available():
        print(f"error: {STEP_MISSING}")
        return 2
    result = compare_step_stl(args.step, args.stl, args.stations, fast=args.fast)
    print(f"{args.step}: " + result.summary())
    return 0 if result.ok else 1


def cmd_import_xflr5(args) -> int:
    from .xflr5 import spec_from_xflr5
    try:
        data, notes = spec_from_xflr5(args.xml, args.foil or (), args.wing)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}")
        return 2
    path = Path(args.out) if args.out else Path(args.xml).parent / f"{data['name']}.yaml"
    if path.exists() and not args.force:
        print(f"error: {path} exists; pass --force to overwrite it, or --out to write elsewhere")
        return 2
    path.write_text(dump_spec(data, f"imported from {Path(args.xml).name} (XFLR5) by wingcad"), encoding="utf-8")
    print("\n".join(notes))
    print(f"Wrote {path}")
    return 0


GUI_MISSING = {
    "tkinter": "The window needs tkinter, which this Python doesn't have. On Windows and macOS use the python.org "
               "installer (it includes tkinter); on Debian/Ubuntu: sudo apt install python3-tk; on Fedora: sudo dnf "
               "install python3-tkinter.",
    "matplotlib": "The window needs matplotlib: pip install \"wingcad[gui]\" (in a development venv: "
                  "pip install -e \".[gui]\").",
}


def gui_main(argv=None) -> int:
    """`wingcad gui` and the wingcad-gui command: open the window, or say in one line what it needs."""
    try:
        from . import gui
    except ModuleNotFoundError as e:
        top = (e.name or "").split(".")[0]
        if top not in GUI_MISSING:
            raise
        print(f"error: {GUI_MISSING[top]}", file=sys.stderr)
        return 2
    return gui.main(argv)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="wingcad", description=__doc__)
    ap.add_argument("--version", action="version", version=version_line())
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="generate the pieces of a wing")
    b.add_argument("spec")
    b.add_argument("--out", help="output folder (default out/<name>)")
    b.add_argument("--piece", action="append", help="only build this piece number, A1, A2... for aileron parts, WC or AC for the wing or aileron end cap (repeatable)")
    b.add_argument("--step", action="store_true", help="also write STEP files (needs OpenCascade; slow)")
    b.add_argument("--step-only", action="store_true", help="write STEP files only (same as --step --no-stl)")
    b.add_argument("--no-stl", action="store_true", help="skip the STL files (and their layer check): with --step "
                   "and/or --sldprt")
    b.add_argument("--sldprt", action="store_true", help="also save each wing piece as a native SolidWorks part "
                   "(Windows, needs SolidWorks and pywin32; about 3 min per piece)")
    b.add_argument("--no-check", action="store_true", help="skip the layer check")
    b.add_argument("--layer-height", type=float, default=0.2)
    b.add_argument("--rebuild", action="store_true", help="build every part again, even those unchanged since the "
                   "last build into this folder (which are kept otherwise)")
    b.add_argument("--jobs", type=int, default=0, help="parts built at once, in worker processes (default: STL one "
                   "per core, at most 4; STEP one per two cores, as many as the free memory holds; SolidWorks sessions one "
                   "per core but one, as many as the free memory holds; 1 builds them one after another)")
    b.add_argument("-v", "--verbose", action="store_true")
    b.add_argument("--progress", action="store_true", help="also print machine-readable progress lines (for the window)")
    b.set_defaults(func=cmd_build)
    c = sub.add_parser("check", help="layer-check existing STL or STEP files")
    c.add_argument("files", nargs="+")
    c.add_argument("--layer-height", type=float, default=0.2)
    c.add_argument("--axis", choices="xyz", default="z", help="print (span) direction of the file")
    c.add_argument("--jobs", type=int, default=0, help="STEP: worker processes (default one per core, at most 8)")
    c.add_argument("--every", type=int, default=1, help="STEP: check only every n-th layer (a quick sample)")
    c.add_argument("--fast", action="store_true", help="STEP: check a fine mesh of it (to 0.01 mm) instead of the exact "
                   "surfaces: seconds instead of minutes")
    c.set_defaults(func=cmd_check)
    m = sub.add_parser("compare", help="compare a STEP piece with the STL of the same piece, section by section")
    m.add_argument("step")
    m.add_argument("stl")
    m.add_argument("--stations", type=int, default=60, help="number of sections along the span")
    m.add_argument("--fast", action="store_true", help="slice a fine mesh of the STEP (to 0.01 mm) instead of its "
                   "exact surfaces")
    m.set_defaults(func=cmd_compare)
    x = sub.add_parser("import-xflr5", help="make a wing spec from an XFLR5 wing or plane XML export")
    x.add_argument("xml")
    x.add_argument("--foil", action="append", help="an airfoil .dat file the wing uses (repeatable); .dat files "
                   "next to the XML are found by themselves")
    x.add_argument("--wing", help="which wing of a plane export, by name or type (default: the main wing)")
    x.add_argument("--out", help="spec file to write (default <name>.yaml next to the XML)")
    x.add_argument("--force", action="store_true", help="overwrite the spec file if it exists")
    x.set_defaults(func=cmd_import_xflr5)
    g = sub.add_parser("gui", help="open the spec editor window")
    g.add_argument("spec", nargs="?")
    g.set_defaults(func=lambda a: gui_main([a.spec] if a.spec else []))
    s = sub.add_parser("shortcut", help="add a wingcad shortcut to the Start menu and desktop (Linux: app menu)")
    s.set_defaults(func=lambda a: __import__("wingcad.desktop", fromlist=["main"]).main())
    args = ap.parse_args(argv)
    args.argv = list(sys.argv[1:] if argv is None else argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
