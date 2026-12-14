#!/usr/bin/env python3
"""Answer 'is the venv actually current?' for the Makefile's install gates.

Both gates key their skip decision on a content hash of an input file -- the
platform wheel, or requirements.txt. A hash describes that FILE, not the venv,
so anything that leaves the file untouched while the environment degrades (a
``pip uninstall``, a half-restored or rsynced ``.venv``, an interrupted install,
a disk-cleanup script) makes the gate report "already current" over a broken
environment. That is the silent-ImportError failure the gates exist to prevent,
so the hash must be paired with a check of what is actually installed.

An earlier version of this check asked ``find_spec('flow_framework')`` and
called that good enough. It is not: ``flow_framework`` is a 556-file compiled
tree whose own ``__init__`` is a ``.so``, and ``find_spec`` resolves only that
one outermost entry point. Deleting an interior module still reported healthy --
and losing an interior file while the top ``__init__`` survives is the *more*
likely corruption, not the less. Both checks below therefore verify contents,
never just an entry point.

Prints ``ok`` (environment matches) or ``stale: <reason>``; always exits 0 so
the Makefile can branch on the word rather than on an exit code.
"""

from __future__ import annotations

import csv
import re
import sys

from importlib import metadata
from pathlib import Path

# A requirements line's distribution name ends at the first version specifier,
# extras bracket, environment-marker semicolon, or whitespace.
_NAME = re.compile(r"^([A-Za-z0-9._-]+)")


def _wheel_state(wheel: str) -> str:
    """Every file the installed dist claims to own must still exist on disk.

    Reads RECORD as TEXT rather than using ``Distribution.files``. That property
    silently OMITS entries whose file is already gone -- so iterating it and
    asking "does each exist?" can never report a missing file, which is the one
    question being asked. Verified on CPython 3.13.13: after deleting one of 913
    RECORD-listed files, ``files()`` returned 912 entries and zero missing.
    A check that cannot fail is not a check.
    """
    try:
        dist = metadata.distribution("rivus-platform")
    except metadata.PackageNotFoundError:
        return "stale: rivus-platform is not installed in this venv"

    record = dist.read_text("RECORD")
    if not record:
        return "stale: rivus-platform has no RECORD (corrupt install)"

    root = Path(dist.locate_file(""))
    listed = 0
    missing = 0
    for row in csv.reader(record.splitlines()):
        if not row or not row[0]:
            continue
        listed += 1
        if not (root / row[0]).exists():
            missing += 1
    if missing:
        return f"stale: {missing} of {listed} installed rivus-platform files are missing"

    # Deliberately NOT also comparing the installed file count against the
    # wheel's member count. pip adds its own dist-info entries (RECORD,
    # INSTALLER, REQUESTED, direct_url.json), so a healthy install legitimately
    # holds a few more files than the wheel carries -- an earlier version of
    # this check compared the two and reported every healthy venv as stale,
    # which would have forced a full reinstall on every single `make rivus` and
    # defeated the gate entirely. Whether the venv predates a NEWER wheel is
    # already answered exactly by the caller's sha256 comparison; this function
    # only needs to answer whether what is installed is intact.
    return "ok"


def _requirements_state(reqs: str) -> str:
    """Every distribution named in requirements.txt must be installed."""
    missing: list[str] = []
    for raw in Path(reqs).read_text(encoding="utf8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        line = line.split("#", 1)[0].split(";", 1)[0].strip()
        m = _NAME.match(line)
        if not m:
            continue
        name = m.group(1)
        try:
            metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
    if missing:
        shown = ", ".join(missing[:5])
        more = f" (+{len(missing) - 5} more)" if len(missing) > 5 else ""
        return f"stale: not installed: {shown}{more}"
    return "ok"


def main() -> int:
    if len(sys.argv) != 3:
        print("stale: venv_state.py needs <wheel|requirements> <path>")
        return 0
    mode, path = sys.argv[1], sys.argv[2]
    if mode == "wheel":
        print(_wheel_state(path))
    elif mode == "requirements":
        print(_requirements_state(path))
    else:
        print(f"stale: unknown mode {mode!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
