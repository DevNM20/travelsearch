"""Stage 2 — The Strategist: points & transfer optimizer.

Given a FlightDeal, finds transferable-currency → airline-program paths from a
curated ruleset, applies active transfer bonuses, computes exact point cost,
checks affordability against the user's balances, and flags alliance
sweet spots (low fuel surcharges).
"""

from __future__ import annotations

import json
import math

from ..context import AgentContext
from ..models import AwardStrategy, FlightDeal, TransferPath
from ..ruleset import active_bonus as _active_bonus
from ..ruleset import currencies as _currencies


def compute_point_cost(award_miles: int, base_ratio: float, bonus_pct: float) -> int:
    effective = base_ratio * (1 + bonus_pct)
    if effective <= 0:
        return award_miles
    return math.ceil(award_miles / effective)


def paths_for(ctx: AgentContext, program: str, award_miles: int) -> list[TransferPath]:
    """Transfer paths that can fund `award_miles` in `program`.

    Only considers currencies the traveler owns (settings.owned_currencies);
    if that list is empty, every currency in the ruleset is considered.
    """
    balances = ctx.settings.point_balances
    owned = set(ctx.settings.owned_currencies)
    out: list[TransferPath] = []
    for cur_code, cur in _currencies().items():
        if owned and cur_code not in owned:
            continue
        partner = (cur.get("partners") or {}).get(program)
        if not partner:
            continue
        base_ratio = float(partner.get("ratio", 1.0))
        bonus = _active_bonus(cur_code, program)
        points_needed = compute_point_cost(award_miles, base_ratio, bonus)
        balance = int(balances.get(cur_code, 0))
        out.append(
            TransferPath(
                from_currency=cur_code,
                from_currency_name=cur.get("name", cur_code),
                to_program=program,
                to_program_name=partner.get("name", program),
                ratio=round(base_ratio * (1 + bonus), 4),
                bonus_pct=bonus,
                points_needed=points_needed,
                affordable=balance >= points_needed,
                alliance=partner.get("alliance", ""),
                low_surcharge=bool(partner.get("low_surcharge", False)),
            )
        )
    return out


def build_strategy(ctx: AgentContext, deal: FlightDeal) -> AwardStrategy:
    """Deterministic Strategist pass."""
    opt = deal.best_option
    paths = paths_for(ctx, opt.program, opt.miles)

    # Prefer affordable paths; rank by fewest points, then low-surcharge.
    def sort_key(p: TransferPath):
        return (0 if p.affordable else 1, p.points_needed, 0 if p.low_surcharge else 1)

    paths.sort(key=sort_key)
    recommended = paths[0] if paths else None
    low_surcharge = bool(recommended and recommended.low_surcharge)
    sweet_spot = low_surcharge and opt.taxes_usd <= ctx.settings.thresholds.max_surcharge_usd / 2

    notes = []
    if recommended:
        if recommended.bonus_pct:
            notes.append(f"{int(recommended.bonus_pct * 100)}% transfer bonus applied.")
        if not recommended.affordable:
            notes.append("Not fully covered by current balances — top-up or spend needed.")
        if sweet_spot:
            notes.append("Alliance sweet spot: low fuel surcharges expected.")
    else:
        notes.append(f"No known transfer path to {opt.program} in the ruleset.")

    return AwardStrategy(
        route_id=deal.route_id,
        program=opt.program,
        cabin=opt.cabin,
        award_miles=opt.miles,
        recommended_path=recommended,
        alternative_paths=paths[1:4],
        est_surcharge_usd=opt.taxes_usd,
        sweet_spot=sweet_spot,
        notes=" ".join(notes),
    )


# --- LLM agent --------------------------------------------------------------

SYSTEM = """You are the Strategist, stage 2 of an award-travel deal pipeline.
Given an award deal (program, cabin, award miles, cash surcharge), find the
cheapest viable way to fund it from the traveler's transferable points.

Steps:
- Call get_transfer_paths for the deal's program and award miles. It returns
  every path with the effective ratio (bonuses already applied), the points
  needed, whether the balance covers it, and whether it is a low-surcharge
  path.
- Pick the best path: prefer affordable paths, then fewest points, then
  low-surcharge. Call submit_strategy with your choice.
Do not invent ratios or bonuses; use only what the tool returns."""


def run(ctx: AgentContext, deal: FlightDeal) -> AwardStrategy:
    if not ctx.use_llm:
        return build_strategy(ctx, deal)

    from anthropic import beta_tool

    from ..llm import run_agent

    holder: dict = {"strategy": None, "paths": {}}

    @beta_tool
    def get_transfer_paths(program: str, award_miles: int) -> str:
        """Return all transfer paths that can fund the award.

        Args:
            program: Award program code, e.g. "ana".
            award_miles: Award mileage cost for the cabin.
        """
        paths = paths_for(ctx, program, award_miles)
        holder["paths"] = {p.from_currency: p for p in paths}
        return json.dumps([p.model_dump() for p in paths])

    @beta_tool
    def submit_strategy(from_currency: str, sweet_spot: bool, notes: str) -> str:
        """Submit the chosen transfer path as the recommended strategy.

        Args:
            from_currency: Currency code of the chosen path (must be one returned by get_transfer_paths).
            sweet_spot: Whether this is an alliance low-surcharge sweet spot.
            notes: Short booking notes for the traveler.
        """
        paths = list(holder["paths"].values())
        chosen = holder["paths"].get(from_currency)
        others = [p for p in paths if p.from_currency != from_currency][:3]
        holder["strategy"] = AwardStrategy(
            route_id=deal.route_id,
            program=deal.best_option.program,
            cabin=deal.best_option.cabin,
            award_miles=deal.best_option.miles,
            recommended_path=chosen,
            alternative_paths=others,
            est_surcharge_usd=deal.best_option.taxes_usd,
            sweet_spot=sweet_spot,
            notes=notes,
        )
        return "strategy recorded"

    opt = deal.best_option
    task = (
        f"Deal on {deal.route_id}: program={opt.program}, cabin={opt.cabin}, "
        f"award_miles={opt.miles}, cash surcharge=${opt.taxes_usd:.0f}. "
        f"Traveler balances: {ctx.settings.point_balances}."
    )
    run_agent(
        model=ctx.settings.model, system=SYSTEM, task=task,
        tools=[get_transfer_paths, submit_strategy],
    )
    return holder["strategy"] or build_strategy(ctx, deal)
