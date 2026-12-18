"""Service layer: the actual work behind the connector tools.

Separated from the MCP transport (server.py) so it can be unit-tested directly.
Orchestrates the named agents for a cash search and narrates what each one did,
using the traveler's custom agent names.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta
from typing import Iterator, Optional

from . import db
from .agents import alerter, cash_watcher, concierge
from .config import CashConfig, DateWindow, RouteConfig, Settings, load_settings
from .context import AgentContext
from .models import CashDeal
from .profile import TravelerProfile, onboarding_questions


@contextmanager
def session(settings: Optional[Settings] = None) -> Iterator[AgentContext]:
    """Build a fresh context (own DB connection) for one request."""
    settings = settings or load_settings()
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    ctx = AgentContext.build(settings, conn, use_llm=False)  # Claude app is the brain
    try:
        yield ctx
    finally:
        conn.close()


# --- Profile ---------------------------------------------------------------


def get_profile(ctx: AgentContext) -> TravelerProfile:
    data = db.load_profile_data(ctx.conn)
    return TravelerProfile(**data) if data else TravelerProfile()


def profile_exists(ctx: AgentContext) -> bool:
    return db.load_profile_data(ctx.conn) is not None


def save_profile(ctx: AgentContext, updates: dict) -> TravelerProfile:
    """Merge `updates` into the stored profile (create if none) and persist."""
    current = db.load_profile_data(ctx.conn) or {}
    current.update({k: v for k, v in updates.items() if v is not None})
    profile = TravelerProfile(**current)  # validate
    db.save_profile_data(ctx.conn, profile.model_dump())
    return profile


def set_agent_names(ctx: AgentContext, names: dict) -> TravelerProfile:
    profile = get_profile(ctx)
    merged = dict(profile.agent_names)
    for key, value in names.items():
        if key in merged and value:
            merged[key] = value
    return save_profile(ctx, {"agent_names": merged})


def questions() -> list[str]:
    return onboarding_questions()


# --- Search (cash) ---------------------------------------------------------


def _default_window(days_out: int = 30, span: int = 90) -> tuple[str, str]:
    start = date.today() + timedelta(days=days_out)
    return start.isoformat(), (start + timedelta(days=span)).isoformat()


def _build_route(profile: TravelerProfile, *, origin, destination, destination_city,
                 cabin, when_start, when_end, max_price_usd, trip_days, neighborhoods,
                 return_date="") -> RouteConfig:
    origin = (origin or (profile.home_airports[0] if profile.home_airports else "")).upper()
    stay = trip_days or profile.trip_days or 7
    # An explicit return date pins a single departure day — don't let a missing
    # when_end drag both dates to the default window.
    if return_date and when_start and not when_end:
        when_end = when_start
    if not when_start or not when_end:
        when_start, when_end = _default_window()
    return RouteConfig(
        id="ASK",
        origin=origin,
        destination=(destination or "").upper(),
        destination_city=destination_city or "",
        programs=[],
        cabins=[cabin or profile.cabin],
        date_windows=[DateWindow(start=when_start, end=when_end)],
        neighborhoods=neighborhoods or [],
        trip_days=stay,
        cash=CashConfig(
            enabled=True,
            cabin=cabin or profile.cabin,
            max_price_usd=max_price_usd if max_price_usd is not None else profile.budget_cash_usd,
            return_date=return_date or "",
            stay_days=stay,
        ),
    )


def search_cash(
    ctx: AgentContext,
    *,
    destination: str,
    origin: str = "",
    destination_city: str = "",
    cabin: str = "",
    when_start: str = "",
    when_end: str = "",
    return_date: str = "",
    max_price_usd: Optional[float] = None,
    trip_days: int = 0,
    neighborhoods: Optional[list[str]] = None,
    notify: bool = True,
) -> str:
    """Run the cash pipeline and return a per-agent narrated report (Markdown)."""
    profile = get_profile(ctx)
    p_scout, p_banker, p_conc, p_herald = (
        profile.agent("scout"), profile.agent("banker"),
        profile.agent("concierge"), profile.agent("herald"),
    )

    if not destination:
        return "I need a destination (city or airport) to search."

    route = _build_route(
        profile, origin=origin, destination=destination, destination_city=destination_city,
        cabin=cabin, when_start=when_start, when_end=when_end, max_price_usd=max_price_usd,
        trip_days=trip_days, neighborhoods=neighborhoods, return_date=return_date,
    )
    if not route.origin:
        return ("I don't know your home airport yet — tell me where you fly from "
                "(or include it in the request), and I'll search.")

    lines: list[str] = []
    target = route.cash.max_price_usd

    # 🔭 Scout — search cash fares
    deal, stats = cash_watcher.search_with_report(ctx, route)
    scope = f"{stats['dates']} date(s) on {route.origin}→{route.destination}"
    if stats["fares"]:
        cheap = f"cheapest ${stats['cheapest']:,.0f}"
        cheap += f" on {stats.get('cheapest_carrier', '?')}" if deal else ""
        lines.append(f"🔭 **{p_scout}** searched {scope} → {stats['fares']} fares, {cheap}.")
    else:
        lines.append(f"🔭 **{p_scout}** searched {scope} → no fares returned "
                     f"(check the route/dates, or Travelpayouts coverage).")

    lines.append(f"💳 **{p_banker}** is on standby — points search is off in the free plan "
                 f"(flip it on later with an award key).")

    # No fares at all from the provider → nothing to show.
    if not stats.get("fares_list"):
        lines.append(f"🗺️ **{p_conc}** has nothing to plan — no fares came back for these dates.")
        lines.insert(0, f"🧭 **Team {profile.team_name}** — no fares found for "
                        f"{route.origin}→{route.destination}.\n")
        return "\n".join(lines)

    # We found fares. Always show them (with links). A "deal" (beat the target or
    # dropped vs baseline) is additionally DM'd; a plain result is shown, not DM'd.
    is_deal = deal is not None
    if is_deal:
        result = deal
    else:
        fares_list = stats["fares_list"]
        best = min(fares_list, key=lambda f: f.price_usd)
        result = CashDeal(
            route_id=route.id, origin=route.origin, destination=route.destination,
            best_fare=best, fares=fares_list, reason="found",
        )

    # 🗺️ Concierge — itinerary (pass the city explicitly; route id is shared)
    itinerary = concierge.build_itinerary_for(
        ctx, route.id, route.destination,
        destination_city=route.destination_city,
        neighborhoods=route.neighborhoods,
        trip_days=route.trip_days,
    )
    nb = ", ".join(c.name for c in itinerary.clusters) or "key areas"
    lines.append(f"🗺️ **{p_conc}** built a {itinerary.trip_days}-day {itinerary.destination} plan "
                 f"across {nb}, ~${itinerary.daily_total_usd:,.0f}/day.")

    # 📣 Herald — assemble, and DM only when it's an actual deal
    digest = alerter.build_cash_digest(ctx, result, itinerary)
    if is_deal and notify:
        sent = _notify(ctx, profile, digest)
        if sent == "dm":
            lines.append(f"📣 **{p_herald}** sent the details to your Discord DMs.")
        elif sent == "channel":
            lines.append(f"📣 **{p_herald}** posted the details to your Discord channel.")
        else:
            lines.append(f"📣 **{p_herald}** has the alert ready (Discord not configured yet).")
    elif is_deal:
        lines.append(f"📣 **{p_herald}** is holding the alert (you asked not to notify).")
    else:
        bar = f"at/below ${target:,.0f}" if target else "a deal threshold"
        lines.append(f"📣 **{p_herald}** didn't DM this — nothing beat {bar}, "
                     f"but here are the cheapest flights right now.")

    if is_deal:
        header = (f"🧭 **Team {profile.team_name}** — deal found: "
                  f"{route.origin}→{route.destination}, ${result.best_fare.price_usd:,.0f}\n")
    else:
        header = (f"🧭 **Team {profile.team_name}** — cheapest flights: "
                  f"{route.origin}→{route.destination}, from ${result.best_fare.price_usd:,.0f}\n")
    return header + "\n".join(lines) + "\n\n---\n\n" + digest.markdown


def _notify(ctx: AgentContext, profile: TravelerProfile, digest) -> str:
    """Prefer a Discord DM (bot); fall back to the channel webhook. Dedupes."""
    key = digest.deal.dedupe_key()
    if db.already_alerted(ctx.conn, key):
        return "dup"
    embed = alerter._cash_embed(digest)
    # Profile DB is ephemeral on free hosts; fall back to the env-configured id.
    user_id = profile.discord_user_id or ctx.settings.discord_user_id
    if (ctx.discord_bot.bot_token or ctx.settings.mock) and user_id:
        ctx.discord_bot.dm(user_id, f"**{digest.title}**", embeds=[embed])
        db.mark_alerted(ctx.conn, key)
        return "dm"
    if ctx.discord.webhook_url or ctx.settings.mock:
        ctx.discord.send(f"**{digest.title}**", embeds=[embed])
        db.mark_alerted(ctx.conn, key)
        return "channel"
    return "none"


# --- Background watcher ----------------------------------------------------


def parse_watch_routes(spec: str) -> list[dict]:
    """Parse $WATCH_ROUTES into route dicts.

    Format: comma-separated "ORIGIN-DEST[:MAXUSD][:City]".
    e.g. "JFK-HND:700:Tokyo, JFK-LHR:500:London"
    """
    routes: list[dict] = []
    for raw in spec.split(","):
        entry = raw.strip()
        if not entry:
            continue
        parts = [p.strip() for p in entry.split(":")]
        od = parts[0].replace("→", "-").replace(">", "-")
        if "-" not in od:
            continue
        origin, dest = (s.strip().upper() for s in od.split("-", 1))
        if not origin or not dest:
            continue
        max_usd: Optional[float] = None
        city = ""
        if len(parts) >= 2 and parts[1]:
            try:
                max_usd = float(parts[1])
            except ValueError:
                city = parts[1]
        if len(parts) >= 3 and parts[2]:
            city = parts[2]
        routes.append({"origin": origin, "destination": dest,
                       "destination_city": city, "max_price_usd": max_usd})
    return routes


def format_watch_routes(routes: list[dict]) -> str:
    """Build a canonical WATCH_ROUTES string from parsed route dicts."""
    parts: list[str] = []
    for r in routes:
        s = f"{r['origin']}-{r['destination']}"
        if r.get("max_price_usd"):
            s += f":{int(r['max_price_usd'])}"
            if r.get("destination_city"):
                s += f":{r['destination_city']}"
        elif r.get("destination_city"):
            s += f":{r['destination_city']}"
        parts.append(s)
    return ",".join(parts)


def _watch_lines(routes: list[dict]) -> list[str]:
    out = []
    for r in routes:
        price = f"under ${int(r['max_price_usd'])}" if r["max_price_usd"] else "any price"
        city = r["destination_city"] or r["destination"]
        out.append(f"- {r['origin']}→{r['destination']} ({city}) — {price}")
    return out


def watch_routes_summary(ctx: AgentContext) -> str:
    """Human-readable list of the routes the background watcher checks."""
    specs = parse_watch_routes(ctx.settings.watch_routes)
    if not specs:
        return ("No watch routes are configured yet. Tell me the routes and prices "
                "and I'll give you a WATCH_ROUTES value to paste into Render.")
    return "Your watcher currently checks:\n" + "\n".join(_watch_lines(specs))


def preview_watch_routes(spec: str) -> str:
    """Validate a proposed watch list and return the exact value to paste in Render."""
    routes = parse_watch_routes(spec)
    if not routes:
        return ("That didn't parse into any valid routes. Use "
                "'ORIGIN-DEST:MAXUSD:City', e.g. 'JFK-CDG:550:Paris'.")
    canonical = format_watch_routes(routes)
    lines = ["Here's the watch list this sets:"]
    lines += _watch_lines(routes)
    lines += [
        "",
        "To apply it: in Render open the travelsearch service → Environment → "
        "edit WATCH_ROUTES → paste the value below → Save Changes (it redeploys).",
        "",
        canonical,
    ]
    return "\n".join(lines)


def run_watch(ctx: AgentContext) -> str:
    """Check every configured watch route and DM any deal found. For the cron."""
    specs = parse_watch_routes(ctx.settings.watch_routes)
    if not specs:
        return ("No WATCH_ROUTES configured. Set WATCH_ROUTES on the host, e.g. "
                "'JFK-HND:700:Tokyo,JFK-LHR:500:London'.")
    reports: list[str] = []
    for r in specs:
        label = f"{r['origin']}→{r['destination']}"
        try:
            reports.append(search_cash(
                ctx,
                destination=r["destination"],
                origin=r["origin"],
                destination_city=r["destination_city"],
                max_price_usd=r["max_price_usd"],
                notify=True,
            ))
        except Exception as e:  # noqa: BLE001 — one route must not abort the sweep
            reports.append(f"⚠️ {label} check failed: {e}")
    return f"Checked {len(specs)} route(s).\n\n" + "\n\n====\n\n".join(reports)
