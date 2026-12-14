"""Broker-sync adapter seam for the trade-intent outbox (ADR-045, ADR-050).

``rivus.mcp.tools_live_sync.report_strategy_execution_state`` (write path)
delegates order-event ingestion to one adapter per broker, so each broker's
snapshot shape and order-event correlation are one self-contained
implementation:

* :class:`PolymarketSyncAdapter` — the CLOB-shaped outbox (unchanged
  ingestion behavior): ``buying_power`` + token-holding positions,
  ``intent_id``-correlated order events, real ``TradeIntentStore`` ingestion
  via :meth:`ingest`.
* :class:`EquitiesSyncAdapter` — a cash-balance + share-lot broker (Robinhood).
  It fully validates the equities snapshot/order-event shape but is **paper/
  sandbox only**: it never emits a real trade intent, because the engine-side
  intent producer (``flow_framework.v3.realtime.intent_emitting_adapter`` +
  ``VenueResolver``) is Polymarket/CLOB-only today.

Intent DELIVERY (what is pending, what was superseded, whether the engine is
halted) is no longer part of this seam (ADR-050): it moved entirely to the
broker-agnostic read path (``get_trade_intents``), which never touches a
``BrokerSyncAdapter`` at all.

Hard safety boundary (ADR-045 + this change): the equities adapter has **no**
real-dollar execution path. It emits no intents, so no equities order can ever
be placed through this seam; ``LIVE_EXECUTION_BROKERS`` records the only broker
for which live intent emission exists. Live capital promotion is gated
separately in ``rivus.mcp.tools_strategy_lifecycle`` and is not reachable for
equities as a side effect of this seam.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Optional, Protocol, runtime_checkable

from rivus.trade_intent_store import TradeIntentConflict, TradeIntentStore

_logger = logging.getLogger(__name__)

BROKER_ROBINHOOD: Final[str] = "robinhood"
BROKER_IBKR: Final[str] = "ibkr"
BROKER_POLYMARKET: Final[str] = "polymarket"

# The only brokers for which a real trade-intent EMISSION path exists today.
# Equities brokers are deliberately absent — see module docstring.
LIVE_EXECUTION_BROKERS: Final[frozenset[str]] = frozenset({BROKER_POLYMARKET})

# ADR-045: order_events[].event_type values the polymarket outbox acts on.
_ORDER_EVENT_TYPE_FILL: Final[str] = "fill"
_ORDER_EVENT_TYPE_CANCEL: Final[tuple[str, ...]] = ("cancel", "cancelled", "canceled")

_EQUITIES_EMISSION_NOT_WIRED: Final[str] = (
    "Equities trade-intent emission is not wired: the engine-side intent producer "
    "is Polymarket/CLOB-only today, so no equities trade intents can be generated. "
    "This report validated the equities broker snapshot and order events but has no "
    "intents to ingest against (paper/sandbox only — no real-dollar execution path exists)."
)
_EQUITIES_EMISSION_BLOCKER_REASON: Final[str] = "equities_intent_emission_not_wired"


@dataclass(frozen=True)
class BrokerSyncBlocker:
    """A typed, loud reason a report produced no real ingestion effect.

    Distinct from a validation ``_blocked`` error (bad input): a blocker means
    the input was accepted and reconciled, but a required downstream capability
    does not exist yet. Never a silent empty pass.
    """

    reason: str
    message: str


@dataclass(frozen=True)
class IngestResult:
    """The broker-specific half of one ``report_strategy_execution_state`` call.

    The generic strategy-clock / state-version envelope is assembled by the
    caller; this carries only what the adapter's ingestion computed. Delivery
    concepts (``trade_intents``, ``halt``, ``next_action``,
    ``superseded_intent_ids``) live entirely on the read path now (ADR-050)
    and are not part of this result.
    """

    blocker: Optional[BrokerSyncBlocker] = None
    reconciliation_extra: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class BrokerSyncAdapter(Protocol):
    """One broker's snapshot shape, order-event shape, and event ingestion."""

    broker: str

    def snapshot_field_spec(self) -> tuple[str, ...]:
        """Broker-specific required ``broker_snapshot`` fields (beyond broker/as_of)."""
        ...

    def order_event_field_spec(self) -> tuple[str, ...]:
        """Broker-specific required ``order_events[]`` fields."""
        ...

    def validate_snapshot(self, snapshot: Mapping[str, object]) -> Optional[str]:
        """Return an error message when the snapshot shape is wrong, else ``None``."""
        ...

    def ingest(
        self,
        *,
        user_id: str,
        strategy_id: str,
        mode: str,
        events_payload: Sequence[object],
        now: datetime,
    ) -> IngestResult:
        """Apply order events to the outbox and run the expiry sweep."""
        ...


class PolymarketSyncAdapter:
    """CLOB-shaped trade-intent outbox ingestion (ADR-045/ADR-050).

    Snapshot carries ``buying_power`` (USDC-style) and token-holding
    ``positions``; order events correlate to intents by ``intent_id``.
    """

    broker = BROKER_POLYMARKET

    def snapshot_field_spec(self) -> tuple[str, ...]:
        return ("buying_power", "positions", "open_orders")

    def order_event_field_spec(self) -> tuple[str, ...]:
        return ("intent_id", "broker_order_id", "event_type", "occurred_at", "symbol", "side")

    def validate_snapshot(self, snapshot: Mapping[str, object]) -> Optional[str]:
        if not str(snapshot.get("buying_power", "")).strip():
            return "broker_snapshot.buying_power is required"
        if not isinstance(snapshot.get("positions"), list):
            return "broker_snapshot.positions must be a list"
        if not isinstance(snapshot.get("open_orders"), list):
            return "broker_snapshot.open_orders must be a list"
        return None

    def ingest(
        self,
        *,
        user_id: str,
        strategy_id: str,
        mode: str,
        events_payload: Sequence[object],
        now: datetime,
    ) -> IngestResult:
        import rivus.server as server

        store = server._get_trade_intent_store()
        _ingest_polymarket_order_events(store, user_id, strategy_id, mode, events_payload)
        store.expire_stale(user_id, strategy_id, mode, now)
        return IngestResult(
            reconciliation_extra={"ingested_order_event_count": len(events_payload)}
        )


class EquitiesSyncAdapter:
    """Cash-balance + share-lot broker sync (Robinhood) — paper/sandbox only.

    Validates the equities snapshot (``cash_balance`` + share-lot positions) and
    order-event shape (correlated by ``broker_order_id`` + ``symbol``/``side`` —
    equities have no Polymarket ``intent_id``/token model), and reconciles the
    reported events into a summary. This adapter has NO real-dollar execution
    path — it never has intents to ingest against.
    """

    broker = BROKER_ROBINHOOD

    def snapshot_field_spec(self) -> tuple[str, ...]:
        return ("cash_balance", "positions", "open_orders")

    def order_event_field_spec(self) -> tuple[str, ...]:
        # No intent_id: Rivus never issued an equities intent to correlate to.
        return ("broker_order_id", "event_type", "occurred_at", "symbol", "side")

    def validate_snapshot(self, snapshot: Mapping[str, object]) -> Optional[str]:
        if not str(snapshot.get("cash_balance", "")).strip():
            return "broker_snapshot.cash_balance is required"
        positions = snapshot.get("positions")
        if not isinstance(positions, list):
            return "broker_snapshot.positions must be a list"
        for index, lot in enumerate(positions):
            if not isinstance(lot, Mapping):
                return f"broker_snapshot.positions[{index}] must be a share-lot object"
            if not str(lot.get("symbol", "")).strip():
                return f"broker_snapshot.positions[{index}].symbol is required"
            if "quantity" not in lot:
                return f"broker_snapshot.positions[{index}].quantity is required"
        if not isinstance(snapshot.get("open_orders"), list):
            return "broker_snapshot.open_orders must be a list"
        return None

    def ingest(
        self,
        *,
        user_id: str,
        strategy_id: str,
        mode: str,
        events_payload: Sequence[object],
        now: datetime,
    ) -> IngestResult:
        # Reconcile reported broker order events by broker_order_id (no engine-
        # issued intent to correlate to). We only summarize — there are no
        # equities intents in the store to transition.
        reconciled_order_ids = [
            str(event.get("broker_order_id", "")).strip()
            for event in events_payload
            if isinstance(event, Mapping) and str(event.get("broker_order_id", "")).strip()
        ]
        _logger.info(
            "equities_sync_no_emission",
            extra={
                "user_id": user_id,
                "strategy_id": strategy_id,
                "mode": mode,
                "reconciled_order_event_count": len(reconciled_order_ids),
            },
        )
        return IngestResult(
            blocker=BrokerSyncBlocker(
                reason=_EQUITIES_EMISSION_BLOCKER_REASON,
                message=_EQUITIES_EMISSION_NOT_WIRED,
            ),
            reconciliation_extra={"reconciled_order_event_count": len(reconciled_order_ids)},
        )


class IbkrStubSyncAdapter:
    """IBKR — not yet implemented. Preserves the pre-adapter CLOB-shaped stub.

    Validates the legacy snapshot/order-event shape and has no intents to
    ingest against. Kept as a thin stub (not the equities adapter) because
    building the IBKR equities integration — like other unbuilt broker
    integrations — is a separate, larger effort out of scope for this change.
    """

    broker = BROKER_IBKR

    def snapshot_field_spec(self) -> tuple[str, ...]:
        return ("buying_power", "positions", "open_orders")

    def order_event_field_spec(self) -> tuple[str, ...]:
        return ("intent_id", "broker_order_id", "event_type", "occurred_at", "symbol", "side")

    def validate_snapshot(self, snapshot: Mapping[str, object]) -> Optional[str]:
        if not str(snapshot.get("buying_power", "")).strip():
            return "broker_snapshot.buying_power is required"
        if not isinstance(snapshot.get("positions"), list):
            return "broker_snapshot.positions must be a list"
        if not isinstance(snapshot.get("open_orders"), list):
            return "broker_snapshot.open_orders must be a list"
        return None

    def ingest(
        self,
        *,
        user_id: str,
        strategy_id: str,
        mode: str,
        events_payload: Sequence[object],
        now: datetime,
    ) -> IngestResult:
        return IngestResult()


_ADAPTERS: Final[dict[str, BrokerSyncAdapter]] = {
    BROKER_ROBINHOOD: EquitiesSyncAdapter(),
    BROKER_IBKR: IbkrStubSyncAdapter(),
    BROKER_POLYMARKET: PolymarketSyncAdapter(),
}


def resolve_broker_adapter(broker: str) -> Optional[BrokerSyncAdapter]:
    """Return the sync adapter for ``broker``, or ``None`` when unsupported."""
    return _ADAPTERS.get(broker)


def supported_sync_brokers() -> tuple[str, ...]:
    """Brokers with a real sync adapter (a superset of validation-only brokers)."""
    return tuple(_ADAPTERS.keys())


def _ingest_polymarket_order_events(
    store: TradeIntentStore,
    user_id: str,
    strategy_id: str,
    mode: str,
    events_payload: Sequence[object],
) -> None:
    """Apply each order event to its intent's status (ADR-045, ADR-050).

    Required-field shape was already validated before this runs. An event whose
    ``intent_id`` names an unknown intent, or whose transition the intent's
    current status does not permit, is logged and skipped rather than failing
    the whole report — one malformed/late event must not block ingestion of
    every other event.
    """
    for event in events_payload:
        if not isinstance(event, Mapping):
            continue
        intent_id = str(event.get("intent_id", "")).strip()
        event_type = str(event.get("event_type", "")).strip().lower()
        if not intent_id:
            continue
        try:
            if event_type == _ORDER_EVENT_TYPE_FILL:
                store.apply_fill_event(user_id, strategy_id, mode, intent_id, dict(event))
            elif event_type in _ORDER_EVENT_TYPE_CANCEL:
                store.apply_cancel_event(user_id, strategy_id, mode, intent_id, dict(event))
            else:
                _logger.info(
                    "trade_intent_order_event_ignored",
                    extra={"intent_id": intent_id, "event_type": event_type},
                )
        except KeyError:
            _logger.warning(
                "trade_intent_order_event_unknown_intent",
                extra={
                    "intent_id": intent_id,
                    "strategy_id": strategy_id,
                    "mode": mode,
                    "user_id": user_id,
                },
            )
        except TradeIntentConflict as exc:
            _logger.warning(
                "trade_intent_order_event_conflict",
                extra={
                    "intent_id": intent_id,
                    "strategy_id": strategy_id,
                    "mode": mode,
                    "error": str(exc),
                },
            )


def _intent_record_to_wire(record: dict[str, Any]) -> dict[str, Any]:
    """Shape a stored intent record into a self-contained execution command.

    The durable contract uses signed quantity (positive buy, negative sell).
    MCP consumers should not need to know that convention, so direction and
    absolute quantity are explicit while the signed canonical quantity is
    retained for audit/backwards compatibility. Intent emission always turns
    an executable Polymarket order into a CLOB limit price, including strategy
    market orders (which use the current bar close as a marketable limit).
    """
    quantity = Decimal(str(record["quantity"]))
    if quantity == 0:  # Defensive: TradeIntent rejects zero before persistence.
        raise ValueError(f"trade intent {record['intent_id']!r} has zero quantity")
    side = "buy" if quantity > 0 else "sell"
    limit_price = record["limit_price"]
    return {
        "intent_id": record["intent_id"],
        "status": record["status"],
        "instrument_id": record["instrument_id"],
        "side": side,
        "quantity": record["quantity"],
        "absolute_quantity": str(abs(quantity)),
        "order_type": record.get("order_type", "limit"),
        "price": limit_price,
        "limit_price": limit_price,
        "created_at": record["created_at"],
        "expires_at": record["expires_at"],
        "execution": record["execution"],
    }
