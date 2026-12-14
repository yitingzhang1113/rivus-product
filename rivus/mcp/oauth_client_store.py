"""Durable, per-user DynamoDB storage for promoted MCP OAuth clients (ADR-064).

The hosted MCP server's dynamically-registered clients normally live only in the
ephemeral in-memory ``_BoundedTtlStore`` (1h TTL) on ``RivusOAuthProvider``. That
store is deliberately short-lived so an anonymous ``/register`` flood self-heals,
but the MCP SDK's ``refresh_token`` grant re-authenticates the client on every
refresh (``ClientAuthenticator`` -> ``provider.get_client(client_id)``), so a
client whose ephemeral entry has expired can no longer refresh — even though its
90-day refresh token is still valid.

This module promotes a client to a DynamoDB-durable record at the one moment it
proves it is a real, authenticated caller: when it mints a refresh token. The
durable store is therefore un-floodable by anonymous registration (only a
completed login writes to it) and survives an ECS task restart / redeploy.

Schema (per-user partitioning convention, ADR-026 — identical to
``rivus.personal_access_token_store``)::

    pk = encode_user_id_for_pk(user_id)          # per-user partition
    sk = mcp-oauth-clients/{client_id}           # one item per durable client

``get_client(client_id)`` from the SDK carries no ``user_id``, so a second
index item resolves the owning user with a point read (never a global scan)::

    pk = mcp-oauth-client-index                  # fixed, server-controlled
    sk = {client_id}                             # value: {user_id, expires_at}

The index is written ONLY on promotion (an authenticated event), so it cannot be
inflated by anonymous ``/register``. Both items carry an ``expires_at`` (epoch
seconds, set to the refresh-token lifetime) enforced in-code on read.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Optional

from mcp.shared.auth import OAuthClientInformationFull

from flow_framework.v3.storage.user_partition import encode_user_id_for_pk

logger = logging.getLogger("rivus.mcp.oauth_client_store")

# Fixed, server-controlled partition holding the client_id -> user_id index.
# Not user-partitioned by design: ``get_client`` has only the client_id, so the
# index must be reachable by a single point read without a user in hand.
_CLIENT_INDEX_PARTITION = "mcp-oauth-client-index"

# Sort-key namespace for durable client records under a user's partition.
_CLIENTS_SK_PREFIX = "mcp-oauth-clients"

# Per-user cap on durable clients. Generous for genuine multi-device use while
# bounding a single-account abuse vector; combined with per-user partitioning,
# one abuser degrades only their own partition, never global onboarding. Global
# durable growth is bounded by (#users x this cap), and every write requires a
# completed login.
_MAX_DURABLE_CLIENTS_PER_USER = 50

# Per-partition DynamoDB backend cache — mirrors ``personal_access_token_store``
# (avoids rebuilding a boto3 client per call; cleared when ``RIVUS_DYNAMO_TABLE``
# changes; bounded so a long-lived multi-tenant process does not accumulate one
# backend per partition forever).
_MAX_BACKENDS = 1024
_backends: dict[str, object] = {}
_backends_table: str = ""
_backends_lock = threading.Lock()


class OAuthDurableClientCapacityError(Exception):
    """Raised when a user already holds the maximum durable OAuth clients.

    An explicit, typed capacity signal the provider maps to a proper OAuth
    error — never a bare dict or a magic return value.
    """


def _get_backend_for_partition(pk: str) -> Optional[object]:
    """Return a DynamoDB backend for partition ``pk``, or ``None`` when unset.

    ``None`` means ``RIVUS_DYNAMO_TABLE`` is not configured. Read paths treat
    that as "durable client storage unavailable" (a miss); write/promote paths
    fail loud instead (see :func:`promote_client`) so a missing table can never
    silently degrade to an in-memory store that loses clients on restart.
    """
    table = os.environ.get("RIVUS_DYNAMO_TABLE")
    if not table:
        return None
    with _backends_lock:
        global _backends_table
        if _backends_table != table:
            _backends.clear()
            _backends_table = table
        cached = _backends.get(pk)
        if cached is not None:
            return cached
        from rivus.store_factory import make_store_backend

        backend = make_store_backend(
            pk,
            table=table,
            s3_bucket=os.environ.get("RIVUS_S3_BUCKET") or "",
            region=os.environ.get("AWS_REGION") or "",
        )
        _backends[pk] = backend
        while len(_backends) > _MAX_BACKENDS:
            del _backends[next(iter(_backends))]
        return backend


def _client_sk(client_id: str) -> str:
    return f"{_CLIENTS_SK_PREFIX}/{client_id}"


def _count_live_durable_clients(backend: object, now: int) -> int:
    # Every record under this per-user sk namespace is written by this module, so
    # the shape is trusted: a missing/typeless field fails loud rather than being
    # silently defaulted (the namespace is exclusive to durable clients).
    count = 0
    for item in backend.query_prefix(  # type: ignore[attr-defined]
        f"{_CLIENTS_SK_PREFIX}/", consistent=True
    ):
        record = json.loads(item["content"])
        if int(record["expires_at"]) >= now:
            count += 1
    return count


def promote_client(
    user_id: str, client_info: OAuthClientInformationFull, expires_at_epoch: int
) -> None:
    """Promote ``client_info`` to the durable store for ``user_id``.

    Enforces the per-user cap BEFORE writing a *new* client; re-promoting an
    existing ``client_id`` overwrites in place and does not count toward growth
    (a long-running client re-mints refresh tokens repeatedly). The user record
    is written before the index item so the index never points at a missing
    record. Raises :class:`RuntimeError` when ``RIVUS_DYNAMO_TABLE`` is unset
    (fail loud — no in-memory fallback) and
    :class:`OAuthDurableClientCapacityError` when the user is at capacity.
    """
    client_id = client_info.client_id
    if not client_id:
        raise ValueError("client_id is required to promote a durable OAuth client")

    user_pk = encode_user_id_for_pk(user_id)
    user_backend = _get_backend_for_partition(user_pk)
    if user_backend is None:
        raise RuntimeError("RIVUS_DYNAMO_TABLE not set — cannot persist durable MCP OAuth clients")
    index_backend = _get_backend_for_partition(_CLIENT_INDEX_PARTITION)
    if index_backend is None:
        raise RuntimeError("RIVUS_DYNAMO_TABLE not set — cannot persist the MCP OAuth client index")

    sk = _client_sk(client_id)
    existing = user_backend.read(sk, consistent=True)  # type: ignore[attr-defined]
    if existing is None:
        now = int(time.time())
        # Soft cap: the count-then-write is not atomic (the store is
        # last-writer-wins with no CAS), so two concurrent promotions for the same
        # user can both pass at count == cap-1 and overshoot by a small margin.
        # Accepted — promotion is authenticated and per-user-partitioned, so the
        # only effect is a bounded overshoot of one user's OWN cap, never a
        # cross-user or global-onboarding impact; a hard limit would need a
        # conditional write the store does not offer.
        if _count_live_durable_clients(user_backend, now) >= _MAX_DURABLE_CLIENTS_PER_USER:
            raise OAuthDurableClientCapacityError(
                f"user {user_id!r} already holds the maximum "
                f"{_MAX_DURABLE_CLIENTS_PER_USER} durable MCP OAuth clients"
            )

    # The durable record is the JSON persistence shape (the DynamoDB
    # serialization boundary), reconstructed into a typed
    # OAuthClientInformationFull on read. The plaintext ``client_secret`` (present
    # only for confidential clients — Rivus's own clients register with
    # ``token_endpoint_auth_method="none"``) is NEVER durably persisted: unlike a
    # refresh token or PAT it cannot be stored as a keyed hash (the SDK compares it
    # verbatim), so persisting it would leave a plaintext credential in a table
    # snapshot for the refresh lifetime. Dropping it means a (hypothetical)
    # confidential client fails closed on refresh rather than exposing its secret.
    client_json = client_info.model_dump(mode="json")
    client_json.pop("client_secret", None)
    record = {
        "client_id": client_id,
        "user_id": user_id,
        "client": client_json,
        "expires_at": int(expires_at_epoch),
    }
    user_backend.write(sk, record)  # type: ignore[attr-defined]
    # The index item maps client_id -> user_id for the SDK's user-less get_client.
    index_record = {
        "client_id": client_id,
        "user_id": user_id,
        "expires_at": int(expires_at_epoch),
    }
    index_backend.write(client_id, index_record)  # type: ignore[attr-defined]
    logger.info(
        "mcp_oauth_client: promoted",
        extra={"user_id": user_id, "client_id": client_id, "expires_at": int(expires_at_epoch)},
    )


def get_durable_client_by_id(client_id: str) -> Optional[OAuthClientInformationFull]:
    """Resolve a durable client by ``client_id`` alone, or ``None``.

    Point reads only: the fixed index partition maps ``client_id`` to its owning
    ``user_id``, then the user's partition holds the full record. Expiry is
    enforced on read (both the index and the record carry ``expires_at``);
    reads are side-effect-free (lapsed rows are overwritten on the next
    promotion, not deleted on the read path). Returns ``None`` when
    ``RIVUS_DYNAMO_TABLE`` is unset so local non-Dynamo dev still boots — but any
    real promotion (only reached post-auth) fails loud, so a durable client can
    never exist without the table.
    """
    index_backend = _get_backend_for_partition(_CLIENT_INDEX_PARTITION)
    if index_backend is None:
        return None
    index_record = index_backend.read(client_id)  # type: ignore[attr-defined]
    if index_record is None:
        return None
    now = int(time.time())
    # Records under the index/client namespaces are written only by this module,
    # so their shape is trusted; expiry is enforced on read (both items carry it).
    if int(index_record["expires_at"]) < now:
        return None
    user_id = str(index_record["user_id"])

    user_backend = _get_backend_for_partition(encode_user_id_for_pk(user_id))
    if user_backend is None:
        return None
    record = user_backend.read(_client_sk(client_id))  # type: ignore[attr-defined]
    if record is None:
        return None
    if int(record["expires_at"]) < now:
        return None
    return OAuthClientInformationFull.model_validate(record["client"])


def delete_durable_client(user_id: str, client_id: str) -> None:
    """Hard-delete a promoted durable client for ``user_id`` (no-op if absent)."""
    if not client_id:
        raise ValueError("client_id is required to delete a durable OAuth client")

    user_backend = _get_backend_for_partition(encode_user_id_for_pk(user_id))
    index_backend = _get_backend_for_partition(_CLIENT_INDEX_PARTITION)
    if user_backend is None or index_backend is None:
        return

    index_record = index_backend.read(client_id, consistent=True)  # type: ignore[attr-defined]
    if index_record is not None and str(index_record["user_id"]) != user_id:
        logger.warning(
            "mcp_oauth_client: delete skipped for mismatched owner",
            extra={"user_id": user_id, "client_id": client_id},
        )
        return

    user_backend.delete(_client_sk(client_id))  # type: ignore[attr-defined]
    index_backend.delete(client_id)  # type: ignore[attr-defined]
    logger.info(
        "mcp_oauth_client: deleted",
        extra={"user_id": user_id, "client_id": client_id},
    )
