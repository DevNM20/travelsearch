"""Stage 4 — The Alerter: actionable digest to Discord.

Assembles the booking link, step-by-step point-transfer instructions, and a
one-page Markdown itinerary, then posts a concise Discord alert — deduped so the
same deal isn't pinged twice.
"""

from __future__ import annotations

from urllib.parse import quote_plus

from .. import db
from ..context import AgentContext
from ..models import AwardStrategy, CashDeal, CashDigest, Digest, FlightDeal, Itinerary

_PROGRAM_BOOKING = {
    "ana": "https://www.ana.co.jp/en/us/amc/international-flight-award/",
    "jal": "https://www.jal.co.jp/en/jmb/use/award/",
    "virgin_atlantic": "https://www.virginatlantic.com/flying-club/spend-miles",
    "united": "https://www.united.com/en/us/book-flight/united-award",
    "american": "https://www.aa.com/booking",
    "british_airways": "https://www.britishairways.com/travel/redeem/execclub",
    "air_canada": "https://www.aircanada.com/aeroplan",
}


def build_booking_link(deal: FlightDeal) -> str:
    return f"https://seats.aero/search?origin={deal.origin}&destination={deal.destination}"


def transfer_steps(deal: FlightDeal, strategy: AwardStrategy) -> list[str]:
    opt = deal.best_option
    path = strategy.recommended_path
    steps: list[str] = []
    if path:
        bonus = f" (incl. {int(path.bonus_pct * 100)}% bonus)" if path.bonus_pct else ""
        steps.append(
            f"Transfer {path.points_needed:,} {path.from_currency_name} points to "
            f"{path.to_program_name}{bonus}."
        )
        if not path.affordable:
            steps.append("⚠️ Your current balance may not cover this — top up or earn first.")
        steps.append("Wait for the transfer to post (often instant, sometimes up to ~2 days).")
    else:
        steps.append(f"Earn/transfer miles into {opt.program} (no stored transfer path).")
    program_url = _PROGRAM_BOOKING.get(opt.program, build_booking_link(deal))
    steps.append(
        f"Book {opt.cabin} on {deal.origin}→{deal.destination} for {opt.date} "
        f"({opt.miles:,} miles + ~${opt.taxes_usd:.0f} taxes) at {program_url}."
    )
    return steps


def render_markdown(digest: Digest) -> str:
    d, s, it = digest.deal, digest.strategy, digest.itinerary
    o = d.best_option
    reason = {
        "price_drop": "Price drop",
        "new_saver_seat": "New saver seat",
        "under_target_points": "Below your points target",
    }.get(d.reason, "Deal")
    drop = f" ({d.drop_pct * 100:.0f}% below baseline)" if d.drop_pct else ""
    lines = [
        f"# ✈️ {reason}: {d.origin} → {d.destination} in {o.cabin.title()}",
        "",
        f"**{o.miles:,} {o.program.upper()} miles** + ~${o.taxes_usd:.0f} taxes, "
        f"{o.seats} seat(s) on {o.date}{drop}.",
        "",
        "## 💳 How to book",
        f"🔗 {digest.booking_url}",
        "",
    ]
    lines += [f"{i}. {step}" for i, step in enumerate(digest.transfer_steps, 1)]
    if s.sweet_spot:
        lines.append("\n⭐ Alliance sweet spot — low fuel surcharges.")
    lines += ["", "## 🗺️ Itinerary", it.summary_md]
    return "\n".join(lines)


def build_digest(
    ctx: AgentContext, deal: FlightDeal, strategy: AwardStrategy, itinerary: Itinerary
) -> Digest:
    o = deal.best_option
    digest = Digest(
        title=f"{deal.origin}→{deal.destination} {o.cabin} · {o.miles:,} {o.program.upper()} mi",
        deal=deal,
        strategy=strategy,
        itinerary=itinerary,
        booking_url=build_booking_link(deal),
        transfer_steps=transfer_steps(deal, strategy),
    )
    digest.markdown = render_markdown(digest)
    return digest


def _discord_embed(digest: Digest) -> dict:
    o = digest.deal.best_option
    return {
        "title": digest.title,
        "description": "\n".join(f"{i}. {s}" for i, s in enumerate(digest.transfer_steps, 1))[:4000],
        "url": digest.booking_url,
        "fields": [
            {"name": "Miles", "value": f"{o.miles:,} {o.program.upper()}", "inline": True},
            {"name": "Taxes", "value": f"${o.taxes_usd:.0f}", "inline": True},
            {"name": "Date", "value": o.date, "inline": True},
            {
                "name": "Daily budget",
                "value": f"~${digest.itinerary.daily_total_usd:,.0f} in {digest.itinerary.destination}",
                "inline": False,
            },
        ],
    }


def send(ctx: AgentContext, digest: Digest, force: bool = False) -> bool:
    """Post the digest to Discord, deduped by the deal key. Returns True if sent."""
    key = digest.deal.dedupe_key()
    if not force and db.already_alerted(ctx.conn, key):
        return False
    content = f"**{digest.title}**"
    ctx.discord.send(content=content, embeds=[_discord_embed(digest)])
    db.mark_alerted(ctx.conn, key)
    return True


# --- Cash digests -----------------------------------------------------------


# Operating-carrier IATA code → the airline's own booking site. We link here so
# tickets are bought DIRECT (better service for cancellations/changes/irrops),
# never through a third-party OTA. Unknown carriers fall back to Google Flights.
_AIRLINE_SITE = {
    "AA": "https://www.aa.com", "UA": "https://www.united.com",
    "DL": "https://www.delta.com", "B6": "https://www.jetblue.com",
    "AS": "https://www.alaskaair.com", "WN": "https://www.southwest.com",
    "NK": "https://www.spirit.com", "F9": "https://www.flyfrontier.com",
    "AF": "https://www.airfrance.us", "KL": "https://www.klm.com",
    "LH": "https://www.lufthansa.com", "BA": "https://www.britishairways.com",
    "VS": "https://www.virginatlantic.com", "IB": "https://www.iberia.com",
    "AY": "https://www.finnair.com", "LX": "https://www.swiss.com",
    "NH": "https://www.ana.co.jp", "JL": "https://www.jal.co.jp",
    "AI": "https://www.airindia.com", "SQ": "https://www.singaporeair.com",
    "CX": "https://www.cathaypacific.com", "TG": "https://www.thaiairways.com",
    "CA": "https://www.airchina.com", "MU": "https://www.ceair.com",
    "CZ": "https://www.csair.com", "QR": "https://www.qatarairways.com",
    "EK": "https://www.emirates.com", "TK": "https://www.turkishairlines.com",
    "ET": "https://www.ethiopianairlines.com", "PR": "https://www.philippineairlines.com",
    "EY": "https://www.etihad.com", "QF": "https://www.qantas.com",
}


def _google_flights_link(origin: str, destination: str, date: str, return_date: str = "") -> str:
    text = f"Flights from {origin} to {destination} on {date}"
    if return_date:
        text += f" returning {return_date}"  # round-trip search on Google Flights
    return f"https://www.google.com/travel/flights?q={quote_plus(text)}"


def airline_site(carrier: str) -> str:
    """The operating airline's own booking site, or '' if unknown."""
    return _AIRLINE_SITE.get((carrier or "").upper(), "")


def fare_link(deal: CashDeal, fare) -> str:
    """Primary link to compare/book a fare: Google Flights (hands off to the
    airline's own site to book direct), never the OTA deep link. Round trip
    whenever the fare carries a return date."""
    return _google_flights_link(deal.origin, deal.destination, fare.date, fare.return_date)


def cash_booking_link(deal: CashDeal) -> str:
    return fare_link(deal, deal.best_fare)


def _dates_label(fare) -> str:
    """'Jan 17 → Jan 24' for a round trip, else just the departure date."""
    return f"{fare.date} → {fare.return_date}" if fare.return_date else fare.date


def _fare_line(deal: CashDeal, fare) -> str:
    stops = "nonstop" if fare.stops == 0 else f"{fare.stops} stop(s)"
    site = airline_site(fare.carrier)
    direct = f" · [book direct on {fare.carrier}]({site})" if site else ""
    est = " _(≈ est.)_" if fare.estimated else ""
    return (f"- **${fare.price_usd:,.0f}**{est} {fare.carrier} · {stops} · {_dates_label(fare)} — "
            f"[compare]({fare_link(deal, fare)}){direct}")


def _ranked_fares(deal: CashDeal, limit: int = 5) -> list:
    """Cheapest distinct fares, best first (dedup by carrier/date/price/link)."""
    seen: set = set()
    out: list = []
    for fare in sorted(deal.fares or [deal.best_fare], key=lambda x: x.price_usd):
        key = (fare.carrier, fare.date, fare.return_date, round(fare.price_usd, 2), fare.booking_url)
        if key in seen:
            continue
        seen.add(key)
        out.append(fare)
        if len(out) >= limit:
            break
    return out


def render_cash_markdown(digest: CashDigest) -> str:
    d, it = digest.deal, digest.itinerary
    f = d.best_fare
    reason = {"cash_price_drop": "Cash price drop", "under_target_price": "Below your target price",
              "found": "Cheapest flights found"}.get(
        d.reason, "Cheap fare"
    )
    drop = f" ({d.drop_pct * 100:.0f}% below baseline)" if d.drop_pct else ""
    stops = "nonstop" if f.stops == 0 else f"{f.stops} stop(s)"
    arrow = "⇄" if f.return_date else "→"
    trip = f"round trip {_dates_label(f)}" if f.return_date else f"for {f.date}"
    # Up to 5 cheapest distinct fares, best first, each with its own link.
    ranked = _ranked_fares(d, 5)
    best_site = airline_site(f.carrier)
    book_lines = [f"- Compare on [Google Flights]({cash_booking_link(d)}) (it hands you off to book on the airline's own site)"]
    if best_site:
        book_lines.append(f"- Or book direct on [{f.carrier}'s website]({best_site}) — best for changes/cancellations")
    book_lines.append("_Tip: always book on the airline's own site, not a third-party, so you get full service if plans change._")
    lines = [
        f"# 💵 {reason}: {d.origin} {arrow} {d.destination} in {f.cabin.title()}",
        "",
        f"**${f.price_usd:,.0f}** on {f.carrier} ({stops}) {trip}{drop}"
        f"{' · round-trip total' if f.return_date else ''}.",
        *(["", "_≈ estimate: outbound + return one-way fares. The actual round trip "
           "is usually equal or lower — the links below show the real round-trip price._"]
          if f.estimated else []),
        "",
        "## 💳 How to book (direct with the airline)",
        *book_lines,
        "",
        "## ✈️ Cheapest options found",
        *[_fare_line(d, x) for x in ranked],
        "",
        "## 🗺️ Itinerary",
        it.summary_md,
    ]
    return "\n".join(lines)


def build_cash_digest(ctx: AgentContext, deal: CashDeal, itinerary: Itinerary) -> CashDigest:
    f = deal.best_fare
    arrow = "⇄" if f.return_date else "→"
    rt = " round-trip" if f.return_date else ""
    digest = CashDigest(
        title=f"{deal.origin}{arrow}{deal.destination} {f.cabin} · ${f.price_usd:,.0f}{rt} cash ({f.carrier})",
        deal=deal,
        itinerary=itinerary,
        booking_url=cash_booking_link(deal),
    )
    digest.markdown = render_cash_markdown(digest)
    return digest


def _cash_embed(digest: CashDigest) -> dict:
    d = digest.deal
    f = d.best_fare
    ranked = _ranked_fares(d, 5)
    links = "\n".join(_fare_line(d, x) for x in ranked)[:1024]
    return {
        "title": digest.title,
        "description": f"{'Nonstop' if f.stops == 0 else str(f.stops) + ' stop(s)'} on {f.carrier}, {_dates_label(f)}.",
        "url": digest.booking_url,
        "fields": [
            {"name": "Price", "value": f"${f.price_usd:,.0f}" + (" rt" if f.return_date else ""), "inline": True},
            {"name": "Cabin", "value": f.cabin.title(), "inline": True},
            {"name": "Dates" if f.return_date else "Date", "value": _dates_label(f), "inline": True},
            {"name": "✈️ Book a fare", "value": links or "—", "inline": False},
            {
                "name": "Daily budget",
                "value": f"~${digest.itinerary.daily_total_usd:,.0f} in {digest.itinerary.destination}",
                "inline": False,
            },
        ],
    }


def send_cash(ctx: AgentContext, digest: CashDigest, force: bool = False) -> bool:
    key = digest.deal.dedupe_key()
    if not force and db.already_alerted(ctx.conn, key):
        return False
    ctx.discord.send(content=f"**{digest.title}**", embeds=[_cash_embed(digest)])
    db.mark_alerted(ctx.conn, key)
    return True


def run_cash(ctx: AgentContext, deal: CashDeal, itinerary: Itinerary) -> CashDigest:
    digest = build_cash_digest(ctx, deal, itinerary)
    send_cash(ctx, digest)
    return digest


def run(
    ctx: AgentContext, deal: FlightDeal, strategy: AwardStrategy, itinerary: Itinerary
) -> Digest:
    """Alerter stage. The digest assembly is deterministic; in LLM mode Claude
    writes the human-facing summary line and triggers the (deduped) send."""
    digest = build_digest(ctx, deal, strategy, itinerary)

    if not ctx.use_llm:
        send(ctx, digest)
        return digest

    from anthropic import beta_tool

    from ..llm import run_agent

    @beta_tool
    def send_alert(summary_line: str) -> str:
        """Post the deal alert to Discord (deduped automatically).

        Args:
            summary_line: One short, punchy line summarizing the deal for the notification.
        """
        key = digest.deal.dedupe_key()
        if db.already_alerted(ctx.conn, key):
            return "already alerted; skipped"
        ctx.discord.send(
            content=summary_line.strip()[:400] or f"**{digest.title}**",
            embeds=[_discord_embed(digest)],
        )
        db.mark_alerted(ctx.conn, key)
        return "alert sent"

    o = deal.best_option
    task = (
        f"Deal: {deal.origin}→{deal.destination}, {o.cabin}, {o.miles:,} {o.program.upper()} "
        f"miles + ${o.taxes_usd:.0f}, reason={deal.reason}. "
        f"Write one punchy summary line and call send_alert exactly once."
    )
    run_agent(
        model=ctx.settings.model,
        system="You are the Alerter, stage 4. Call send_alert exactly once with a short, "
        "enticing one-line summary of the deal. Do not include private data.",
        task=task,
        tools=[send_alert],
        max_iterations=6,
    )
    return digest
