"""Short-lived, single-use backtest artifact download tickets (Spec 009).

Tickets decouple large binary artifact delivery (parquet, PNG factor cards,
full logs) from the in-band MCP result string: ``get_artifact_ticket`` returns
a single-use ``download_url`` plus ``size_bytes`` / md5 / sha256, and the
client fetches out-of-band (or via the chunked fallback), verifies the bytes,
and only then finalizes the local archive with an atomic ``.partial`` rename.

Invariants (Spec 009):

1. A ticket is single-use and expires (15 minutes by default); a consumed or
   expired ticket returns ``TICKET_EXPIRED`` and the client re-requests.
2. Every ticket response carries ``size_bytes`` and checksums; no artifact is
   considered delivered without verification.
3. The ticket pins ``job_id`` + the exact storage object key at issuance, so
   the download/chunk paths can never be redirected to a different blob. The
   blob is read from storage at download/chunk time; the ticket never embeds
   payload bytes, so issuing a ticket for a large artifact stays cheap and the
   download endpoint can 404 truthfully when the blob vanished.
4. Chunked reads are ticket-gated (expiry + not-consumed + binding enforced)
   but intentionally do NOT consume the ticket -- a multi-chunk download
   otherwise could not work. Single-use consumption applies to the out-of-band
   ``download_url`` (the HTTP download endpoint).

Deployment model: the default store is an in-process, thread-safe TTL store
backing the single Rivus server process that issues and validates tickets.
DynamoDB (per-user partition + TTL'd item) is the documented multi-instance
extension point; this module keeps the store boundary narrow so that backend
can be added without changing tool callers.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Final, Mapping

logger = logging.getLogger("rivus.mcp.artifact_tickets")

# 15 minutes (Spec 009); override in tests/dev via env.
DEFAULT_TICKET_TTL_SECONDS: Final[int] = 15 * 60
ARTIFACT_TICKET_TTL_ENV: Final[str] = "RIVUS_ARTIFACT_TICKET_TTL_S"
TICKET_ID_PREFIX: Final[str] = "tkt_"

# Chunked-fallback read bound. Kept small on purpose: chunks travel inside the
# MCP result string (base64), so a multi-megabyte chunk would recreate the
# exact in-band truncation problem tickets exist to solve.
MAX_ARTIFACT_CHUNK_BYTES: Final[int] = 256 * 1024

# In-memory bound: evict expired first, then oldest. A single account's ticket
# flood degrades only its own partition of the in-memory store, never unbounded
# global growth.
_MAX_IN_MEMORY_TICKETS: Final[int] = 10_000


class TicketError(LookupError):
    """Base class for ticket lookup/consumption failures (Spec 009)."""


class TicketNotFoundError(TicketError):
    """The ticket id is unknown (never issued or already purged)."""


class TicketExpiredError(TicketError):
    """The ticket's 15-minute window has elapsed."""


class TicketAlreadyUsedError(TicketError):
    """The ticket was already consumed by an earlier download."""


@dataclass(frozen=True)
class ArtifactTicket:
    """One issued artifact ticket.

    ``object_key`` is the fully-qualified storage key pinned at issuance (for
    example ``backtest_results/alice/wv/job/20260808_000000/timeline/equity_curve.parquet``).
    The blob itself is read from storage at download/chunk time; the ticket
    never embeds payload bytes.
    """

    ticket_id: str
    job_id: str
    artifact: str
    artifact_name: str
    user_id: str
    object_key: str
    size_bytes: int
    checksums: Mapping[str, str]
    expires_at: float
    consumed: bool = field(default=False)

    def expired(self, now: float | None = None) -> bool:
        """Return whether the ticket window has elapsed at ``now`` (defaults to now)."""
        return (time.time() if now is None else now) >= self.expires_at

    def public_dict(self) -> dict[str, Any]:
        """The wire shape returned by ``get_artifact_ticket``."""
        return {
            "job_id": self.job_id,
            "artifact": self.artifact,
            "artifact_name": self.artifact_name,
            "ticket_id": self.ticket_id,
            "size_bytes": self.size_bytes,
            "checksums": dict(self.checksums),
            "expires_at": _expires_at_iso(self.expires_at),
            "single_use": True,
        }


def _expires_at_iso(expires_at: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(expires_at, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class InMemoryArtifactTicketStore:
    """Thread-safe in-process TTL ticket store (single server instance).

    A ticket is issued live, read without consumption for the chunk fallback,
    and consumed exactly once by the HTTP download endpoint. Expired tickets
    are purged lazily on access and on issue; the store is bounded so a
    one-account ticket flood cannot grow process memory without limit.
    """

    def __init__(self, *, ttl_seconds: int = DEFAULT_TICKET_TTL_SECONDS) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be >= 1")
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._tickets: dict[str, ArtifactTicket] = {}

    def issue(
        self,
        *,
        job_id: str,
        artifact: str,
        artifact_name: str,
        user_id: str,
        object_key: str,
        size_bytes: int,
        checksums: Mapping[str, str],
        now: float | None = None,
        ttl_seconds: int | None = None,
    ) -> ArtifactTicket:
        ttl = self._ttl_seconds if ttl_seconds is None else ttl_seconds
        if ttl < 1:
            raise ValueError("ttl_seconds must be >= 1")
        ticket = ArtifactTicket(
            ticket_id=f"{TICKET_ID_PREFIX}{uuid.uuid4().hex}",
            job_id=job_id,
            artifact=artifact,
            artifact_name=artifact_name,
            user_id=user_id,
            object_key=object_key,
            size_bytes=size_bytes,
            checksums=dict(checksums),
            expires_at=(time.time() if now is None else now) + ttl,
        )
        with self._lock:
            self._evict_locked(time.time() if now is None else now)
            self._tickets[ticket.ticket_id] = ticket
        return ticket

    def get(self, ticket_id: str, *, now: float | None = None) -> ArtifactTicket | None:
        """Return a live, unconsumed ticket without consuming it; else None."""
        current = time.time() if now is None else now
        with self._lock:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                return None
            if ticket.expired(current):
                self._tickets.pop(ticket_id, None)
                return None
            if ticket.consumed:
                return None
            return ticket

    def consume(self, ticket_id: str, *, now: float | None = None) -> ArtifactTicket:
        """Atomically consume a live ticket (single-use); raises ``TicketError``."""
        current = time.time() if now is None else now
        with self._lock:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise TicketNotFoundError(f"Unknown ticket {ticket_id!r}")
            if ticket.expired(current):
                self._tickets.pop(ticket_id, None)
                raise TicketExpiredError(f"Ticket {ticket_id!r} expired")
            if ticket.consumed:
                raise TicketAlreadyUsedError(f"Ticket {ticket_id!r} already used")
            self._tickets[ticket_id] = replace_consumed(ticket)
            return self._tickets[ticket_id]

    def _evict_locked(self, now: float) -> None:
        expired = [tid for tid, t in self._tickets.items() if t.expired(now)]
        for tid in expired:
            self._tickets.pop(tid, None)
        overflow = len(self._tickets) - _MAX_IN_MEMORY_TICKETS
        if overflow > 0:
            for tid in sorted(self._tickets, key=lambda tid: self._tickets[tid].expires_at)[
                :overflow
            ]:
                self._tickets.pop(tid, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._tickets)


def replace_consumed(ticket: ArtifactTicket) -> ArtifactTicket:
    """Return a copy of ``ticket`` with ``consumed=True``."""
    return ArtifactTicket(
        ticket_id=ticket.ticket_id,
        job_id=ticket.job_id,
        artifact=ticket.artifact,
        artifact_name=ticket.artifact_name,
        user_id=ticket.user_id,
        object_key=ticket.object_key,
        size_bytes=ticket.size_bytes,
        checksums=dict(ticket.checksums),
        expires_at=ticket.expires_at,
        consumed=True,
    )


_MEMORY_STORE: InMemoryArtifactTicketStore | None = None
_MEMORY_STORE_LOCK = threading.Lock()


def _memory_store() -> InMemoryArtifactTicketStore:
    global _MEMORY_STORE
    with _MEMORY_STORE_LOCK:
        if _MEMORY_STORE is None:
            ttl = int(os.environ.get(ARTIFACT_TICKET_TTL_ENV, DEFAULT_TICKET_TTL_SECONDS))
            _MEMORY_STORE = InMemoryArtifactTicketStore(ttl_seconds=ttl)
        return _MEMORY_STORE


def issue_artifact_ticket(
    *,
    job_id: str,
    artifact: str,
    artifact_name: str,
    user_id: str,
    object_key: str,
    size_bytes: int,
    checksums: Mapping[str, str],
    now: float | None = None,
) -> ArtifactTicket:
    """Issue one single-use ticket for an artifact blob."""
    return _memory_store().issue(
        job_id=job_id,
        artifact=artifact,
        artifact_name=artifact_name,
        user_id=user_id,
        object_key=object_key,
        size_bytes=size_bytes,
        checksums=checksums,
        now=now,
    )


def get_artifact_ticket(ticket_id: str, *, now: float | None = None) -> ArtifactTicket | None:
    """Return a live, unconsumed ticket without consuming it; else None."""
    return _memory_store().get(ticket_id, now=now)


def consume_artifact_ticket(ticket_id: str, *, now: float | None = None) -> ArtifactTicket | None:
    """Atomically consume a live ticket (single-use); None when invalid."""
    try:
        return _memory_store().consume(ticket_id, now=now)
    except TicketError:
        return None


def validate_artifact_ticket(
    ticket_id: str,
    *,
    job_id: str,
    artifact: str,
    user_id: str,
    now: float | None = None,
) -> ArtifactTicket | None:
    """Chunk-path gate: live, unconsumed, bound to ``(job_id, artifact, user_id)``.

    Validation never consumes the ticket; only the HTTP download endpoint does.
    """
    ticket = get_artifact_ticket(ticket_id, now=now)
    if ticket is None:
        return None
    if ticket.job_id != job_id or ticket.artifact != artifact or ticket.user_id != user_id:
        return None
    return ticket


def reset_artifact_ticket_store() -> None:
    """Drop cached stores (test isolation)."""
    global _MEMORY_STORE
    with _MEMORY_STORE_LOCK:
        _MEMORY_STORE = None


__all__ = [
    "ARTIFACT_TICKET_TTL_ENV",
    "ArtifactTicket",
    "DEFAULT_TICKET_TTL_SECONDS",
    "InMemoryArtifactTicketStore",
    "MAX_ARTIFACT_CHUNK_BYTES",
    "TicketAlreadyUsedError",
    "TicketError",
    "TicketExpiredError",
    "TicketNotFoundError",
    "consume_artifact_ticket",
    "get_artifact_ticket",
    "issue_artifact_ticket",
    "reset_artifact_ticket_store",
    "validate_artifact_ticket",
]
