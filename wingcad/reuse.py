"""Parts that didn't change since the last build into the same folder are kept, not built again.

Each part's files are recorded in the build folder (RECORD) under a fingerprint of everything that makes
them: the part's recipe (its whole geometry), the settings the backend reads, and wingcad's own code. A file
is kept only while its record matches and it is still the file that build wrote (same size and time)."""
from __future__ import annotations

import hashlib
import json
import pickle
from pathlib import Path

RECORD = "wingcad-built.json"
_code: str | None = None


def code_key() -> str:
    """wingcad's code: a new version, or any edit to an editable install, builds everything again."""
    global _code
    if _code is None:
        h = hashlib.sha256()
        root = Path(__file__).parent
        for f in sorted(root.rglob("*.py")):
            h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes())
        _code = h.hexdigest()
    return _code


def fingerprint(*things) -> str:
    return hashlib.sha256(code_key().encode() + pickle.dumps(things, protocol=4)).hexdigest()


class Built:
    """The record of a build folder. `enabled` False (--rebuild) keeps nothing but still records."""

    def __init__(self, out: Path, enabled: bool = True):
        self.path = Path(out) / RECORD
        self.enabled = enabled
        try:
            self.files = json.loads(self.path.read_text(encoding="utf-8"))
            assert isinstance(self.files, dict)
        except (OSError, ValueError, AssertionError):
            self.files = {}

    def kept(self, files, key: str):
        """What was stored with these files if every one is still as that build left it, else None."""
        if not self.enabled or not files:
            return None
        stored = None
        for f in map(Path, files):
            r = self.files.get(f.name)
            try:
                st = f.stat()
            except OSError:
                return None
            if not r or r.get("key") != key or r.get("size") != st.st_size or r.get("mtime") != st.st_mtime_ns:
                return None
            stored = r.get("data")
        return stored

    def store(self, files, key: str, data=None):
        for f in map(Path, files):
            st = f.stat()
            self.files[f.name] = {"key": key, "size": st.st_size, "mtime": st.st_mtime_ns, "data": data}
        self._save()

    def forget(self, name: str):
        if self.files.pop(name, None) is not None:
            self._save()

    def _save(self):
        try:
            self.path.write_text(json.dumps(self.files, indent=1), encoding="utf-8")
        except OSError:  # a read-only folder: everything is built again next time, nothing worse
            pass
