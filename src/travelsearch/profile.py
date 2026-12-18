"""Traveler profile: the onboarding answers that tailor every search.

Stored once (in SQLite), updated by just telling Claude. Card names are mapped
to transferable-point currencies so award mode (when enabled later) knows your
reachable partners.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

# Default internal agent keys → default display names (user-renameable).
DEFAULT_AGENT_NAMES = {
    "scout": "Scout",        # searches fares/availability
    "banker": "Banker",      # points & transfer strategy (award mode)
    "concierge": "Concierge",  # local itinerary
    "herald": "Herald",      # sends the Discord alert
}

# Map common card / program names to transferable-point currencies.
_CARD_TO_CURRENCY = {
    "chase": "chase_ur",
    "sapphire": "chase_ur",
    "ultimate rewards": "chase_ur",
    "ur": "chase_ur",
    "freedom": "chase_ur",
    "ink": "chase_ur",
    "amex": "amex_mr",
    "american express": "amex_mr",
    "membership rewards": "amex_mr",
    "mr": "amex_mr",
    "gold card": "amex_mr",
    "platinum card": "amex_mr",
    "citi": "citi_typ",
    "thankyou": "citi_typ",
    "thank you": "citi_typ",
    "typ": "citi_typ",
    "premier": "citi_typ",
    "capital one": "capital_one",
    "capitalone": "capital_one",
    "venture": "capital_one",
    "c1": "capital_one",
}


def cards_to_currencies(cards: list[str]) -> list[str]:
    """Infer owned point currencies from free-text card names."""
    found: list[str] = []
    for card in cards:
        c = card.lower()
        for needle, currency in _CARD_TO_CURRENCY.items():
            if needle in c and currency not in found:
                found.append(currency)
    return found


class TravelerProfile(BaseModel):
    """One traveler's preferences. All fields optional so onboarding can be partial."""

    model_config = {"extra": "forbid"}

    # Traveler basics
    home_airports: list[str] = Field(default_factory=list)  # IATA, e.g. ["JFK", "EWR"]
    party: str = "solo"  # solo | couple | family
    seats: int = 1
    pay_pref: str = "both"  # cash | points | both
    cabin: str = "economy"  # economy | premium | business | first
    nonstop_only: bool = False

    # Budget & points
    budget_cash_usd: float = 0.0  # per flight; 0 = no cap
    budget_points: int = 0  # per award; 0 = no cap
    cards: list[str] = Field(default_factory=list)  # free-text card names
    loyalty_programs: list[str] = Field(default_factory=list)

    # Destinations
    current_destinations: list[str] = Field(default_factory=list)
    dream_destinations: list[str] = Field(default_factory=list)
    date_flexibility: str = ""  # free text, e.g. "flexible, prefer spring"
    trip_days: int = 5

    # Hotel (only if wanted)
    want_hotel: bool = False
    hotel_vibe: str = ""  # free text: neighborhood / amenities / vibe
    hotel_min_rating: float = 0.0
    hotel_budget_night_usd: float = 0.0
    hotel_loyalty: list[str] = Field(default_factory=list)

    # Alerts
    alert_min_drop_pct: float = 0.15  # only ping at/below this discount
    alert_frequency: str = "as it happens"
    quiet_hours: str = ""

    # Personalization
    team_name: str = "TravelSearch"
    agent_names: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_AGENT_NAMES))

    # Notifications
    discord_user_id: str = ""  # numeric Discord user id for DMs

    def owned_currencies(self) -> list[str]:
        return cards_to_currencies(self.cards)

    def agent(self, key: str) -> str:
        return self.agent_names.get(key, DEFAULT_AGENT_NAMES.get(key, key.title()))

    def summary(self) -> str:
        home = ", ".join(self.home_airports) or "—"
        cur = ", ".join(self.owned_currencies()) or "none detected"
        lines = [
            "**Your travel profile**",
            f"- Home airports: {home}",
            f"- Party: {self.party} ({self.seats} seat(s)), cabin: {self.cabin}"
            + (", nonstop only" if self.nonstop_only else ""),
            f"- Pays with: {self.pay_pref}"
            + (f", cash budget ≤ ${self.budget_cash_usd:,.0f}" if self.budget_cash_usd else "")
            + (f", points budget ≤ {self.budget_points:,}" if self.budget_points else ""),
            f"- Cards: {', '.join(self.cards) or '—'}  → currencies: {cur}",
            f"- Going to: {', '.join(self.current_destinations) or '—'}",
            f"- Dream list: {', '.join(self.dream_destinations) or '—'}",
        ]
        if self.want_hotel:
            lines.append(
                f"- Hotels: {self.hotel_vibe or 'any vibe'}, ≥{self.hotel_min_rating or 0}★"
                + (f", ≤${self.hotel_budget_night_usd:,.0f}/night" if self.hotel_budget_night_usd else "")
            )
        names = " / ".join(f"{k}={v}" for k, v in self.agent_names.items())
        lines.append(f"- Team: {self.team_name} (agents: {names})")
        lines.append(f"- Discord DM: {'set' if self.discord_user_id else 'not set'}")
        return "\n".join(lines)


def onboarding_questions() -> list[str]:
    """The questions Claude should ask a new traveler, in order."""
    return [
        "Which airport(s) do you usually fly out of? (e.g. JFK, EWR)",
        "Who typically travels — just you, a couple, or a family? How many seats?",
        "Do you want to book with cash, points, or should I show both?",
        "What cabin do you prefer — economy, premium, business, or first?",
        "Nonstop only, or are connections fine?",
        "What's your budget per flight — in cash, in points, or both?",
        "Which credit cards or points do you have? (If you just use one card's points, tell me which.)",
        "Any airline or hotel loyalty programs you already have miles/status in?",
        "Where are you trying to travel right now?",
        "What are your future dream destinations I should keep an eye on?",
        "Roughly when do you want to go, how flexible are your dates, and how long is the trip?",
        "Do you want hotel recommendations too, or just flights?",
        "If hotels: preferred vibe/neighborhood/amenities, minimum star rating, and budget per night?",
        "Which hotel loyalty programs do you use, if any? (Hyatt, Marriott, Hilton…)",
        "How good must a deal be before I ping you? (e.g. only 20%+ below normal, or any good saver)",
        "How often should I alert you, and any quiet hours?",
        "Want to name your four agents? (search, points, itinerary, alerts — defaults: Scout, Banker, Concierge, Herald)",
    ]
