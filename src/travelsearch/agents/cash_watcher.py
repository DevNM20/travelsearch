"""Cash-fare monitor: watches paid (non-award) prices on a route.

Mirrors the Watcher's design — a deterministic guardrail backed by SQLite
history — but for cash fares via Travelpayouts. Fires when a fare is at/below
your target price, or drops meaningfully below the route's historical baseline.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Optional

from .. import db
from ..config import RouteConfig
from ..context import AgentContext
from ..models import CashDeal, CashFare


def sample_dates(start: str, end: str, every_days: int, max_samples: int) -> list[str]:
    """Pick dates to probe within a window (we query one date at a time)."""
    try:
        d0 = date.fromisoformat(start[:10])
        d1 = date.fromisoformat(end[:10])
    except ValueError:
        return [start[:10]]
    step = max(1, every_days)
    out: list[str] = []
    cur = d0
    while cur <= d1 and len(out) < max_samples:
        out.append(cur.isoformat())
        cur += timedelta(days=step)
    return out


def evaluate_fare(ctx: AgentContext, route: RouteConfig, fare: CashFare) -> dict:
    """Cash guardrail verdict, computed against prior history (before recording)."""
    th = ctx.settings.thresholds
    cabin = route.cash.cabin
    baseline = db.get_cash_baseline(ctx.conn, route.id, cabin)

    fires = False
    reason = ""
    drop_pct = 0.0

    target = route.cash.max_price_usd
    if target and target > 0 and fare.price_usd <= target:
        fires = True
        reason = "under_target_price"

    if baseline and baseline > 0:
        drop_pct = max(0.0, (baseline - fare.price_usd) / baseline)
        if not fires and fare.price_usd <= baseline * (1 - th.drop_pct):
            fires = True
            reason = "cash_price_drop"

    return {"fires": fires, "reason": reason, "baseline": baseline, "drop_pct": round(drop_pct, 4)}


def _round_trip_pairs(route: RouteConfig) -> list[tuple[str, str]]:
    """The (outbound, return) date pairs to price. Always round trips.

    With an explicit return_date, price exactly that one outbound/return pair.
    Otherwise sample departures across the window and pair each with a return
    `stay_days` later, so the traveler gets a full round-trip price.
    """
    stay = route.cash.stay_days or route.trip_days or 7
    if route.cash.return_date:
        outbound = (route.date_windows[0].start[:10] if route.date_windows else "")
        return [(outbound, route.cash.return_date[:10])] if outbound else []
    pairs: list[tuple[str, str]] = []
    for dw in route.date_windows:
        for d in sample_dates(dw.start, dw.end, route.cash.sample_every_days, route.cash.max_samples):
            try:
                ret = (date.fromisoformat(d) + timedelta(days=stay)).isoformat()
            except ValueError:
                continue
            pairs.append((d, ret))
    return pairs


def _one_way(ctx: AgentContext, origin: str, destination: str, d: str, cabin: str) -> list[dict]:
    try:
        return ctx.fares.search(origin, destination, d, cabin)
    except Exception:  # noqa: BLE001 — one bad date/API hiccup must not kill the route
        return []


def _round_trip_fares(ctx: AgentContext, route: RouteConfig, dep: str, ret: str) -> list[CashFare]:
    """Round-trip fares for one (outbound, return) pair.

    Prefer a native round-trip price from the feed. When the feed has none for
    these exact dates (common on the free tier), fall back to combining the
    cheapest one-way on each leg — which guarantees we actually price the RETURN
    flight. We never return a lone one-way; booking stays a single round trip.
    """
    cabin = route.cash.cabin
    o, d = route.origin, route.destination

    # 1. Native round trip (one row prices both legs).
    try:
        native = ctx.fares.search(o, d, dep, cabin, return_date=ret)
    except Exception:  # noqa: BLE001
        native = []
    out: list[CashFare] = []
    if native:
        for x in native:
            if x["price_usd"] <= 0:
                continue
            out.append(CashFare(
                carrier=x["carrier"], price_usd=x["price_usd"], currency=x["currency"],
                price_original=x["price_original"], date=x["date"] or dep,
                return_date=x.get("return_date") or ret, cabin=cabin,
                stops=x["stops"], booking_url=x.get("deep_link", ""),
            ))
        if out:
            return out

    # 2. Fallback: combine the cheapest return one-way with each outbound one-way.
    outbound = [x for x in _one_way(ctx, o, d, dep, cabin) if x["price_usd"] > 0]
    inbound = [x for x in _one_way(ctx, d, o, ret, cabin) if x["price_usd"] > 0]
    if not outbound or not inbound:
        return []  # can't form a round trip — don't show a one-way
    back = min(inbound, key=lambda x: x["price_usd"])["price_usd"]
    for x in outbound:
        out.append(CashFare(
            carrier=x["carrier"], price_usd=x["price_usd"] + back, currency="USD",
            price_original=x["price_usd"] + back, date=dep, return_date=ret,
            cabin=cabin, stops=x["stops"], booking_url="", estimated=True,
        ))
    return out


def _collect_fares(ctx: AgentContext, route: RouteConfig) -> list[CashFare]:
    fares: list[CashFare] = []
    for dep, ret in _round_trip_pairs(route):
        fares.extend(_round_trip_fares(ctx, route, dep, ret))
    return fares


def search_with_report(ctx: AgentContext, route: RouteConfig) -> tuple[Optional[CashDeal], dict]:
    """Deterministic cash pass returning (cheapest firing deal, search stats)."""
    if not route.cash.enabled:
        return None, {"dates": 0, "fares": 0, "cheapest": 0.0, "firing": 0}

    fares = _collect_fares(ctx, route)
    firing: list[tuple[CashFare, dict]] = []
    for fare in fares:
        verdict = evaluate_fare(ctx, route, fare)
        db.record_cash_observation(ctx.conn, route.id, fare.carrier, fare.cabin, fare.date, fare.price_usd)
        if verdict["fires"]:
            firing.append((fare, verdict))

    stats = {
        "dates": len({f.date for f in fares}),
        "fares": len(fares),
        "cheapest": min((f.price_usd for f in fares), default=0.0),
        "firing": len(firing),
        "fares_list": fares,  # all fares found, so callers can show them w/o a "deal"
    }
    if not firing:
        return None, stats

    best_fare, best_verdict = min(firing, key=lambda pair: pair[0].price_usd)
    stats["cheapest_carrier"] = best_fare.carrier
    deal = CashDeal(
        route_id=route.id, origin=route.origin, destination=route.destination,
        best_fare=best_fare, fares=[f for f, _ in firing],
        baseline_price_usd=best_verdict["baseline"], drop_pct=best_verdict["drop_pct"],
        reason=best_verdict["reason"],
    )
    return deal, stats


def evaluate_route(ctx: AgentContext, route: RouteConfig) -> Optional[CashDeal]:
    """Deterministic cash-fare pass: returns the cheapest firing fare, if any."""
    return search_with_report(ctx, route)[0]


# --- LLM agent --------------------------------------------------------------

SYSTEM = """You are the Cash-Fare Watcher. For the given route, search cash
(paid) fares across its date windows, evaluate each against the guardrail (an
at/below-target price, or a real drop below the historical baseline), and submit
the single cheapest fare that fires, or submit that there is no deal.

Rules:
- Call search_cash_fares once per sampled date returned by list_sample_dates.
- Call evaluate_fare for each fare; only fares whose verdict "fires" is true are
  deals. Never override the guardrail.
- Submit the lowest-price firing fare with submit_cash_deal, else submit_no_deal."""


def run(ctx: AgentContext, route: RouteConfig) -> Optional[CashDeal]:
    if not route.cash.enabled:
        return None
    if not ctx.use_llm:
        return evaluate_route(ctx, route)

    from anthropic import beta_tool

    from ..llm import run_agent

    cabin = route.cash.cabin
    holder: dict = {"deal": None, "recorded": set()}

    @beta_tool
    def list_sample_dates() -> str:
        """List the departure dates to probe for this route."""
        dates: list[str] = []
        for dw in route.date_windows:
            dates += sample_dates(dw.start, dw.end, route.cash.sample_every_days, route.cash.max_samples)
        return json.dumps(dates)

    @beta_tool
    def search_cash_fares(departure_date: str) -> str:
        """Search cash fares for this route on one date.

        Args:
            departure_date: ISO departure date (YYYY-MM-DD).
        """
        offers = ctx.fares.search(route.origin, route.destination, departure_date, cabin)
        return json.dumps([o for o in offers if o["price_usd"] > 0])

    @beta_tool
    def evaluate_fare_tool(carrier: str, price_usd: float, date_str: str, stops: int) -> str:
        """Evaluate one cash fare against the guardrail and record it.

        Args:
            carrier: Marketing carrier code, e.g. "NH".
            price_usd: Total fare price in USD.
            date_str: ISO departure date.
            stops: Number of stops.
        """
        fare = CashFare(carrier=carrier, price_usd=price_usd, date=date_str, cabin=cabin, stops=stops)
        verdict = evaluate_fare(ctx, route, fare)
        key = (carrier, date_str, price_usd)
        if key not in holder["recorded"]:
            db.record_cash_observation(ctx.conn, route.id, carrier, cabin, date_str, price_usd)
            holder["recorded"].add(key)
        return json.dumps(verdict)

    @beta_tool
    def submit_cash_deal(
        carrier: str, price_usd: float, date_str: str, stops: int,
        baseline_price_usd: float, drop_pct: float, reason: str,
    ) -> str:
        """Submit the best firing cash fare.

        Args:
            carrier: Marketing carrier code.
            price_usd: Total fare price in USD.
            date_str: ISO departure date.
            stops: Number of stops.
            baseline_price_usd: Historical baseline price (USD).
            drop_pct: Fractional drop vs baseline (0-1).
            reason: "cash_price_drop" or "under_target_price".
        """
        fare = CashFare(carrier=carrier, price_usd=price_usd, date=date_str, cabin=cabin, stops=stops)
        holder["deal"] = CashDeal(
            route_id=route.id, origin=route.origin, destination=route.destination,
            best_fare=fare, fares=[fare], baseline_price_usd=baseline_price_usd or None,
            drop_pct=drop_pct, reason=reason,
        )
        return "cash deal recorded"

    @beta_tool
    def submit_no_deal() -> str:
        """Record that no cash fare fired the guardrail."""
        holder["deal"] = None
        return "no deal recorded"

    task = (
        f"Route {route.id}: {route.origin} -> {route.destination}, cabin={cabin}. "
        f"Target price: ${route.cash.max_price_usd or 'none'}. "
        f"Date windows: {[(w.start, w.end) for w in route.date_windows]}."
    )
    run_agent(
        model=ctx.settings.model, system=SYSTEM, task=task,
        tools=[list_sample_dates, search_cash_fares, evaluate_fare_tool, submit_cash_deal, submit_no_deal],
        max_iterations=20,
    )
    return holder["deal"]
