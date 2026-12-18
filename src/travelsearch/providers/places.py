"""Geocoding via OpenStreetMap Nominatim (keyless) + offline seed POIs.

Nominatim asks automated clients to send a descriptive, generic User-Agent.
We use a project name only — never the user's identity.
"""

from __future__ import annotations

from typing import Optional

import httpx
import yaml

from ..config import DATA_DIR

NOMINATIM = "https://nominatim.openstreetmap.org/search"

_MOCK_COORDS = {
    "shinjuku": (35.6938, 139.7036),
    "shibuya": (35.6580, 139.7016),
    "asakusa": (35.7148, 139.7967),
    "ginza": (35.6717, 139.7650),
    "tokyo": (35.6762, 139.6503),
}


class PlacesClient:
    def __init__(self, mock: bool = False, timeout: float = 20.0):
        self.mock = mock
        self.timeout = timeout
        self._seed: Optional[dict] = None

    def geocode(self, query: str) -> Optional[tuple[float, float]]:
        key = query.strip().lower().split(",")[0]
        if self.mock:
            return _MOCK_COORDS.get(key)
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(
                    NOMINATIM,
                    params={"q": query, "format": "json", "limit": 1},
                    headers={"User-Agent": "travelsearch-bot/0.1"},
                )
                resp.raise_for_status()
                data = resp.json()
            if data:
                return float(data[0]["lat"]), float(data[0]["lon"])
        except (httpx.HTTPError, ValueError, KeyError, IndexError):
            pass
        return _MOCK_COORDS.get(key)

    def seed_pois(self, neighborhood: str) -> list[dict]:
        """Offline fallback POIs from data/seed_pois.yaml."""
        if self._seed is None:
            path = DATA_DIR / "seed_pois.yaml"
            with open(path) as f:
                self._seed = yaml.safe_load(f) or {}
        return list(self._seed.get(neighborhood, []))
