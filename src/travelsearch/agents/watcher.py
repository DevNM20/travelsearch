"""Stage 1 — The Watcher: award/fare monitor with a deterministic guardrail.

Searches configured routes via Seats.aero, records every observation to the
SQLite baseline history, and emits a FlightDeal only when an option clears the
guardrail (a real mileage drop past the threshold, or a newly-seen saver seat).
"""

from __future__ import annotations

import json
from typing import Optional

from .. import db
from ..config import RouteConfig
from ..context import AgentContext
from ..models import AwardOption, FlightDeal
from ..ruleset import reachable_programs

# --- Deterministic core -----------------------------------------------------


def allowed_programs(ctx: AgentContext, route: RouteConfig) -> list[str]:
    """Award programs worth searching: the route's list narrowed to programs the
    traveler can actually reach with their owned point currencies."""
    reachable = reachable_programs(ctx.settings.owned_currencies)
    if route.programs:
        return [p for p in route.programs if p in reachable]
    return sorted(reachable)


def _collect_options(ctx: AgentContext, route: RouteConfig) -> list[AwardOption]:
    programs = allowed_programs(ctx, route)
    entries: list[dict] = []
    for dw in route.date_windows:
        entries += ctx.seats.search(
            route.origin, route.destination, dw.start, dw.end, route.cabins, programs
        )
    options: list[AwardOption] = []
    for e in entries:
        options.append(
            AwardOption(
                program=e["program"],
                cabin=e["cabin"],
                date=e["date"],
                miles=e["miles"],
                taxes_usd=e["taxes_usd"],
                seats=e["seats"],
                airline=e["program"],
            )
        )
    return options


def evaluate_option(
    ctx: AgentContext, route_id: str, opt: AwardOption, award_max_points: int = 0
) -> dict:
    """Guardrail verdict for one option, computed against prior history.

    Must be called before recording the observation, so the current sighting
    doesn't become its own baseline.
    """
    th = ctx.settings.thresholds
    baseline = db.get_baseline(ctx.conn, route_id, opt.program, opt.cabin)
    seen = db.seen_before(ctx.conn, route_id, opt.program, opt.cabin)

    fires = False
    reason = ""
    drop_pct = 0.0

    over_surcharge = opt.taxes_usd > th.max_surcharge_usd

    if award_max_points and award_max_points > 0 and opt.miles <= award_max_points and not over_surcharge:
        fires = True
        reason = "under_target_points"

    if not fires and baseline is not None and baseline > 0:
        drop_pct = max(0.0, (baseline - opt.miles) / baseline)
        if not over_surcharge and opt.miles <= baseline * (1 - th.drop_pct):
            fires = True
            reason = "price_drop"

    if not fires and th.flag_new_saver_seats and opt.seats > 0 and not seen and not over_surcharge:
        fires = True
        reason = "new_saver_seat"

    return {
        "fires": fires,
        "reason": reason,
        "baseline": baseline,
        "drop_pct": round(drop_pct, 4),
        "over_surcharge": over_surcharge,
    }


def evaluate_route(ctx: AgentContext, route: RouteConfig) -> Optional[FlightDeal]:
    """Deterministic Watcher pass: returns the single best firing deal, if any."""
    options = _collect_options(ctx, route)
    firing: list[tuple[AwardOption, dict]] = []
    for opt in options:
        verdict = evaluate_option(ctx, route.id, opt, route.award_max_points)
        db.record_observation(
            ctx.conn, route.id, opt.program, opt.cabin, opt.date,
            opt.miles, opt.taxes_usd, opt.seats,
        )
        if verdict["fires"]:
            firing.append((opt, verdict))

    if not firing:
        return None

    best_opt, best_verdict = min(firing, key=lambda pair: pair[0].miles)
    return FlightDeal(
        route_id=route.id,
        origin=route.origin,
        destination=route.destination,
        best_option=best_opt,
        options=[o for o, _ in firing],
        baseline_miles=best_verdict["baseline"],
        drop_pct=best_verdict["drop_pct"],
        reason=best_verdict["reason"],
    )


# --- LLM agent --------------------------------------------------------------

SYSTEM = """You are the Watcher, stage 1 of an award-travel deal pipeline.
Your job: for the given route, search award availability across its date
windows, evaluate each option against the historical baseline guardrail, and
submit the single best deal that fires (lowest miles among firing options), or
submit that there is no deal.

Rules:
- Call search_award_availability once per date window.
- Call evaluate_option for every option returned; only options whose verdict
  "fires" is true are deals. Never override the guardrail yourself.
- If one or more options fire, call submit_deal with the lowest-miles firing
  option. Otherwise call submit_no_deal.
Work efficiently and stop once you have submitted."""


def run(ctx: AgentContext, route: RouteConfig) -> Optional[FlightDeal]:
    if not ctx.use_llm:
        return evaluate_route(ctx, route)

    from anthropic import beta_tool

    from ..llm import run_agent

    holder: dict = {"deal": None, "recorded": set()}

    programs = allowed_programs(ctx, route)

    @beta_tool
    def search_award_availability(start_date: str, end_date: str) -> str:
        """Search award availability for this route within a date window.

        Args:
            start_date: ISO start date (YYYY-MM-DD).
            end_date: ISO end date (YYYY-MM-DD).
        """
        entries = ctx.seats.search(
            route.origin, route.destination, start_date, end_date, route.cabins, programs
        )
        return json.dumps(entries)

    @beta_tool
    def evaluate_option_tool(
        program: str, cabin: str, date: str, miles: int, taxes_usd: float, seats: int
    ) -> str:
        """Evaluate one award option against the baseline guardrail and record it.

        Args:
            program: Award program code, e.g. "ana".
            cabin: Cabin, e.g. "business".
            date: ISO date the seat is available.
            miles: Award mileage cost.
            taxes_usd: Cash taxes/surcharges in USD.
            seats: Remaining saver seats.
        """
        opt = AwardOption(
            program=program, cabin=cabin, date=date, miles=miles,
            taxes_usd=taxes_usd, seats=seats, airline=program,
        )
        verdict = evaluate_option(ctx, route.id, opt, route.award_max_points)
        key = (program, cabin, date, miles)
        if key not in holder["recorded"]:
            db.record_observation(
                ctx.conn, route.id, program, cabin, date, miles, taxes_usd, seats
            )
            holder["recorded"].add(key)
        return json.dumps(verdict)

    @beta_tool
    def submit_deal(
        program: str, cabin: str, date: str, miles: int, taxes_usd: float,
        seats: int, baseline_miles: int, drop_pct: float, reason: str,
    ) -> str:
        """Submit the best firing deal for this route.

        Args:
            program: Award program code.
            cabin: Cabin.
            date: ISO date.
            miles: Award mileage cost.
            taxes_usd: Cash taxes/surcharges in USD.
            seats: Remaining saver seats.
            baseline_miles: Historical baseline miles for this program/cabin.
            drop_pct: Fractional drop vs baseline (0-1).
            reason: "price_drop" or "new_saver_seat".
        """
        opt = AwardOption(
            program=program, cabin=cabin, date=date, miles=miles,
            taxes_usd=taxes_usd, seats=seats, airline=program,
        )
        holder["deal"] = FlightDeal(
            route_id=route.id, origin=route.origin, destination=route.destination,
            best_option=opt, options=[opt], baseline_miles=baseline_miles or None,
            drop_pct=drop_pct, reason=reason,
        )
        return "deal recorded"

    @beta_tool
    def submit_no_deal() -> str:
        """Record that no option fired the guardrail for this route."""
        holder["deal"] = None
        return "no deal recorded"

    task = (
        f"Route {route.id}: {route.origin} -> {route.destination}. "
        f"Programs (only ones the traveler can reach with their points): {programs}. "
        f"Cabins: {route.cabins}. "
        f"Date windows: {[(w.start, w.end) for w in route.date_windows]}."
    )
    run_agent(
        model=ctx.settings.model, system=SYSTEM, task=task,
        tools=[search_award_availability, evaluate_option_tool, submit_deal, submit_no_deal],
    )
    return holder["deal"]
