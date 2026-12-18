"""Travelpayouts (Aviasales) Data API client for cash flight prices — free tier.

Replaces the decommissioned Amadeus Self-Service API (shut down 2026-07-17).
Travelpayouts is a free affiliate network: sign up, connect the Aviasales
program, and copy the API token from your profile. No card, no approval wait.

The Data API returns the cheapest fares seen by Aviasales users on a route in
the last few days (cached, not live-to-the-second) — which is exactly what a
deal watcher needs. Docs: https://travelpayouts-data-api.readthedocs.io/

In mock mode it reads tests/fixtures/travelpayouts_sample.json so the cash
monitor runs fully offline. Auth is a single token (TRAVELPAYOUTS_TOKEN),
sent as the X-Access-Token header so it never lands in a URL or log.
"""

from __future__ import annotations

import json
from typing import Optional

import httpx

from ..config import FIXTURES_DIR

API_BASE = "https://api.travelpayouts.com"
# v3 "cheapest fares for specific dates" endpoint.
_PRICES_PATH = "/aviasales/v3/prices_for_dates"
_AVIASALES_WEB = "https://www.aviasales.com"


def _to_float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _parse_offers(raw: list[dict], cabin: str) -> list[dict]:
    """Normalize Travelpayouts rows into the shared cash-fare dict shape."""
    out: list[dict] = []
    for item in raw:
        total = _to_float(item.get("price"))
        if total <= 0:
            continue
        carrier = (item.get("airline") or "").strip() or "??"
        dep = (item.get("departure_at") or "")[:10]
        ret = (item.get("return_at") or "")[:10]  # present on round-trip rows
        stops = int(item.get("transfers") or 0)
        link = item.get("link") or ""
        out.append(
            {
                "carrier": carrier,
                # Data API returns prices already in the requested currency.
                # For a round trip this is the full both-legs total.
                "price_usd": total,
                "price_original": total,
                "currency": "USD",
                "date": dep,
                "return_date": ret,
                "cabin": cabin,
                "stops": stops,
                "deep_link": (_AVIASALES_WEB + link) if link else "",
            }
        )
    return out


class TravelpayoutsClient:
    def __init__(
        self,
        token: Optional[str],
        mock: bool = False,
        base_url: str = API_BASE,
        timeout: float = 30.0,
    ):
        self.token = token
        self.mock = mock
        self.base_url = base_url
        self.timeout = timeout

    def search(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        cabin: str = "economy",
        currency: str = "usd",
        max_offers: int = 30,
        return_date: str = "",
    ) -> list[dict]:
        """Cheapest fares for a route. With return_date set, prices ROUND TRIPS
        (both legs in one total); without it, one-way outbound fares."""
        if self.mock:
            raw = self._load_fixture()
        else:
            raw = self._fetch(origin, destination, departure_date, currency, max_offers, return_date)
        return _parse_offers(raw, cabin)

    def _load_fixture(self) -> list[dict]:
        with open(FIXTURES_DIR / "travelpayouts_sample.json") as f:
            return (json.load(f) or {}).get("data", [])

    def _fetch(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        currency: str,
        max_offers: int,
        return_date: str = "",
    ) -> list[dict]:
        if not self.token:
            raise RuntimeError(
                "TRAVELPAYOUTS_TOKEN is not set. Get a free token at "
                "https://www.travelpayouts.com (profile → API token), or run "
                "with TRAVELSEARCH_MOCK=1."
            )
        params = {
            "origin": origin,
            "destination": destination,
            "departure_at": departure_date,
            "currency": currency.lower(),
            # Round trip when a return date is given, else one-way outbound.
            "one_way": "false" if return_date else "true",
            "direct": "false",
            "sorting": "price",
            "limit": max_offers,
        }
        if return_date:
            params["return_at"] = return_date
        headers = {
            "X-Access-Token": self.token,
            "Accept": "application/json",
            "User-Agent": "travelsearch-bot/0.1",
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(
                f"{self.base_url}{_PRICES_PATH}", params=params, headers=headers
            )
            resp.raise_for_status()
            body = resp.json() or {}
        if not body.get("success", True):
            raise RuntimeError(f"Travelpayouts error: {body.get('error') or body}")
        return body.get("data", [])
