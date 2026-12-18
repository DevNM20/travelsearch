"""Pydantic domain models passed between pipeline stages (strict schemas)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AskQuery(BaseModel):
    """Structured form of a free-text request, parsed by the intake agent."""

    model_config = {"extra": "forbid"}

    origin: str  # IATA airport/metro code
    destination: str  # IATA airport/metro code
    destination_city: str = ""  # human name, for the itinerary
    search_type: str = "both"  # "award" | "cash" | "both"
    cabins: list[str] = Field(default_factory=lambda: ["business"])
    start_date: str = ""  # ISO; empty → default window
    end_date: str = ""
    max_points: int = 0  # award target; 0 = ignore (just use drop/new-seat)
    max_price_usd: float = 0.0  # cash target; 0 = ignore (just use drop)
    neighborhoods: list[str] = Field(default_factory=list)
    trip_days: int = 5


class AwardOption(BaseModel):
    """A single award-availability result for a route/date/program/cabin."""

    model_config = {"extra": "forbid"}

    program: str
    cabin: str  # "business" | "first" | "economy" | "premium"
    date: str  # ISO date the seat is available
    miles: int
    taxes_usd: float
    seats: int
    airline: str = ""
    alliance: str = ""


class FlightDeal(BaseModel):
    """Stage 1 output: a route whose award price/availability cleared the guardrail."""

    model_config = {"extra": "forbid"}

    route_id: str
    origin: str
    destination: str
    best_option: AwardOption
    options: list[AwardOption] = Field(default_factory=list)
    baseline_miles: Optional[int] = None
    drop_pct: float = 0.0
    reason: str = ""  # why this fired: "price_drop" | "new_saver_seat"
    found_at: datetime = Field(default_factory=_now)

    def dedupe_key(self) -> str:
        o = self.best_option
        return f"{self.route_id}:{o.program}:{o.cabin}:{o.date}:{o.miles}"


class TransferPath(BaseModel):
    """A way to fund the award from a transferable-points currency."""

    model_config = {"extra": "forbid"}

    from_currency: str  # e.g. "chase_ur"
    from_currency_name: str
    to_program: str  # e.g. "ana"
    to_program_name: str
    ratio: float  # effective ratio incl. active bonus
    bonus_pct: float  # active transfer bonus applied (0 if none)
    points_needed: int  # transferable points required for the award
    affordable: bool
    alliance: str = ""
    low_surcharge: bool = False


class AwardStrategy(BaseModel):
    """Stage 2 output: cheapest viable points path for a FlightDeal."""

    model_config = {"extra": "forbid"}

    route_id: str
    program: str
    cabin: str
    award_miles: int
    recommended_path: Optional[TransferPath] = None
    alternative_paths: list[TransferPath] = Field(default_factory=list)
    est_surcharge_usd: float = 0.0
    sweet_spot: bool = False
    notes: str = ""


class POI(BaseModel):
    model_config = {"extra": "forbid"}

    name: str
    category: str  # "food" | "activity" | "transit"
    neighborhood: str
    rating: float = 0.0
    lat: Optional[float] = None
    lon: Optional[float] = None


class NeighborhoodCluster(BaseModel):
    model_config = {"extra": "forbid"}

    name: str
    pois: list[POI] = Field(default_factory=list)
    note: str = ""


class Itinerary(BaseModel):
    """Stage 3 output: neighborhood-clustered plan with daily budgets."""

    model_config = {"extra": "forbid"}

    destination: str
    currency: str = "JPY"
    usd_rate: float = 0.0  # 1 local unit = usd_rate USD
    clusters: list[NeighborhoodCluster] = Field(default_factory=list)
    daily_food_local: float = 0.0
    daily_transit_local: float = 0.0
    daily_total_local: float = 0.0
    daily_total_usd: float = 0.0
    trip_days: int = 1
    summary_md: str = ""


class Digest(BaseModel):
    """Stage 4 output: the assembled award alert."""

    model_config = {"extra": "forbid"}

    kind: str = "award"
    title: str
    deal: FlightDeal
    strategy: AwardStrategy
    itinerary: Itinerary
    booking_url: str = ""
    transfer_steps: list[str] = Field(default_factory=list)
    markdown: str = ""


class CashFare(BaseModel):
    """A single cash flight offer for a route/date/cabin."""

    model_config = {"extra": "forbid"}

    carrier: str
    price_usd: float
    currency: str = "USD"
    price_original: float = 0.0
    date: str = ""  # outbound departure date (ISO)
    return_date: str = ""  # return date (ISO); set on round trips, "" = one-way
    cabin: str = "economy"
    stops: int = 0
    booking_url: str = ""  # direct link to this fare (from the data provider)
    # True when price_usd is the sum of two separate one-way fares (used when the
    # feed has no native round-trip price for the exact dates). The real round
    # trip is usually equal or cheaper; the booking link is still round-trip.
    estimated: bool = False


class CashDeal(BaseModel):
    """Cash-fare monitor output: a fare that cleared the cash guardrail."""

    model_config = {"extra": "forbid"}

    route_id: str
    origin: str
    destination: str
    best_fare: CashFare
    fares: list[CashFare] = Field(default_factory=list)
    baseline_price_usd: Optional[float] = None
    drop_pct: float = 0.0
    reason: str = ""  # "cash_price_drop" | "under_target_price"
    found_at: datetime = Field(default_factory=_now)

    def dedupe_key(self) -> str:
        f = self.best_fare
        return f"cash:{self.route_id}:{f.carrier}:{f.cabin}:{f.date}:{int(f.price_usd)}"


class CashDigest(BaseModel):
    """Assembled cash-fare alert."""

    model_config = {"extra": "forbid"}

    kind: str = "cash"
    title: str
    deal: CashDeal
    itinerary: Itinerary
    booking_url: str = ""
    markdown: str = ""
