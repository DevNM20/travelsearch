"""Seats.aero Partner API client for award availability.

In mock mode it reads tests/fixtures/seats_aero_sample.json so the whole
pipeline runs offline. The real request shape follows the Seats.aero Partner
API (GET /partnerapi/search with a Partner-Authorization header); parsing is
defensive because field availability varies by source program.
"""

from __future__ import annotations

import json
from typing import Optional

import httpx

from ..config import FIXTURES_DIR

API_BASE = "https://seats.aero/partnerapi"
_CABIN_PREFIX = {"economy": "Y", "premium": "W", "business": "J", "first": "F"}


def _to_int(v, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _to_float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _parse_entries(raw: list[dict], cabins: list[str]) -> list[dict]:
    """Flatten Seats.aero availability rows into one dict per (row, cabin)."""
    out: list[dict] = []
    for row in raw:
        route = row.get("Route") or {}
        origin = route.get("OriginAirport") or row.get("OriginAirport", "")
        dest = route.get("DestinationAirport") or row.get("DestinationAirport", "")
        program = row.get("Source") or row.get("source") or "unknown"
        date = row.get("Date") or row.get("date") or ""
        for cabin in cabins:
            p = _CABIN_PREFIX.get(cabin)
            if not p:
                continue
            if not row.get(f"{p}Available", False):
                continue
            miles = _to_int(row.get(f"{p}MileageCost"))
            if miles <= 0:
                continue
            out.append(
                {
                    "program": str(program).lower(),
                    "cabin": cabin,
                    "date": date,
                    "miles": miles,
                    "taxes_usd": _to_float(row.get(f"{p}TaxesFees")),
                    "seats": _to_int(row.get(f"{p}RemainingSeats"), 1),
                    "origin": origin,
                    "destination": dest,
                }
            )
    return out


class SeatsAeroClient:
    def __init__(self, api_key: Optional[str], mock: bool = False, timeout: float = 30.0):
        self.api_key = api_key
        self.mock = mock
        self.timeout = timeout

    def search(
        self,
        origin: str,
        destination: str,
        start_date: str,
        end_date: str,
        cabins: list[str],
        programs: Optional[list[str]] = None,
    ) -> list[dict]:
        if self.mock:
            raw = self._load_fixture()
        else:
            raw = self._fetch(origin, destination, start_date, end_date)

        entries = _parse_entries(raw, cabins)
        if programs:
            wanted = {p.lower() for p in programs}
            entries = [e for e in entries if e["program"] in wanted]
        return entries

    def _load_fixture(self) -> list[dict]:
        path = FIXTURES_DIR / "seats_aero_sample.json"
        with open(path) as f:
            return (json.load(f) or {}).get("data", [])

    def _fetch(self, origin: str, destination: str, start_date: str, end_date: str) -> list[dict]:
        if not self.api_key:
            raise RuntimeError(
                "SEATS_AERO_API_KEY is not set. Set it in .env, or run with TRAVELSEARCH_MOCK=1."
            )
        params = {
            "origin_airport": origin,
            "destination_airport": destination,
            "start_date": start_date,
            "end_date": end_date,
            "take": 100,
        }
        headers = {
            "Partner-Authorization": self.api_key,
            "Accept": "application/json",
            "User-Agent": "travelsearch-bot/0.1",
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(f"{API_BASE}/search", params=params, headers=headers)
            resp.raise_for_status()
            body = resp.json()
        if isinstance(body, dict):
            return body.get("data", [])
        return body if isinstance(body, list) else []
