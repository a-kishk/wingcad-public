"""Build progress for the window: `wingcad build --progress` adds one machine-readable line per event.

Each line is PREFIX followed by a JSON object with an "event" key:
  start     pieces (list of piece numbers, "A1", "A2"... for aileron parts, "WC" and "AC"
            for the end caps),
            step (bool), sldprt (bool)
  stage     piece, stage (one of STAGES)
  progress  done, total            (within the current stage)
  check     piece, ok, problems    (layer check result)
  fit       piece, ok, how         (fits the printer: its height and its footprint on the bed; how: "fits",
                                    "turned 37 deg" or what is too big)
  file      piece, kind ("stl", "step" or "sldprt"), path, seconds, missing (STEP cutter solids it could not cut),
            kept (unchanged since the last build into the folder: not built again)
"""
from __future__ import annotations

import json

PREFIX = "@wingcad "
STAGES = {
    "stl": "building STL",
    "check": "layer check",
    "step-prep": "STEP: shaping the cutters",
    "step-cut": "STEP: cutting ribs and slits",
    "step-write": "STEP: writing the file",
    "sldprt": "SolidWorks: building the part",
}


class Reporter:
    """Prints progress lines when enabled; every call is a no-op otherwise."""

    def __init__(self, enabled: bool = False):
        self.enabled = enabled

    def __call__(self, event: str, **data):
        if self.enabled:
            print(PREFIX + json.dumps({"event": event, **data}), flush=True)

    def counter(self, every: int = 1):
        """A done/total callback for a long loop, reporting at most every `every` steps."""
        def tick(done: int, total: int):
            if done == total or done % every == 0:
                self("progress", done=done, total=total)
        return tick


def parse(line: str) -> dict | None:
    """The event in a progress line, or None for an ordinary log line."""
    if not line.startswith(PREFIX):
        return None
    try:
        return json.loads(line[len(PREFIX):])
    except ValueError:
        return None


# rough seconds per stage for a 300 mm piece, so the overall bar moves about evenly in time
WEIGHTS = {"stl": 10, "check": 10, "step-prep": 60, "step-cut": 900, "step-write": 30, "sldprt": 180}
# the build goes through every piece once per round: all the STLs (built at once), then STEP, then SolidWorks
ROUNDS = (("stl", "check"), ("step-prep", "step-cut", "step-write"), ("sldprt",))
FILE_STAGE = {"stl": "stl", "step": "step-write", "sldprt": "sldprt"}  # a file event ends this stage


class BuildState:
    """Follows the progress events of one build: where it is, how far along, and each piece's results."""

    def __init__(self):
        self.pieces: list[int] = []
        self.stages: list[str] = []
        self.piece = None
        self.stage = None
        self.done = self.total = 0
        self.results: dict[int, dict] = {}
        self.complete = False  # the current stage's result is in

    def feed(self, ev: dict):
        kind = ev.get("event")
        if kind == "start":
            self.pieces = ev["pieces"]
            self.stages = ((["stl"] if ev.get("stl", True) else []) + (["check"] if ev.get("check", True) else [])
                           + (["step-prep", "step-cut", "step-write"] if ev.get("step") else [])
                           + (["sldprt"] if ev.get("sldprt") else []))
            self.results = {n: {} for n in self.pieces}
        elif kind == "stage":
            self.piece, self.stage = ev["piece"], ev["stage"]
            self.done = self.total = 0
            self.complete = False
        elif kind == "progress":
            self.done, self.total = ev["done"], ev["total"]
        elif kind == "check":
            self.results.setdefault(ev["piece"], {})["check"] = ev["ok"]
            self.complete |= self.stage == "check"
        elif kind == "fit":
            r = self.results.setdefault(ev["piece"], {})
            r["fit"], r["fit_how"] = ev["ok"], ev["how"]
        elif kind == "file":
            self.complete |= self.stage == FILE_STAGE.get(ev["kind"])
            r = self.results.setdefault(ev["piece"], {})
            r[ev["kind"]] = ev["seconds"]
            r.setdefault(ev["kind"] + "_path", ev.get("path"))  # the first of the piece's files (one per wing half)
            r[ev["kind"] + "_kept"] = ev.get("kept", False)
            if ev["kind"] == "step":
                r["missing"] = ev.get("missing", 0)

    @property
    def fraction(self) -> float:
        """Share of the whole build done, 0..1, weighted by how long each stage usually takes."""
        if not self.pieces or self.piece not in self.pieces or self.stage not in self.stages:
            return 0.0
        steps = [(p, st) for stages in ROUNDS for p in self.pieces for st in stages if st in self.stages]
        i = steps.index((self.piece, self.stage))
        within = 1.0 if self.complete else self.done / self.total if self.total else 0.0
        behind = sum(WEIGHTS[st] for _, st in steps[:i])
        return (behind + WEIGHTS[self.stage] * within) / sum(WEIGHTS[st] for _, st in steps)

    def describe(self) -> str:
        if self.piece is None:
            return "Starting..."
        i = self.pieces.index(self.piece) + 1
        if self.pieces == list(range(1, len(self.pieces) + 1)):
            text = f"Piece {self.piece} of {len(self.pieces)}: {STAGES[self.stage]}"
        else:  # some pieces only, or aileron parts (A1, A2, ...) too
            name = _name(self.piece)
            text = f"{name} ({i} of {len(self.pieces)} to build): {STAGES[self.stage]}"
        if self.total and self.stage in ("check", "step-cut"):
            text += f", {self.done} of {self.total}"
        elif self.total and self.stage == "sldprt":
            text += f", step {self.done} of {self.total}"
        return text

    @property
    def check_failed(self) -> list[int]:
        return [n for n, r in self.results.items() if r.get("check") is False]


def _name(piece) -> str:
    caps = {"WC": "Wing end cap", "AC": "Aileron end cap"}
    if piece in caps:
        return caps[piece]
    if isinstance(piece, str):
        return f"Aileron part {piece[1:]}"
    return f"Piece {piece}"


def clock(seconds: float) -> str:
    """4:05 or 1:02:03."""
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def time_left(elapsed: float, fraction: float) -> str:
    """A rough 'about N min left', once there is enough of the build behind to judge."""
    if fraction < 0.03 or elapsed < 15:
        return ""
    left = elapsed * (1 - fraction) / fraction
    if left < 60:
        return "less than a minute left"
    return f"about {round(left / 60)} min left"
