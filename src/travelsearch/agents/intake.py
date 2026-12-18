"""Intake agent: turn a free-text request into a structured, runnable query.

Lets you just *ask* ("business class to Tokyo in March under 80k Chase points,
6 days") instead of editing config.yaml. Uses structured outputs so the parse
is schema-validated, then builds a transient RouteConfig the pipeline can run.
"""

from __future__ import annotations

from datetime import date, timedelta

from ..config import CashConfig, DateWindow, RouteConfig, Settings
from ..llm import get_client
from ..models import AskQuery

SYSTEM = """You convert a traveler's free-text flight request into a structured
query for an award/cash deal finder.

Rules:
- origin and destination MUST be IATA codes (airport or metro), e.g. Tokyo→HND,
  New York→JFK, London→LHR. If the traveler names a city, pick its main
  international airport.
- destination_city is the human name for the itinerary (e.g. "Tokyo").
- search_type: "award" if they mention points/miles only, "cash" if they mention
  paid/cash price only, otherwise "both".
- cabins: infer from the request (economy/premium/business/first); default
  ["business"] for award, ["economy"] for cash-only.
- If they give a month or rough timeframe, set start_date/end_date to that
  window (ISO dates). If none given, leave both empty.
- max_points: an award ceiling if they state one (e.g. "under 80k points" → 80000),
  else 0. max_price_usd: a cash ceiling if stated, else 0.
- neighborhoods: any areas they mention; else leave empty (the itinerary will
  use sensible defaults).
- trip_days: infer if stated, else 5.
Only output the structured fields."""


def parse_request(settings: Settings, text: str) -> AskQuery:
    """Parse free text into an AskQuery via structured outputs (one API call)."""
    client = get_client()
    resp = client.messages.parse(
        model=settings.model,
        max_tokens=2000,
        system=SYSTEM,
        messages=[{"role": "user", "content": text}],
        output_format=AskQuery,
    )
    return resp.parsed_output


def _default_window() -> tuple[str, str]:
    start = date.today() + timedelta(days=30)
    end = date.today() + timedelta(days=120)
    return start.isoformat(), end.isoformat()


def build_route(query: AskQuery) -> RouteConfig:
    """Turn a parsed query into a transient RouteConfig (id 'ASK')."""
    start, end = query.start_date, query.end_date
    if not start or not end:
        start, end = _default_window()

    want_cash = query.search_type in ("cash", "both")
    cash_cabin = query.cabins[0] if query.cabins else "economy"

    return RouteConfig(
        id="ASK",
        origin=query.origin.upper(),
        destination=query.destination.upper(),
        destination_city=query.destination_city,
        programs=[],  # empty → Watcher uses every program reachable by owned points
        cabins=query.cabins or ["business"],
        date_windows=[DateWindow(start=start, end=end)],
        neighborhoods=query.neighborhoods,
        trip_days=query.trip_days,
        award_max_points=query.max_points,
        cash=CashConfig(
            enabled=want_cash,
            cabin=cash_cabin,
            max_price_usd=query.max_price_usd,
        ),
    )
