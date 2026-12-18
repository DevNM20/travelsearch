"""Stage 3 — The Concierge: hyper-local itinerary builder.

Clusters top-rated food/activities by neighborhood (so you don't zigzag), and
estimates daily food + transit budgets in local currency and live USD.
"""

from __future__ import annotations

import json
from typing import Optional

from ..config import RouteConfig
from ..context import AgentContext
from ..models import AwardStrategy, FlightDeal, Itinerary, NeighborhoodCluster, POI

# Minimal airport → (city, currency, rough daily local budget) table.
# Extend as you add routes.
_DEST_INFO = {
    "HND": ("Tokyo", "JPY", 8000, 1500),
    "NRT": ("Tokyo", "JPY", 8000, 1500),
    "TYO": ("Tokyo", "JPY", 8000, 1500),
    "LHR": ("London", "GBP", 60, 15),
    "CDG": ("Paris", "EUR", 60, 12),
    "AMS": ("Amsterdam", "EUR", 70, 15),
    "BER": ("Berlin", "EUR", 60, 12),
    "PVG": ("Shanghai", "CNY", 300, 40),
    "SHA": ("Shanghai", "CNY", 300, 40),
    "BKK": ("Bangkok", "THB", 1200, 200),
    "JFK": ("New York", "USD", 80, 15),
    "LAX": ("Los Angeles", "USD", 80, 25),
    "ATL": ("Atlanta", "USD", 70, 20),
    "STL": ("St. Louis", "USD", 60, 15),
}
_DEFAULT_INFO = ("your destination", "USD", 70, 15)


def dest_info(code: str) -> tuple[str, str, float, float]:
    return _DEST_INFO.get(code.upper(), _DEFAULT_INFO)


def _render_summary(it: Itinerary) -> str:
    lines = [f"## {it.destination} — {it.trip_days}-day plan", ""]
    for c in it.clusters:
        lines.append(f"### {c.name}")
        if c.note:
            lines.append(f"_{c.note}_")
        for p in c.pois:
            tag = "🍜" if p.category == "food" else "📍"
            rating = f" ({p.rating:.1f}★)" if p.rating else ""
            lines.append(f"- {tag} {p.name}{rating}")
        lines.append("")
    lines.append(
        f"**Daily budget:** ~{it.daily_total_local:,.0f} {it.currency} "
        f"(≈ ${it.daily_total_usd:,.0f} USD) — food {it.daily_food_local:,.0f} + "
        f"transit {it.daily_transit_local:,.0f} {it.currency}."
    )
    return "\n".join(lines)


def build_itinerary(ctx: AgentContext, deal: FlightDeal, strategy: AwardStrategy) -> Itinerary:
    """Deterministic Concierge pass for an award deal."""
    return build_itinerary_for(ctx, deal.route_id, deal.destination)


def build_itinerary_for(
    ctx: AgentContext,
    route_id: str,
    destination: str,
    *,
    destination_city: str = "",
    neighborhoods: Optional[list[str]] = None,
    trip_days: int = 0,
) -> Itinerary:
    """Deterministic itinerary using seed POIs + geocoding + live FX.

    Prefers explicit destination_city/neighborhoods/trip_days (so callers that
    reuse a single route id, like the connector, get the right city); falls back
    to the stored route only when those aren't supplied."""
    route: Optional[RouteConfig] = ctx.settings.route(route_id)
    if neighborhoods is None:
        neighborhoods = route.neighborhoods if route else []
    if not trip_days:
        trip_days = route.trip_days if route else 5
    city, currency, food_local, transit_local = dest_info(destination)
    chosen_city = destination_city or (route.destination_city if route else "")
    if chosen_city:
        city = chosen_city

    clusters: list[NeighborhoodCluster] = []
    for nb in neighborhoods:
        coords = ctx.places.geocode(f"{nb}, {city}")
        pois_raw = ctx.places.seed_pois(nb)
        pois = [
            POI(
                name=p["name"], category=p.get("category", "activity"),
                neighborhood=nb, rating=float(p.get("rating", 0.0)),
                lat=coords[0] if coords else None, lon=coords[1] if coords else None,
            )
            for p in pois_raw
        ]
        clusters.append(NeighborhoodCluster(name=nb, pois=pois, note=f"Stay local around {nb}."))

    usd_rate = ctx.fx.usd_per_unit(currency)
    daily_total_local = food_local + transit_local

    it = Itinerary(
        destination=city,
        currency=currency,
        usd_rate=usd_rate,
        clusters=clusters,
        daily_food_local=food_local,
        daily_transit_local=transit_local,
        daily_total_local=daily_total_local,
        daily_total_usd=round(daily_total_local * usd_rate, 2),
        trip_days=trip_days,
    )
    it.summary_md = _render_summary(it)
    return it


# --- LLM agent --------------------------------------------------------------

SYSTEM = """You are the Concierge, stage 3 of an award-travel deal pipeline.
Build a hyper-local itinerary for the destination, clustered by neighborhood so
the traveler doesn't zigzag across the city.

Steps:
- Use web_search to find current top-rated food spots and activities for each
  of the given neighborhoods (prefer well-reviewed, specific places).
- Call geocode for each neighborhood to anchor it.
- Call get_fx_rate for the local currency to convert budgets to USD.
- Estimate reasonable daily food and transit spend in local currency.
- Call submit_itinerary once with everything.
Keep it practical and concise. If web search yields nothing usable, rely on
well-known spots for the neighborhood."""


def run(ctx: AgentContext, deal: FlightDeal, strategy: AwardStrategy) -> Itinerary:
    return run_for(ctx, deal.route_id, deal.destination)


def run_for(ctx: AgentContext, route_id: str, destination: str) -> Itinerary:
    if not ctx.use_llm:
        return build_itinerary_for(ctx, route_id, destination)

    from anthropic import beta_tool

    from ..llm import WEB_SEARCH_TOOL, run_agent

    route = ctx.settings.route(route_id)
    neighborhoods = route.neighborhoods if route else []
    trip_days = route.trip_days if route else 5
    city, currency, _, _ = dest_info(destination)
    if route and route.destination_city:
        city = route.destination_city
    holder: dict = {"itinerary": None}

    @beta_tool
    def geocode(place: str) -> str:
        """Geocode a place name to coordinates.

        Args:
            place: Place/neighborhood name, e.g. "Shibuya, Tokyo".
        """
        coords = ctx.places.geocode(place)
        return json.dumps({"lat": coords[0], "lon": coords[1]} if coords else {})

    @beta_tool
    def get_fx_rate(currency_code: str) -> str:
        """Return how many USD one unit of the currency is worth.

        Args:
            currency_code: ISO currency code, e.g. "JPY".
        """
        return json.dumps({"usd_per_unit": ctx.fx.usd_per_unit(currency_code)})

    @beta_tool
    def submit_itinerary(
        clusters_json: str, daily_food_local: float, daily_transit_local: float,
        currency_code: str, summary: str,
    ) -> str:
        """Submit the finished itinerary.

        Args:
            clusters_json: JSON list of {"name","note","pois":[{"name","category","rating","lat","lon"}]}.
            daily_food_local: Estimated daily food spend in local currency.
            daily_transit_local: Estimated daily transit spend in local currency.
            currency_code: Local ISO currency code.
            summary: One-paragraph plain-text summary.
        """
        try:
            raw_clusters = json.loads(clusters_json)
        except json.JSONDecodeError:
            raw_clusters = []
        clusters = []
        for rc in raw_clusters:
            pois = [
                POI(
                    name=p.get("name", ""), category=p.get("category", "activity"),
                    neighborhood=rc.get("name", ""), rating=float(p.get("rating", 0.0) or 0.0),
                    lat=p.get("lat"), lon=p.get("lon"),
                )
                for p in rc.get("pois", [])
            ]
            clusters.append(
                NeighborhoodCluster(name=rc.get("name", ""), pois=pois, note=rc.get("note", ""))
            )
        usd_rate = ctx.fx.usd_per_unit(currency_code)
        total_local = daily_food_local + daily_transit_local
        it = Itinerary(
            destination=city, currency=currency_code.upper(), usd_rate=usd_rate,
            clusters=clusters, daily_food_local=daily_food_local,
            daily_transit_local=daily_transit_local, daily_total_local=total_local,
            daily_total_usd=round(total_local * usd_rate, 2), trip_days=trip_days,
        )
        it.summary_md = summary.strip() or _render_summary(it)
        holder["itinerary"] = it
        return "itinerary recorded"

    task = (
        f"Destination: {city} (airport {destination}, currency {currency}). "
        f"Neighborhoods to cluster around: {neighborhoods}. Trip length: {trip_days} days."
    )
    run_agent(
        model=ctx.settings.model, system=SYSTEM, task=task,
        tools=[WEB_SEARCH_TOOL, geocode, get_fx_rate, submit_itinerary],
        max_iterations=18,
    )
    return holder["itinerary"] or build_itinerary_for(ctx, route_id, destination)
