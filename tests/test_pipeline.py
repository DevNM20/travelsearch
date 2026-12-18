"""Unit + offline end-to-end tests (deterministic path, no network/API)."""

from __future__ import annotations

import os

import pytest

from travelsearch import db
from travelsearch.agents import alerter, concierge, strategist, watcher
from travelsearch.config import load_settings
from travelsearch.context import AgentContext
from travelsearch.models import AwardOption, FlightDeal


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELSEARCH_MOCK", "1")
    monkeypatch.setenv("TRAVELSEARCH_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv(
        "TRAVELSEARCH_CONFIG",
        str(__import__("pathlib").Path(__file__).resolve().parents[1] / "config.example.yaml"),
    )
    settings = load_settings()
    settings.db_path = str(tmp_path / "t.db")
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    c = AgentContext.build(settings, conn, use_llm=False)
    yield c
    conn.close()


def _opt(**kw):
    base = dict(program="ana", cabin="business", date="2026-03-12",
                miles=80000, taxes_usd=100, seats=2, airline="ana")
    base.update(kw)
    return AwardOption(**base)


# --- Guardrail -------------------------------------------------------------


def test_new_saver_seat_fires_on_first_sighting(ctx):
    v = watcher.evaluate_option(ctx, "R", _opt())
    assert v["fires"] and v["reason"] == "new_saver_seat"


def test_price_drop_fires(ctx):
    db.record_observation(ctx.conn, "R", "ana", "business", "2026-01-01", 100000, 50, 2)
    v = watcher.evaluate_option(ctx, "R", _opt(miles=80000))  # 20% below 100k baseline
    assert v["fires"] and v["reason"] == "price_drop"
    assert v["drop_pct"] == pytest.approx(0.20)


def test_no_fire_when_not_cheaper_and_seen(ctx):
    db.record_observation(ctx.conn, "R", "ana", "business", "2026-01-01", 90000, 50, 2)
    v = watcher.evaluate_option(ctx, "R", _opt(miles=89000))  # ~1% drop, under threshold
    assert not v["fires"]


def test_over_surcharge_blocks_fire(ctx):
    v = watcher.evaluate_option(ctx, "R", _opt(taxes_usd=999))
    assert not v["fires"] and v["over_surcharge"]


def test_award_under_target_points_fires(ctx):
    # No history, but miles are at/below an explicit target → fire.
    v = watcher.evaluate_option(ctx, "R", _opt(miles=70000), award_max_points=80000)
    assert v["fires"] and v["reason"] == "under_target_points"
    # Above the target and already seen → no fire.
    db.record_observation(ctx.conn, "R", "ana", "business", "2026-01-01", 95000, 50, 2)
    v2 = watcher.evaluate_option(ctx, "R", _opt(miles=90000), award_max_points=80000)
    assert not v2["fires"]


# --- Intake (ask) ----------------------------------------------------------


def test_build_route_from_query():
    from travelsearch.agents import intake
    from travelsearch.models import AskQuery

    q = AskQuery(origin="jfk", destination="hnd", destination_city="Tokyo",
                 search_type="both", cabins=["business"], max_points=80000,
                 max_price_usd=700, neighborhoods=["Shibuya"], trip_days=7)
    route = intake.build_route(q)
    assert route.id == "ASK"
    assert route.origin == "JFK" and route.destination == "HND"
    assert route.destination_city == "Tokyo"
    assert route.programs == []           # empty → use all reachable programs
    assert route.award_max_points == 80000
    assert route.cash.enabled and route.cash.max_price_usd == 700
    assert route.date_windows and route.date_windows[0].start  # default window filled


# --- Strategist ------------------------------------------------------------


def test_point_cost_with_bonus():
    # 88000 miles at 1:1 with a 30% bonus → need 88000 / 1.3 ≈ 67693 points.
    assert strategist.compute_point_cost(88000, 1.0, 0.30) == 67693


def test_strategy_prefers_affordable_fewest_points(ctx):
    opt = _opt(program="ana", miles=88000)
    deal = FlightDeal(route_id="NYC-TYO", origin="JFK", destination="HND",
                      best_option=opt, options=[opt])
    strat = strategist.build_strategy(ctx, deal)
    assert strat.recommended_path is not None
    # ANA is 1:1 from Chase UR and Amex MR (no active bonus); both affordable.
    # Chase UR (120k balance) is picked and needs exactly the award miles.
    assert strat.recommended_path.affordable
    assert strat.recommended_path.points_needed == 88000
    assert strat.recommended_path.low_surcharge


def test_active_transfer_bonus_applied(ctx):
    # Amex MR → Virgin Atlantic carries a 30% bonus in the ruleset.
    # Clear owned_currencies so all currencies are considered for this check.
    ctx.settings.owned_currencies = []
    paths = strategist.paths_for(ctx, "virgin_atlantic", 88000)
    amex = next(p for p in paths if p.from_currency == "amex_mr")
    assert amex.bonus_pct == pytest.approx(0.30)
    assert amex.points_needed == 67693  # ceil(88000 / 1.3)


def test_owned_currencies_restrict_to_chase(ctx):
    # config.example sets owned_currencies = [chase_ur].
    assert ctx.settings.owned_currencies == ["chase_ur"]
    # Only Chase-reachable programs are searched.
    reachable = __import__("travelsearch.ruleset", fromlist=["reachable_programs"]).reachable_programs(
        ["chase_ur"]
    )
    assert "amex_mr" not in reachable  # it's a currency, not a program
    assert reachable == {"united", "ana", "virgin_atlantic", "air_canada"}
    # Strategist only returns Chase paths.
    paths = strategist.paths_for(ctx, "virgin_atlantic", 60000)
    assert {p.from_currency for p in paths} == {"chase_ur"}


# --- FX --------------------------------------------------------------------


def test_fx_mock_jpy(ctx):
    assert ctx.fx.usd_per_unit("JPY") == pytest.approx(0.0067)
    assert ctx.fx.usd_per_unit("USD") == 1.0


# --- Alert dedupe ----------------------------------------------------------


def test_alert_dedupe(ctx):
    opt = _opt()
    deal = FlightDeal(route_id="NYC-TYO", origin="JFK", destination="HND",
                      best_option=opt, options=[opt])
    strat = strategist.build_strategy(ctx, deal)
    it = concierge.build_itinerary(ctx, deal, strat)
    digest = alerter.build_digest(ctx, deal, strat, it)
    assert alerter.send(ctx, digest) is True
    assert alerter.send(ctx, digest) is False  # deduped


# --- Offline end-to-end ----------------------------------------------------


def test_end_to_end_mock(ctx):
    route = ctx.settings.route("NYC-TYO")
    from travelsearch.pipeline import run_route

    digests = run_route(ctx, route)
    by_kind = {d.kind: d for d in digests}

    # Award branch fired, and (owned=chase_ur) recommends a Chase transfer.
    award = by_kind["award"]
    assert "→ HND" in award.markdown
    assert award.transfer_steps
    assert award.strategy.recommended_path.from_currency == "chase_ur"
    assert award.itinerary.daily_total_usd > 0


def test_cash_guardrail_under_target(ctx):
    from travelsearch.models import CashFare

    route = ctx.settings.route("NYC-TYO")
    fare = CashFare(carrier="NH", price_usd=600, date="2026-03-12", cabin="economy")
    v = cash_watcher_mod().evaluate_fare(ctx, route, fare)  # target is 650
    assert v["fires"] and v["reason"] == "under_target_price"


def test_cash_end_to_end_mock(ctx):
    route = ctx.settings.route("NYC-TYO")
    from travelsearch.pipeline import run_cash

    cash = run_cash(ctx, route)
    assert cash is not None and cash.kind == "cash"
    # Cheapest firing fare in the fixture is $548.90.
    assert cash.deal.best_fare.price_usd == pytest.approx(548.90)
    # Booking link steers to the airline / Google Flights — never the OTA.
    assert "google.com/travel/flights" in cash.booking_url
    assert "aviasales" not in cash.markdown
    # The fixture includes NH (ANA) and UA (United) — show their direct sites.
    assert "ana.co.jp" in cash.markdown or "united.com" in cash.markdown
    # Round trip: both legs carried, shown, and in the compare link — never one-way.
    assert cash.deal.best_fare.return_date
    assert "⇄" in cash.markdown and "→" in cash.markdown
    assert "returning" in cash.booking_url
    assert cash.itinerary.clusters


def test_provider_round_trip_populates_return_date():
    from travelsearch.providers.travelpayouts import TravelpayoutsClient

    offers = TravelpayoutsClient(token=None, mock=True).search(
        "JFK", "HND", "2027-01-17", return_date="2027-01-24")
    assert offers and all(o["return_date"] for o in offers)


def test_search_explicit_round_trip_links_both_dates(ctx):
    from travelsearch import service

    report = service.search_cash(
        ctx, destination="HND", origin="JFK",
        when_start="2027-01-17", return_date="2027-01-24",
        max_price_usd=0, notify=False)
    assert "⇄" in report                      # round-trip framing
    assert "returning" in report              # Google Flights round-trip query
    assert " one-way" not in report.lower()   # never offered one-way


def test_round_trip_combines_one_ways_when_native_empty():
    from types import SimpleNamespace
    from travelsearch.agents import cash_watcher
    from travelsearch.config import CashConfig, DateWindow, RouteConfig

    class FakeFares:
        def search(self, origin, destination, d, cabin="economy", currency="usd",
                   max_offers=30, return_date=""):
            if return_date:
                return []  # feed has no native round trip for exact dates
            leg = {"JFK-LAX": ("AA", 148.0), "LAX-JFK": ("B6", 152.0)}.get(f"{origin}-{destination}")
            if not leg:
                return []
            return [{"carrier": leg[0], "price_usd": leg[1], "price_original": leg[1],
                     "currency": "USD", "date": d, "return_date": "", "cabin": cabin,
                     "stops": 0, "deep_link": ""}]

    route = RouteConfig(id="ASK", origin="JFK", destination="LAX",
                        date_windows=[DateWindow(start="2027-01-17", end="2027-01-17")],
                        cash=CashConfig(enabled=True, cabin="economy",
                                        return_date="2027-01-24", stay_days=7))
    fares = cash_watcher._round_trip_fares(SimpleNamespace(fares=FakeFares()),
                                           route, "2027-01-17", "2027-01-24")
    # Return leg WAS priced (LAX→JFK) and combined into a round trip.
    assert fares and fares[0].estimated
    assert fares[0].price_usd == pytest.approx(300.0)  # 148 out + 152 back
    assert fares[0].date == "2027-01-17" and fares[0].return_date == "2027-01-24"


def cash_watcher_mod():
    from travelsearch.agents import cash_watcher
    return cash_watcher


# --- Profile + service (connector layer) -----------------------------------


def test_cards_to_currencies():
    from travelsearch.profile import cards_to_currencies

    assert cards_to_currencies(["Chase Sapphire Preferred"]) == ["chase_ur"]
    assert set(cards_to_currencies(["Amex Gold", "Citi Premier"])) == {"amex_mr", "citi_typ"}
    assert cards_to_currencies(["some random card"]) == []


def test_profile_save_get(ctx):
    from travelsearch import service

    assert not service.profile_exists(ctx)
    service.save_profile(ctx, {"home_airports": ["JFK", "EWR"], "cabin": "business"})
    p = service.get_profile(ctx)
    assert p.home_airports == ["JFK", "EWR"] and p.cabin == "business"
    assert service.profile_exists(ctx)
    # Partial update keeps prior fields.
    service.save_profile(ctx, {"trip_days": 9})
    p2 = service.get_profile(ctx)
    assert p2.cabin == "business" and p2.trip_days == 9


def test_rename_agents(ctx):
    from travelsearch import service

    p = service.set_agent_names(ctx, {"scout": "Scout2", "herald": "Towncrier"})
    assert p.agent("scout") == "Scout2" and p.agent("herald") == "Towncrier"
    assert p.agent("banker") == "Banker"  # unchanged default


def test_discord_bot_mock(ctx):
    assert ctx.discord_bot.dm("123456", "hello", embeds=[{"title": "t"}]) is True


def test_service_search_narrates_and_dms(ctx):
    from travelsearch import service

    service.save_profile(ctx, {
        "home_airports": ["JFK"], "cards": ["Chase Sapphire Preferred"],
        "discord_user_id": "123456",
        "agent_names": {"scout": "Scout", "banker": "Banker",
                        "concierge": "Concierge", "herald": "Herald"},
    })
    report = service.search_cash(ctx, destination="HND", max_price_usd=650, notify=True)
    assert "deal found" in report.lower()
    assert "Team TravelSearch" in report  # default team name heads the report
    for name in ("Scout", "Banker", "Concierge", "Herald"):
        assert name in report
    assert "Discord DM" in report  # DM path taken (user id set + mock bot)


def test_search_shows_links_even_without_a_target(ctx):
    from travelsearch import service

    # No price target → nothing "fires", but the user still wants the flights+links.
    report = service.search_cash(ctx, destination="HND", origin="JFK",
                                 max_price_usd=0, notify=True)
    assert "cheapest flights" in report.lower()
    assert "google.com/travel/flights" in report  # compare links present
    assert "book direct on" in report               # airline-direct present
    assert "Discord DM" not in report               # not a deal → no DM


def test_service_search_needs_home_airport(ctx):
    from travelsearch import service

    # No profile, no origin given → asks for home airport instead of crashing.
    msg = service.search_cash(ctx, destination="HND")
    assert "home airport" in msg.lower()


def test_parse_watch_routes():
    from travelsearch import service

    routes = service.parse_watch_routes("JFK-HND:700:Tokyo, JFK-LHR:500, SFO-NRT")
    assert len(routes) == 3
    assert routes[0] == {"origin": "JFK", "destination": "HND",
                         "destination_city": "Tokyo", "max_price_usd": 700.0}
    assert routes[1]["max_price_usd"] == 500.0 and routes[1]["destination_city"] == ""
    assert routes[2]["origin"] == "SFO" and routes[2]["max_price_usd"] is None
    assert service.parse_watch_routes("") == []
    assert service.parse_watch_routes("garbage") == []


def test_run_watch_dms(ctx):
    from travelsearch import service

    ctx.settings.watch_routes = "JFK-HND:700:Tokyo"
    ctx.settings.discord_user_id = "340957734566625302"
    summary = service.run_watch(ctx)
    assert "Checked 1 route" in summary
    assert "deal found" in summary.lower()
    assert "Discord DM" in summary


def test_itinerary_uses_passed_city_not_colliding_route(ctx):
    from travelsearch.agents import concierge
    from travelsearch.config import RouteConfig

    # Two routes share the connector's id "ASK"; the first is Amsterdam.
    ctx.settings.routes.append(RouteConfig(id="ASK", origin="JFK", destination="AMS",
                                           destination_city="Amsterdam"))
    # Building for Tokyo must yield Tokyo, not the first ASK route's city.
    it = concierge.build_itinerary_for(ctx, "ASK", "TYO", destination_city="Tokyo")
    assert it.destination == "Tokyo"
    # And without an explicit city, the expanded table still resolves the code.
    it2 = concierge.build_itinerary_for(ctx, "NONE", "BKK")
    assert it2.destination == "Bangkok"


def test_watch_routes_round_trip():
    from travelsearch import service

    spec = "JFK-HND:1000:Tokyo,JFK-CDG:550:Paris,SFO-NRT"
    canonical = service.format_watch_routes(service.parse_watch_routes(spec))
    # Re-parsing the canonical form yields the same routes.
    assert service.parse_watch_routes(canonical) == service.parse_watch_routes(spec)
    preview = service.preview_watch_routes(spec)
    assert "Tokyo" in preview and "under $1000" in preview
    assert "JFK-HND:1000:Tokyo" in preview  # the paste-ready value is present
    assert "didn't parse" in service.preview_watch_routes("nonsense")
