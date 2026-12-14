"""Regression tests for ``scripts/venv_state.py``, the install gates' probe.

The Makefile's two install gates skip work when a content hash matches. A hash
describes the input FILE, not the venv, so each gate pairs it with this probe to
confirm what is actually installed. If the probe cannot detect a degraded venv,
the gate silently skips over a broken environment -- the exact silent-ImportError
failure the gates exist to prevent.

The wheel probe is therefore tested against a NEGATIVE CONTROL: an earlier
implementation used ``importlib.metadata.Distribution.files``, which silently
OMITS RECORD entries whose file no longer exists. Iterating it and asking "does
each of these exist?" can never answer no -- verified on CPython 3.13.13, where
deleting one of 913 RECORD-listed files left ``files()`` returning 912 entries
and zero missing. ``test_detects_a_deleted_record_file`` fails against that
implementation and passes against the RECORD-text one, which is the only reason
to trust it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "venv_state.py"


def _load():
    spec = importlib.util.spec_from_file_location("venv_state", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["venv_state"] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeDist:
    """Minimal stand-in for an installed distribution rooted at `root`."""

    def __init__(self, root: Path, record_rows: list[str]) -> None:
        self._root = root
        self._record = "\n".join(f"{r},," for r in record_rows)

    def read_text(self, name: str) -> str | None:
        return self._record if name == "RECORD" else None

    def locate_file(self, rel: str) -> Path:
        return self._root / str(rel)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A 'venv' with three files, all present and listed in RECORD."""
    mod = _load()
    root = tmp_path / "site-packages"
    (root / "pkg").mkdir(parents=True)
    rows = ["pkg/__init__.so", "pkg/inner.so", "pkg/data.csv"]
    for r in rows:
        (root / r).write_bytes(b"x")
    monkeypatch.setattr(mod.metadata, "distribution", lambda name: _FakeDist(root, rows))
    return mod, root


def test_intact_install_is_ok(installed):
    mod, _ = installed
    assert mod._wheel_state("ignored.whl") == "ok"


def test_detects_a_deleted_record_file(installed):
    """The negative control. An interior file is the likely corruption -- the
    top-level entry point survives, so any probe that only resolves the package
    root reports healthy. This must report stale."""
    mod, root = installed
    (root / "pkg" / "inner.so").unlink()
    state = mod._wheel_state("ignored.whl")
    assert state.startswith("stale:"), state
    assert "1 of 3" in state, state


def test_missing_distribution_is_stale(tmp_path, monkeypatch):
    mod = _load()

    def _raise(name):
        raise mod.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(mod.metadata, "distribution", _raise)
    assert mod._wheel_state("ignored.whl").startswith("stale:")


def test_record_rows_carry_hash_and_size_and_are_parsed_as_csv(tmp_path, monkeypatch):
    """RECORD is CSV -- ``path,hash,size``. Taking the whole line as the path
    would stat 'pkg/inner.so,sha256=...,123', find nothing, and report every
    file missing: a permanent 'reinstall every run', which looks like slowness
    rather than a bug. Use a realistic RECORD, not the bare paths the other
    fixtures use."""
    mod = _load()
    root = tmp_path / "site-packages"
    (root / "pkg").mkdir(parents=True)
    for rel in ("pkg/__init__.so", "pkg/inner.so"):
        (root / rel).write_bytes(b"x")

    class _Dist:
        def read_text(self, name):
            return (
                "pkg/__init__.so,sha256=AAAA1111bbbb2222,10\n"
                "pkg/inner.so,sha256=CCCC3333dddd4444,20\n"
            )

        def locate_file(self, rel):
            return root / str(rel)

    monkeypatch.setattr(mod.metadata, "distribution", lambda name: _Dist())
    assert mod._wheel_state("ignored.whl") == "ok"

    (root / "pkg" / "inner.so").unlink()
    assert "1 of 2" in mod._wheel_state("ignored.whl")


def test_requirements_reports_uninstalled_names(tmp_path, monkeypatch):
    mod = _load()
    reqs = tmp_path / "requirements.txt"
    reqs.write_text(
        "# comment\n\n"
        "present-pkg==1.0\n"
        "absent-pkg>=2,<3\n"
        "extras-pkg[thing]==4 ; python_version >= '3.10'\n"
        "-r other.txt\n"
        "--index-url https://example.invalid\n"
    )

    def _version(name: str) -> str:
        if name in {"present-pkg", "extras-pkg"}:
            return "1.0"
        raise mod.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(mod.metadata, "version", _version)
    state = mod._requirements_state(str(reqs))
    assert state.startswith("stale:"), state
    assert "absent-pkg" in state
    # Comments, blank lines, -r includes and --flags must not be read as names,
    # and extras/markers must not become part of the distribution name.
    assert "extras-pkg" not in state
    assert "other.txt" not in state
    assert "index-url" not in state


def test_requirements_all_present_is_ok(tmp_path, monkeypatch):
    mod = _load()
    reqs = tmp_path / "requirements.txt"
    reqs.write_text("a==1\nb==2\n")
    monkeypatch.setattr(mod.metadata, "version", lambda name: "1")
    assert mod._requirements_state(str(reqs)) == "ok"
