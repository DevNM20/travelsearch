"""Live FX rates via open.er-api.com (keyless). Mock returns a fixed table."""

from __future__ import annotations

import httpx

API_BASE = "https://open.er-api.com/v6/latest"

# Fallback / mock rates expressed as: 1 BASE = N USD.
_MOCK_USD_PER_UNIT = {
    "USD": 1.0,
    "JPY": 0.0067,
    "EUR": 1.08,
    "GBP": 1.27,
}


class FXClient:
    def __init__(self, mock: bool = False, timeout: float = 20.0):
        self.mock = mock
        self.timeout = timeout

    def usd_per_unit(self, currency: str) -> float:
        """Return how many USD one unit of `currency` is worth."""
        currency = currency.upper()
        if currency == "USD":
            return 1.0
        if self.mock:
            return _MOCK_USD_PER_UNIT.get(currency, 0.0)
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(f"{API_BASE}/{currency}")
                resp.raise_for_status()
                rates = (resp.json() or {}).get("rates", {})
            usd_per_currency = rates.get("USD")
            if usd_per_currency:
                return float(usd_per_currency)
        except (httpx.HTTPError, ValueError, KeyError):
            pass
        return _MOCK_USD_PER_UNIT.get(currency, 0.0)
