"""Configuration: load .env + config.yaml into typed settings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

# Repo root = two levels up from this file (src/travelsearch/config.py).
REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


class DateWindow(BaseModel):
    start: str
    end: str

    @field_validator("start", "end", mode="before")
    @classmethod
    def _as_iso(cls, v):
        # YAML parses bare YYYY-MM-DD into date objects; keep them as ISO strings.
        return v.isoformat() if hasattr(v, "isoformat") else str(v)


class CashConfig(BaseModel):
    enabled: bool = False
    cabin: str = "economy"  # economy | premium | business | first
    max_price_usd: float = 0.0  # fire when a fare is at/below this (0 = ignore absolute)
    sample_every_days: int = 3  # how densely to sample dates in each window
    max_samples: int = 10  # cap API calls per window
    # Round-trip search. Everything is a round trip (never one-way). With an
    # explicit return_date we price exactly that outbound/return pair; otherwise
    # each sampled departure is paired with a return stay_days later.
    return_date: str = ""
    stay_days: int = 0  # length of the return trip when no explicit return_date


class RouteConfig(BaseModel):
    id: str
    origin: str
    destination: str
    destination_city: str = ""  # human name for the itinerary (optional)
    programs: list[str] = Field(default_factory=list)
    cabins: list[str] = Field(default_factory=lambda: ["business"])
    date_windows: list[DateWindow] = Field(default_factory=list)
    neighborhoods: list[str] = Field(default_factory=list)
    trip_days: int = 5
    # Absolute award target: fire when miles are at/below this (0 = ignore,
    # rely only on drop vs baseline / new saver seat).
    award_max_points: int = 0
    cash: CashConfig = Field(default_factory=CashConfig)


class Thresholds(BaseModel):
    drop_pct: float = 0.15
    flag_new_saver_seats: bool = True
    max_surcharge_usd: float = 400.0


class Settings(BaseModel):
    db_path: str = "travelsearch.db"
    point_balances: dict[str, int] = Field(default_factory=dict)
    # Transferable-point currencies you actually hold. Restricts award search to
    # programs you can reach. Empty = consider every currency in the ruleset.
    owned_currencies: list[str] = Field(default_factory=list)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    home_currency: str = "USD"
    routes: list[RouteConfig] = Field(default_factory=list)

    # Secrets / runtime (from env, not the yaml).
    seats_aero_api_key: Optional[str] = None
    travelpayouts_token: Optional[str] = None  # free Travelpayouts/Aviasales Data API token
    discord_webhook_url: Optional[str] = None
    discord_bot_token: Optional[str] = None
    discord_user_id: Optional[str] = None  # DM recipient; survives the ephemeral DB
    connector_token: Optional[str] = None  # shared secret guarding the MCP server
    # Routes the background watcher checks on a schedule, from $WATCH_ROUTES.
    # Format: "ORIGIN-DEST[:MAXUSD][:City]" entries, comma-separated.
    # e.g. "JFK-HND:700:Tokyo,JFK-LHR:500:London"
    watch_routes: str = ""
    anthropic_api_key: Optional[str] = None
    mock: bool = False
    model: str = "claude-opus-5-5"

    def route(self, route_id: str) -> Optional[RouteConfig]:
        return next((r for r in self.routes if r.id == route_id), None)


def load_settings(config_path: Optional[str] = None) -> Settings:
    """Load .env then config.yaml (env overrides for secrets/mock)."""
    load_dotenv(REPO_ROOT / ".env")

    path = config_path or os.environ.get("TRAVELSEARCH_CONFIG") or str(REPO_ROOT / "config.yaml")
    data: dict = {}
    if Path(path).exists():
        with open(path) as f:
            data = yaml.safe_load(f) or {}

    settings = Settings(**data)

    settings.seats_aero_api_key = os.environ.get("SEATS_AERO_API_KEY") or None
    settings.travelpayouts_token = os.environ.get("TRAVELPAYOUTS_TOKEN") or None
    settings.discord_webhook_url = os.environ.get("DISCORD_WEBHOOK_URL") or None
    settings.discord_bot_token = os.environ.get("DISCORD_BOT_TOKEN") or None
    settings.discord_user_id = os.environ.get("DISCORD_USER_ID") or None
    settings.connector_token = os.environ.get("CONNECTOR_TOKEN") or None
    settings.watch_routes = os.environ.get("WATCH_ROUTES", "") or ""
    settings.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY") or None
    settings.mock = os.environ.get("TRAVELSEARCH_MOCK", "0") in ("1", "true", "True")
    if os.environ.get("TRAVELSEARCH_DB"):
        settings.db_path = os.environ["TRAVELSEARCH_DB"]

    return settings
