"""Durable, per-user DynamoDB storage for MCP OAuth refresh grants (ADR-064).

A refresh grant outlives the 30-day access JWT so a long-running executor can
mint a fresh access token instead of dying when the access token expires. The
grant used to live only in an in-memory ``_BoundedTtlStore`` on
``RivusOAuthProvider``, so a durable client whose refresh token died on redeploy
was still only a half-fix. This module persists the grant to DynamoDB, per-user
partitioned, mirroring :mod:`rivus.personal_access_token_store`.

Only a keyed HMAC-SHA256 hash of the secret is ever persisted — never the
plaintext refresh token. The plaintext is returned once, at issue, and is
self-locating so verification resolves the owning user without a global scan.

Schema::

    pk = encode_user_id_for_pk(user_id)      # per-user partition
    sk = mcp-oauth-refresh/{token_id}        # one item per refresh grant

Self-locating token format (mirrors the PAT token)::

    rivus_refresh_<user_ref>_<secret>

``<user_ref>`` is ``user_id.encode("utf-8").hex()`` (hex has no ``_`` so the
``partition("_")`` split is unambiguous) and ``<secret>`` is CSPRNG material.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

from flow_framework.v3.storage.user_partition import encode_user_id_for_pk
from rivus.personal_access_token_store import _hash_secret

logger = logging.getLogger("rivus.mcp.oauth_refresh_store")

REFRESH_TOKEN_PREFIX = "rivus_refresh_"

# Sort-key namespace for per-user refresh-grant records under the partition.
_REFRESH_SK_PREFIX = "mcp-oauth-refresh"

# CSPRNG secret length (bytes of entropy) for ``secrets.token_urlsafe``.
_SECRET_ENTROPY_BYTES = 32
# Length (hex chars) of a generated token_id.
_TOKEN_ID_BYTES = 16

# Per-user cap on stored refresh grants (ADR-064), mirroring the durable-client
# store's ``_MAX_DURABLE_CLIENTS_PER_USER``. Single-use rotation keeps a normal
# client at ~1 live grant, but a fresh browser ``authorize → login → exchange``
# mints a new grant WITHOUT superseding prior ones, so without a cap an
# authenticated user could grow their own partition unbounded (degrading the
# ``load_grant`` scan and storage cost). On a new mint that would exceed the cap,
# the oldest grants are evicted (by ``expires_at``, which is monotonic in
# creation time since the TTL is constant) so the write path is bounded without
# ever rejecting the caller's current mint. The bound is per-user-partitioned, so
# it only ever constrains the acting user, never global onboarding.
_MAX_REFRESH_GRANTS_PER_USER = 100

# Per-user DynamoDB backend cache keyed by encoded partition — mirrors
# ``personal_access_token_store`` (rebuilt when ``RIVUS_DYNAMO_TABLE`` changes;
# bounded so a multi-tenant process does not accumulate one backend per user).
_MAX_USER_BACKENDS = 1024
_user_backends: dict[str, object] = {}
_user_backends_table: str = ""
_user_backends_lock = threading.Lock()


@dataclass(frozen=True)
class RefreshGrant:
    """A resolved, live refresh grant bound to a user and client.

    Carries ``token_id`` so rotation can delete the presented grant by key
    without re-scanning the partition.
    """

    token_id: str
    user_id: str
    client_id: str
    scopes: tuple[str, ...]
    expires_at: int


def _get_backend_for_user(user_id: str) -> Optional[object]:
    """Return a per-user DynamoDB backend, or ``None`` when DynamoDB is unset."""
    table = os.environ.get("RIVUS_DYNAMO_TABLE")
    if not table:
        return None
    enc = encode_user_id_for_pk(user_id)
    with _user_backends_lock:
        global _user_backends_table
        if _user_backends_table != table:
            _user_backends.clear()
            _user_backends_table = table
        cached = _user_backends.get(enc)
        if cached is not None:
            return cached
        from rivus.store_factory import make_store_backend

        backend = make_store_backend(
            enc,
            table=table,
            s3_bucket=os.environ.get("RIVUS_S3_BUCKET") or "",
            region=os.environ.get("AWS_REGION") or "",
        )
        _user_backends[enc] = backend
        while len(_user_backends) > _MAX_USER_BACKENDS:
            del _user_backends[next(iter(_user_backends))]
        return backend


def _sk(token_id: str) -> str:
    return f"{_REFRESH_SK_PREFIX}/{token_id}"


def _encode_user_ref(user_id: str) -> str:
    return user_id.encode("utf-8").hex()


def _parse_raw_token(raw_token: str) -> Optional[tuple[str, str]]:
    """Parse ``rivus_refresh_<user_ref>_<secret>`` → ``(user_id, secret)`` or ``None``."""
    if not raw_token.startswith(REFRESH_TOKEN_PREFIX):
        return None
    body = raw_token[len(REFRESH_TOKEN_PREFIX) :]
    user_ref, sep, secret = body.partition("_")
    if not sep or not user_ref or not secret:
        return None
    try:
        user_id = bytes.fromhex(user_ref).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if not user_id:
        return None
    return user_id, secret


def _evict_to_capacity(backend: object, user_id: str) -> None:
    """Evict oldest grants so a subsequent single mint stays within the cap.

    Reads the user's grants and, if adding one more would exceed
    ``_MAX_REFRESH_GRANTS_PER_USER``, hard-deletes the oldest (smallest
    ``expires_at``) grants until the partition has room. Bounds the per-user
    partition without ever rejecting the caller's current mint. Records under this
    per-user sk namespace are written only by this module, so their shape is
    trusted.
    """
    grants: list[tuple[int, str]] = []
    for item in backend.query_prefix(f"{_REFRESH_SK_PREFIX}/", consistent=True):  # type: ignore[attr-defined]
        record = json.loads(item["content"])
        grants.append((int(record["expires_at"]), str(record["token_id"])))
    overflow = len(grants) - (_MAX_REFRESH_GRANTS_PER_USER - 1)
    if overflow <= 0:
        return
    grants.sort()  # oldest expiry (== oldest creation) first
    for _expires_at, token_id in grants[:overflow]:
        backend.delete(_sk(token_id))  # type: ignore[attr-defined]
        logger.info(
            "mcp_oauth_refresh: evicted_over_cap",
            extra={"user_id": user_id, "token_id": token_id},
        )


def issue_refresh_token(
    user_id: str, client_id: str, scopes: tuple[str, ...], expires_at_epoch: int
) -> str:
    """Mint, persist, and return a self-locating refresh token for ``user_id``.

    Persists only the keyed hash of the secret. Raises :class:`RuntimeError`
    when ``RIVUS_DYNAMO_TABLE`` is unset (fail loud — no in-memory fallback that
    would lose the grant on restart).
    """
    backend = _get_backend_for_user(user_id)
    if backend is None:
        raise RuntimeError("RIVUS_DYNAMO_TABLE not set — cannot persist MCP OAuth refresh tokens")
    _evict_to_capacity(backend, user_id)
    token_id = secrets.token_hex(_TOKEN_ID_BYTES)
    secret = secrets.token_urlsafe(_SECRET_ENTROPY_BYTES)
    raw_token = f"{REFRESH_TOKEN_PREFIX}{_encode_user_ref(user_id)}_{secret}"
    # The record is the JSON persistence shape (the DynamoDB serialization
    # boundary), reconstructed into a typed RefreshGrant on read. Only the keyed
    # hash of the secret is stored — never the plaintext refresh token.
    record = {
        "token_id": token_id,
        "token_hash": _hash_secret(secret),
        "user_id": user_id,
        "client_id": client_id,
        "scopes": list(scopes),
        "expires_at": int(expires_at_epoch),
    }
    backend.write(_sk(token_id), record)  # type: ignore[attr-defined]
    logger.info(
        "mcp_oauth_refresh: issued",
        extra={"user_id": user_id, "client_id": client_id, "token_id": token_id},
    )
    return raw_token


def load_grant(client_id: str, raw_token: str) -> Optional[RefreshGrant]:
    """Resolve a raw refresh token to its live grant, or ``None``.

    Parses the self-locating token to the owning user, loads that user's
    partition, constant-time compares the hashed secret, and enforces the
    client binding and expiry. Never raises for a bad or foreign token.
    """
    parsed = _parse_raw_token(raw_token)
    if parsed is None:
        return None
    user_id, secret = parsed
    backend = _get_backend_for_user(user_id)
    if backend is None:
        return None
    computed = _hash_secret(secret)
    now = int(time.time())
    # Records under this per-user sk namespace are written only by this module,
    # so their shape is trusted; the constant-time hash compare selects the row,
    # then the client binding and expiry are enforced (single-use rotation is the
    # caller's responsibility via ``rotate_refresh_token``).
    for item in backend.query_prefix(  # type: ignore[attr-defined]
        f"{_REFRESH_SK_PREFIX}/", consistent=True
    ):
        record = json.loads(item["content"])
        if not hmac.compare_digest(computed, str(record["token_hash"])):
            continue
        if record["client_id"] != client_id:
            return None
        expires_at = int(record["expires_at"])
        if expires_at < now:
            return None
        return RefreshGrant(
            token_id=str(record["token_id"]),
            user_id=user_id,
            client_id=str(record["client_id"]),
            scopes=tuple(str(s) for s in record["scopes"]),
            expires_at=expires_at,
        )
    return None


def rotate_refresh_token(grant: RefreshGrant, expires_at_epoch: int) -> str:
    """Issue+persist a replacement refresh token, THEN delete the presented one.

    AC8 no-strand invariant (PR #816 FIX 1): if issuing the replacement raises
    (e.g. ``RIVUS_DYNAMO_TABLE`` unset), the presented grant is left intact so
    the client can retry with it rather than being stranded mid-run. Returns the
    new raw token.
    """
    replacement = issue_refresh_token(
        grant.user_id, grant.client_id, grant.scopes, expires_at_epoch
    )
    _delete_by_token_id(grant.user_id, grant.token_id)
    return replacement


def revoke_by_token_id(user_id: str, token_id: str) -> None:
    """Hard-delete a refresh grant by its ``token_id`` (single-partition)."""
    _delete_by_token_id(user_id, token_id)


def revoke_refresh_token(raw_token: str) -> None:
    """Hard-delete the refresh grant a raw token resolves to (a no-op if absent)."""
    parsed = _parse_raw_token(raw_token)
    if parsed is None:
        return
    user_id, secret = parsed
    backend = _get_backend_for_user(user_id)
    if backend is None:
        return
    computed = _hash_secret(secret)
    for item in backend.query_prefix(  # type: ignore[attr-defined]
        f"{_REFRESH_SK_PREFIX}/", consistent=True
    ):
        record = json.loads(item["content"])
        if hmac.compare_digest(computed, str(record["token_hash"])):
            _delete_by_token_id(user_id, str(record["token_id"]))
            return


def _delete_by_token_id(user_id: str, token_id: str) -> None:
    backend = _get_backend_for_user(user_id)
    if backend is None:
        return
    backend.delete(_sk(token_id))  # type: ignore[attr-defined]
    logger.info(
        "mcp_oauth_refresh: revoked",
        extra={"user_id": user_id, "token_id": token_id},
    )
