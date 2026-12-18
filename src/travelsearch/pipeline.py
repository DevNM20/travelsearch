"""Orchestrator: run the 4-stage pipeline for one or all routes.

Each stage hands a typed Pydantic model to the next; every handoff is logged to
the SQLite `events` table so a run is auditable and idempotent. The pipeline
short-circuits when the Watcher finds no deal.
"""

from __future__ import annotations

from typing import Optional, Union

from . import db
from .agents import alerter, cash_watcher, concierge, strategist, watcher
from .config import RouteConfig
from .context import AgentContext
from .models import CashDigest, Digest

AnyDigest = Union[Digest, CashDigest]


def run_award(ctx: AgentContext, route: RouteConfig) -> Optional[Digest]:
    """Award branch: Watcher → Strategist → Concierge → Alerter."""
    deal = watcher.run(ctx, route)
    if deal is None:
        db.log_event(ctx.conn, "watcher", route.id, {"result": "no_deal"})
        return None
    db.log_event(ctx.conn, "watcher", route.id, deal.model_dump())
    db.save_deal(ctx.conn, route.id, deal.dedupe_key(), deal.model_dump())

    strategy = strategist.run(ctx, deal)
    db.log_event(ctx.conn, "strategist", route.id, strategy.model_dump())

    itinerary = concierge.run(ctx, deal, strategy)
    db.log_event(ctx.conn, "concierge", route.id, itinerary.model_dump())

    digest = alerter.run(ctx, deal, strategy, itinerary)
    db.log_event(ctx.conn, "alerter", route.id,
                 {"dedupe_key": deal.dedupe_key(), "title": digest.title})
    return digest


def run_cash(ctx: AgentContext, route: RouteConfig) -> Optional[CashDigest]:
    """Cash branch: Cash-Watcher → Concierge → Alerter (no points strategy)."""
    if not route.cash.enabled:
        return None
    deal = cash_watcher.run(ctx, route)
    if deal is None:
        db.log_event(ctx.conn, "cash_watcher", route.id, {"result": "no_deal"})
        return None
    db.log_event(ctx.conn, "cash_watcher", route.id, deal.model_dump())
    db.save_deal(ctx.conn, route.id, deal.dedupe_key(), deal.model_dump())

    itinerary = concierge.run_for(ctx, route.id, route.destination)
    db.log_event(ctx.conn, "concierge", route.id, itinerary.model_dump())

    digest = alerter.run_cash(ctx, deal, itinerary)
    db.log_event(ctx.conn, "alerter", route.id,
                 {"dedupe_key": deal.dedupe_key(), "title": digest.title})
    return digest


def run_route(ctx: AgentContext, route: RouteConfig) -> list[AnyDigest]:
    """Run both branches (award + cash) for one route. Returns fired digests."""
    results: list[AnyDigest] = []
    award = run_award(ctx, route)
    if award is not None:
        results.append(award)
    cash = run_cash(ctx, route)
    if cash is not None:
        results.append(cash)
    return results


def run_all(ctx: AgentContext) -> list[AnyDigest]:
    digests: list[AnyDigest] = []
    for route in ctx.settings.routes:
        digests.extend(run_route(ctx, route))
    return digests
