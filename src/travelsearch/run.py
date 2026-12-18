"""CLI entry point: init-db | once | watch | test-alert."""

from __future__ import annotations

import argparse
import sys

from . import db
from .config import load_settings
from .context import AgentContext
from .pipeline import run_award, run_cash, run_route
from .scheduler import run_once, start


def _use_llm(settings, args) -> bool:
    # Mock mode and --no-llm both force the deterministic path (no API calls).
    if getattr(args, "no_llm", False):
        return False
    if settings.mock:
        return False
    return True


def cmd_init_db(settings, args) -> int:
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    conn.close()
    print(f"Initialized database at {settings.db_path}")
    return 0


def cmd_once(settings, args) -> int:
    use_llm = _use_llm(settings, args)
    mode = "mock/offline" if settings.mock else ("deterministic" if not use_llm else "LLM agents")
    print(f"[once] mode={mode}")

    if args.route:
        conn = db.connect(settings.db_path)
        db.init_db(conn)
        ctx = AgentContext.build(settings, conn, use_llm=use_llm)
        route = settings.route(args.route)
        if route is None:
            print(f"Route '{args.route}' not found in config. Known: "
                  f"{[r.id for r in settings.routes]}", file=sys.stderr)
            return 2
        try:
            digests = run_route(ctx, route)
        finally:
            conn.close()
        if not digests:
            print(f"[once] no deal for {args.route}")
        else:
            for digest in digests:
                print(f"\n[once] {digest.kind.upper()} DEAL for {args.route}:\n")
                print(digest.markdown)
        return 0

    run_once(settings, use_llm)
    return 0


def cmd_ask(settings, args) -> int:
    """Parse a free-text request and run the pipeline on it immediately."""
    from .agents import intake

    text = " ".join(args.request).strip()
    if not text:
        print("Usage: travelsearch ask \"business class to Tokyo in March under 80k points\"",
              file=sys.stderr)
        return 2

    if settings.mock:
        print("[ask] note: TRAVELSEARCH_MOCK=1 — parsing still uses the Claude API, "
              "but flight data is mocked (JFK→HND fixture only).")

    print(f"[ask] understanding: {text!r}")
    try:
        query = intake.parse_request(settings, text)
    except Exception as e:  # noqa: BLE001 — surface a clean message to the user
        print(f"[ask] couldn't reach the Claude API to parse your request: {e}", file=sys.stderr)
        print("      Set ANTHROPIC_API_KEY or run `ant auth login`, then retry.", file=sys.stderr)
        return 1

    route = intake.build_route(query)
    settings.routes.append(route)  # so Concierge/Strategist can resolve id "ASK"
    print(f"[ask] searching {route.origin}→{route.destination} "
          f"({query.search_type}), {route.cabins}, "
          f"{route.date_windows[0].start}…{route.date_windows[0].end}"
          + (f", ≤{query.max_points:,} pts" if query.max_points else "")
          + (f", ≤${query.max_price_usd:,.0f}" if query.max_price_usd else ""))

    conn = db.connect(settings.db_path)
    db.init_db(conn)
    ctx = AgentContext.build(settings, conn, use_llm=_use_llm(settings, args))
    results = []
    try:
        if query.search_type in ("award", "both"):
            d = run_award(ctx, route)
            if d:
                results.append(d)
        if query.search_type in ("cash", "both") and route.cash.enabled:
            d = run_cash(ctx, route)
            if d:
                results.append(d)
    finally:
        conn.close()

    if not results:
        print("[ask] no deal cleared the guardrail right now. "
              "Try a higher points/price target or a wider date window.")
    else:
        for digest in results:
            print(f"\n[ask] {digest.kind.upper()} DEAL:\n")
            print(digest.markdown)
    return 0


def cmd_watch(settings, args) -> int:
    use_llm = _use_llm(settings, args)
    start(settings, use_llm, cron=args.cron)
    return 0


def cmd_serve(settings, args) -> int:
    """Run the MCP connector server (for use from the Claude app)."""
    from .server import serve

    serve(host=args.host, port=args.port)
    return 0


def cmd_cash_check(settings, args) -> int:
    """One-off live cash-fare lookup to confirm your Travelpayouts token works."""
    from .providers.travelpayouts import TravelpayoutsClient

    if not settings.mock and not settings.travelpayouts_token:
        print("TRAVELPAYOUTS_TOKEN is not set in .env.", file=sys.stderr)
        return 2

    client = TravelpayoutsClient(settings.travelpayouts_token, mock=settings.mock)
    try:
        offers = client.search(args.origin, args.destination, args.date,
                               cabin=args.cabin, max_offers=args.max)
    except Exception as e:  # noqa: BLE001
        print(f"Travelpayouts request failed: {e}", file=sys.stderr)
        return 1

    offers = [o for o in offers if o["price_usd"] > 0]
    if not offers:
        print("No fares returned. Travelpayouts serves cached fares from recent "
              "searches — try a major route like JFK→LHR and a date 1–3 months out.")
        return 0
    offers.sort(key=lambda o: o["price_usd"])
    print(f"Cheapest cash fares {args.origin}→{args.destination} on {args.date}:")
    for o in offers[: args.max]:
        stops = "nonstop" if o["stops"] == 0 else f"{o['stops']} stop(s)"
        print(f"  ${o['price_usd']:,.0f}  {o['carrier']}  {stops}")
    return 0


def cmd_test_alert(settings, args) -> int:
    """Send a sample digest to confirm Discord/webhook config."""
    from .agents.alerter import build_digest, send
    from .models import AwardOption, AwardStrategy, FlightDeal, Itinerary, NeighborhoodCluster, POI, TransferPath

    conn = db.connect(settings.db_path)
    db.init_db(conn)
    ctx = AgentContext.build(settings, conn, use_llm=False)

    opt = AwardOption(program="ana", cabin="business", date="2026-03-12",
                      miles=88000, taxes_usd=180, seats=2, airline="ana")
    deal = FlightDeal(route_id="TEST", origin="JFK", destination="HND",
                      best_option=opt, options=[opt], baseline_miles=120000,
                      drop_pct=0.27, reason="price_drop")
    path = TransferPath(from_currency="amex_mr", from_currency_name="Amex Membership Rewards",
                        to_program="ana", to_program_name="ANA Mileage Club", ratio=1.0,
                        bonus_pct=0.0, points_needed=88000, affordable=True,
                        alliance="star_alliance", low_surcharge=True)
    strategy = AwardStrategy(route_id="TEST", program="ana", cabin="business", award_miles=88000,
                             recommended_path=path, est_surcharge_usd=180, sweet_spot=True,
                             notes="Sample.")
    it = Itinerary(destination="Tokyo", currency="JPY", usd_rate=0.0067,
                   clusters=[NeighborhoodCluster(name="Shibuya",
                       pois=[POI(name="Shibuya Crossing", category="activity",
                                 neighborhood="Shibuya", rating=4.5)])],
                   daily_food_local=8000, daily_transit_local=1500, daily_total_local=9500,
                   daily_total_usd=63.65, trip_days=6, summary_md="Sample itinerary.")
    digest = build_digest(ctx, deal, strategy, it)
    sent = send(ctx, digest, force=True)
    conn.close()
    print("Test alert sent." if sent else "Test alert not sent.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="travelsearch", description=__doc__)
    p.add_argument("--config", help="Path to config.yaml")
    p.add_argument("--no-llm", action="store_true",
                   help="Use the deterministic path (no Claude API calls)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Create the SQLite schema")

    once = sub.add_parser("once", help="Run one full sweep (or one route)")
    once.add_argument("--route", help="Run a single route by id")

    ask = sub.add_parser("ask", help="Ask in plain English and search right now")
    ask.add_argument("request", nargs="+", help="e.g. business class to Tokyo in March under 80k points")

    watch = sub.add_parser("watch", help="Run on a cron schedule")
    watch.add_argument("--cron", default="0 */6 * * *",
                       help="Crontab expression (default: every 6 hours)")

    serve = sub.add_parser("serve", help="Run the MCP connector server")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=None, help="Default: $PORT or 8000")

    cc = sub.add_parser("cash-check", help="Test your Travelpayouts token with a live fare lookup")
    cc.add_argument("--origin", default="JFK")
    cc.add_argument("--destination", default="LHR")
    cc.add_argument("--date", required=True, help="Departure date YYYY-MM-DD (1–3 months out)")
    cc.add_argument("--cabin", default="economy")
    cc.add_argument("--max", type=int, default=5)

    sub.add_parser("test-alert", help="Send a sample Discord alert")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings(args.config)
    dispatch = {
        "init-db": cmd_init_db,
        "once": cmd_once,
        "ask": cmd_ask,
        "watch": cmd_watch,
        "serve": cmd_serve,
        "cash-check": cmd_cash_check,
        "test-alert": cmd_test_alert,
    }
    return dispatch[args.command](settings, args)


if __name__ == "__main__":
    raise SystemExit(main())
