"""MCP server: exposes TravelSearch as a connector your Claude app can drive.

Your Claude app is the orchestrator (the "brain"), so no paid API key is needed
here. This server just provides free tools: onboarding, profile, and cash-fare
search that narrates what each named agent did.

Run locally:  travelsearch serve
Deployed, add the URL as a custom connector in Claude (web/desktop); it syncs to
mobile. Protect it with CONNECTOR_TOKEN (sent as `Authorization: Bearer <token>`).
"""

from __future__ import annotations

import os
import threading
from typing import Optional

from mcp.server.mcpserver import MCPServer

from . import service

# Prevents overlapping background deal sweeps (one at a time).
_WATCH_LOCK = threading.Lock()

INSTRUCTIONS = """TravelSearch finds cheap cash flights and plans the trip.

First run: if show_profile reports no profile, walk the traveler through
get_onboarding_questions one at a time, then call save_profile with their
answers. After that, use their saved preferences as defaults.

To search, call search_flights with at least a destination. Every search is a
ROUND TRIP — never offer a one-way. When the traveler gives two dates (e.g.
"LAX Jan 17-24"), pass when_start as the departure and return_date as the return.
For a flexible trip, pass when_start/when_end as the departure window and
trip_days as the stay length. Relay the per-agent narration it returns (each
named agent reports what it did) and the deal details.
ALWAYS include the actual booking links from the result verbatim — the Google
Flights "compare" link and the "book direct on <airline>" link for each flight —
as clickable markdown links. Never drop or summarize them away; the traveler
needs them to book. The traveler can rename agents with set_agent_names.
Points/award search is off in the free plan; say so if they ask for points.

A background watcher checks saved routes on a schedule and DMs deals. To view it,
call show_watch_routes. To change it, call show_watch_routes, apply the traveler's
edit to that list, pass the full new list to preview_watch_routes, and give them
the value it returns to paste into Render (the server can't set env vars itself)."""

mcp = MCPServer("TravelSearch", instructions=INSTRUCTIONS)


@mcp.tool()
def get_onboarding_questions() -> str:
    """Return the onboarding questions to ask a new traveler, in order."""
    return "\n".join(f"{i}. {q}" for i, q in enumerate(service.questions(), 1))


@mcp.tool()
def show_profile() -> str:
    """Show the traveler's saved profile (or say none exists yet)."""
    with service.session() as ctx:
        if not service.profile_exists(ctx):
            return "No profile yet. Run onboarding: ask get_onboarding_questions, then save_profile."
        return service.get_profile(ctx).summary()


@mcp.tool()
def save_profile(
    home_airports: Optional[list[str]] = None,
    party: Optional[str] = None,
    seats: Optional[int] = None,
    pay_pref: Optional[str] = None,
    cabin: Optional[str] = None,
    nonstop_only: Optional[bool] = None,
    budget_cash_usd: Optional[float] = None,
    budget_points: Optional[int] = None,
    cards: Optional[list[str]] = None,
    loyalty_programs: Optional[list[str]] = None,
    current_destinations: Optional[list[str]] = None,
    dream_destinations: Optional[list[str]] = None,
    date_flexibility: Optional[str] = None,
    trip_days: Optional[int] = None,
    want_hotel: Optional[bool] = None,
    hotel_vibe: Optional[str] = None,
    hotel_min_rating: Optional[float] = None,
    hotel_budget_night_usd: Optional[float] = None,
    hotel_loyalty: Optional[list[str]] = None,
    alert_min_drop_pct: Optional[float] = None,
    alert_frequency: Optional[str] = None,
    quiet_hours: Optional[str] = None,
    discord_user_id: Optional[str] = None,
    team_name: Optional[str] = None,
) -> str:
    """Create or update the traveler profile. Only pass the fields you have;
    omitted fields keep their current value."""
    updates = {k: v for k, v in locals().items() if v is not None}
    with service.session() as ctx:
        profile = service.save_profile(ctx, updates)
        return "Saved.\n\n" + profile.summary()


@mcp.tool()
def set_agent_names(
    team: Optional[str] = None,
    scout: Optional[str] = None,
    banker: Optional[str] = None,
    concierge: Optional[str] = None,
    herald: Optional[str] = None,
) -> str:
    """Name the team and/or rename the four agents (search=scout, points=banker,
    itinerary=concierge, alerts=herald). Pass only what you want to change."""
    names = {k: v for k, v in {"scout": scout, "banker": banker,
                               "concierge": concierge, "herald": herald}.items() if v}
    with service.session() as ctx:
        if team:
            service.save_profile(ctx, {"team_name": team})
        profile = service.set_agent_names(ctx, names)
        return (f"Team: {profile.team_name}. Agents: "
                + ", ".join(f"{k}={v}" for k, v in profile.agent_names.items()))


@mcp.tool()
def search_flights(
    destination: str,
    origin: str = "",
    destination_city: str = "",
    cabin: str = "",
    when_start: str = "",
    when_end: str = "",
    return_date: str = "",
    max_price_usd: Optional[float] = None,
    trip_days: int = 0,
    notify: bool = True,
) -> str:
    """Search cheap ROUND-TRIP cash flights to a destination and plan the trip.

    Every search is a round trip (never one-way). destination/origin are city
    names or IATA codes; dates are ISO (YYYY-MM-DD).

    - Specific trip (e.g. "LAX Jan 17-24"): pass when_start as the DEPARTURE
      date and return_date as the RETURN date. Prices that exact round trip.
    - Flexible departure: pass when_start/when_end as the earliest/latest
      departure and trip_days as the stay length; each departure is paired with
      a return trip_days later.
    - Omit all dates to use a default upcoming window. Profile defaults fill
      anything omitted. Returns a per-agent narrated report plus the fares.
    """
    with service.session() as ctx:
        return service.search_cash(
            ctx, destination=destination, origin=origin, destination_city=destination_city,
            cabin=cabin, when_start=when_start, when_end=when_end, return_date=return_date,
            max_price_usd=max_price_usd, trip_days=trip_days, notify=notify,
        )


@mcp.tool()
def show_watch_routes() -> str:
    """Show the routes the background watcher automatically checks on a schedule."""
    with service.session() as ctx:
        return service.watch_routes_summary(ctx)


@mcp.tool()
def preview_watch_routes(watch_routes: str) -> str:
    """Validate a proposed watch list and return the exact WATCH_ROUTES value to
    paste into Render. Format: comma-separated "ORIGIN-DEST[:MAXUSD][:City]", e.g.
    "JFK-CDG:550:Paris,JFK-HND:1000:Tokyo". To change the list, first call
    show_watch_routes, apply the traveler's change to it, then pass the full new
    list here. The server can't write env vars, so the traveler pastes the result
    into Render; the value this returns is ready to paste as-is."""
    return service.preview_watch_routes(watch_routes)


def _auth_app(token: Optional[str]):
    """Wrap the streamable-HTTP app with a /health route and a bearer-token gate."""
    from starlette.responses import JSONResponse, PlainTextResponse

    from mcp.server.transport_security import TransportSecuritySettings

    # The bearer token below (plus HTTPS on the host) is our access control, so
    # the transport's localhost-only DNS-rebinding guard would just block the
    # public host Claude's cloud connects through. Allow configured hosts, or
    # disable the guard entirely when none are listed.
    allowed = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(allowed),
        allowed_hosts=allowed,
        allowed_origins=["*"] if not allowed else [f"https://{h}" for h in allowed],
    )
    app = mcp.streamable_http_app(transport_security=security)

    async def health(_request):
        return PlainTextResponse("ok")

    app.add_route("/health", health, methods=["GET"])

    async def run_watch_route(request):
        """Trigger the deal sweep. Returns instantly; sweep runs in the
        background so a slow scheduler/cold start can't time it out.
        Add ?wait=1 to run synchronously and get the summary (for testing).
        """
        import threading

        from starlette.concurrency import run_in_threadpool

        from . import service

        def _do() -> str:
            if not _WATCH_LOCK.acquire(blocking=False):
                return "watch already running"
            try:
                with service.session() as ctx:
                    return service.run_watch(ctx)
            finally:
                _WATCH_LOCK.release()

        if request.query_params.get("wait"):
            return PlainTextResponse(await run_in_threadpool(_do))
        threading.Thread(target=_do, daemon=True).start()
        return PlainTextResponse("watch started", status_code=202)

    app.add_route("/run-watch", run_watch_route, methods=["GET", "POST"])

    if not token:
        return app

    from starlette.middleware.base import BaseHTTPMiddleware

    class BearerAuth(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            if request.url.path.rstrip("/") in ("", "/health"):
                return await call_next(request)
            # Accept the token either as a bearer header or a ?token= query
            # param, since some connector UIs only let you paste a URL.
            header = request.headers.get("Authorization", "")
            via_header = header == f"Bearer {token}"
            via_query = request.query_params.get("token") == token
            if not (via_header or via_query):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await call_next(request)

    app.add_middleware(BearerAuth)
    return app


def serve(host: str = "0.0.0.0", port: Optional[int] = None, token: Optional[str] = None) -> None:
    """Run the MCP server over HTTP (for local use or deployment)."""
    import uvicorn

    port = port or int(os.environ.get("PORT", "8000"))
    token = token if token is not None else os.environ.get("CONNECTOR_TOKEN")
    print(f"[serve] TravelSearch MCP on http://{host}:{port}/mcp "
          f"(auth: {'on' if token else 'off'})")
    uvicorn.run(_auth_app(token), host=host, port=port)
