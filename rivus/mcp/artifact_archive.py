"""Reference client helper for the Spec 009 local archive contract.

The archive layout is deterministic and cross-session reproducible::

    RIVUS_RESULTS_ROOT/
      backtests/
        <job_id>/
          artifact_manifest.json     # {job_id, artifacts: [{name, size_bytes, sha256, downloaded_at}]}
          <artifact_name>            # finalized file (atomic .partial -> rename)
          <artifact_name>.partial    # in-flight download (never left behind)

``archive_artifact`` performs the full Spec 009 flow: ticket -> download
(out-of-band ``download_url``, Range-capable) -> verify ``size_bytes`` +
sha256/md5 -> atomic ``os.replace`` -> manifest update. A corrupt or truncated
download is discarded (``.partial`` removed) and retried with bounded retries;
after the budget is exhausted the error propagates and no ``.partial`` is left
behind. The manifest is written only after the artifact verifies, via a temp
file + atomic rename, and is the single index an agent reads to know what a
job's artifacts are and whether they are verified.

Clients without out-of-band HTTP use ``get_artifact_chunk`` instead (see
``docs/mcp/result-archive.md``); this module covers the HTTP path.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Mapping

import httpx

RIVUS_RESULTS_ROOT_ENV: Final[str] = "RIVUS_RESULTS_ROOT"
ARTIFACT_MANIFEST_FILENAME: Final[str] = "artifact_manifest.json"
PARTIAL_SUFFIX: Final[str] = ".partial"
DEFAULT_MAX_RETRIES: Final[int] = 3


class ArtifactArchiveError(RuntimeError):
    """The archive flow could not verify and finalize an artifact."""


def resolve_results_root() -> Path:
    """Resolve the deterministic archive root from ``RIVUS_RESULTS_ROOT``.

    The variable is required (no silent default): a guessed directory would
    scatter results across machines and sessions, defeating the contract.
    """
    raw = os.environ.get(RIVUS_RESULTS_ROOT_ENV, "").strip()
    if not raw:
        raise ArtifactArchiveError(
            f"{RIVUS_RESULTS_ROOT_ENV} must be set to the archive root (see "
            "docs/mcp/result-archive.md)"
        )
    return Path(raw).expanduser().resolve()


def job_results_dir(job_id: str, *, results_root: Path | None = None) -> Path:
    """Return the deterministic ``<results_root>/backtests/<job_id>`` directory."""
    root = results_root if results_root is not None else resolve_results_root()
    return root / "backtests" / job_id


def manifest_path(job_dir: Path) -> Path:
    """Return the manifest path for one job directory."""
    return job_dir / ARTIFACT_MANIFEST_FILENAME


def read_manifest(job_dir: Path) -> dict[str, Any]:
    """Read one job's manifest, or return the empty manifest when none exists yet.

    A missing manifest is the legitimate initial state of the archive
    contract; a present-but-corrupt manifest is a real bug and fails loud.
    """
    path = manifest_path(job_dir)
    if not path.exists():
        return {"job_id": job_dir.name, "artifacts": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ArtifactArchiveError(f"Corrupt manifest at {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
        raise ArtifactArchiveError(f"Corrupt manifest at {path}: unexpected shape")
    return data


def write_manifest_atomic(job_dir: Path, manifest: dict[str, Any]) -> None:
    """Write the manifest atomically (temp file + ``os.replace``)."""
    job_dir.mkdir(parents=True, exist_ok=True)
    tmp = job_dir / f"{ARTIFACT_MANIFEST_FILENAME}.tmp"
    tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, manifest_path(job_dir))


def verify_downloaded_file(
    path: Path,
    *,
    size_bytes: int,
    sha256: str,
    md5: str | None = None,
) -> None:
    """Verify a downloaded file against size + sha256 (+ md5 when supplied)."""
    if not path.is_file():
        raise ArtifactArchiveError(f"Download missing at {path}")
    actual_size = path.stat().st_size
    if actual_size != size_bytes:
        raise ArtifactArchiveError(
            f"Size mismatch for {path.name}: expected {size_bytes}, got {actual_size}"
        )
    actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual_sha256 != sha256:
        raise ArtifactArchiveError(
            f"sha256 mismatch for {path.name}: expected {sha256}, got {actual_sha256}"
        )
    if md5 is not None:
        actual_md5 = hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()
        if actual_md5 != md5:
            raise ArtifactArchiveError(
                f"md5 mismatch for {path.name}: expected {md5}, got {actual_md5}"
            )


def download_to_partial(url: str, dest: Path, *, client: httpx.Client) -> None:
    """Stream ``url`` into ``dest`` (the ``.partial`` file), raising on errors."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with client.stream("GET", url) as response:
        response.raise_for_status()
        with dest.open("wb") as handle:
            for chunk in response.iter_bytes():
                handle.write(chunk)


def archive_artifact(
    ticket: Mapping[str, Any],
    *,
    dest_dir: Path | None = None,
    client: httpx.Client | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> Path:
    """Download, verify, and atomically finalize one artifact (Spec 009).

    ``ticket`` is the ``data`` payload returned by ``get_artifact_ticket``
    (``job_id``, ``artifact_name``, ``download_url``, ``size_bytes``,
    ``checksums``). ``dest_dir`` defaults to
    ``<RIVUS_RESULTS_ROOT>/backtests/<job_id>``. Returns the finalized path.

    A corrupt/truncated download is discarded and retried up to ``max_retries``
    additional times; the manifest entry is appended only after verification.
    """
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    job_id = str(ticket["job_id"])
    name = str(ticket.get("artifact_name") or ticket["artifact"])
    job_dir = dest_dir if dest_dir is not None else job_results_dir(job_id)
    final_path = job_dir / name
    partial_path = job_dir / f"{name}{PARTIAL_SUFFIX}"
    checksums = ticket["checksums"]
    size_bytes = int(ticket["size_bytes"])
    sha256 = str(checksums["sha256"])
    md5 = checksums.get("md5")

    http = client if client is not None else httpx.Client()
    own_client = client is None
    try:
        for attempt in range(max_retries + 1):
            try:
                download_to_partial(str(ticket["download_url"]), partial_path, client=http)
                verify_downloaded_file(
                    partial_path,
                    size_bytes=size_bytes,
                    sha256=sha256,
                    md5=str(md5) if md5 is not None else None,
                )
                os.replace(partial_path, final_path)
                break
            except (httpx.HTTPError, ArtifactArchiveError) as exc:
                partial_path.unlink(missing_ok=True)
                if attempt == max_retries:
                    raise ArtifactArchiveError(
                        f"Failed to archive {name!r} after {max_retries + 1} attempts: {exc}"
                    ) from exc

        manifest = read_manifest(job_dir)
        entries = [entry for entry in manifest["artifacts"] if entry.get("name") != name]
        entries.append(
            {
                "name": name,
                "size_bytes": size_bytes,
                "sha256": sha256,
                "downloaded_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        write_manifest_atomic(job_dir, {"job_id": job_id, "artifacts": entries})
        return final_path
    finally:
        if own_client:
            http.close()


__all__ = [
    "ARTIFACT_MANIFEST_FILENAME",
    "ArtifactArchiveError",
    "DEFAULT_MAX_RETRIES",
    "PARTIAL_SUFFIX",
    "RIVUS_RESULTS_ROOT_ENV",
    "archive_artifact",
    "download_to_partial",
    "job_results_dir",
    "manifest_path",
    "read_manifest",
    "resolve_results_root",
    "verify_downloaded_file",
    "write_manifest_atomic",
]
