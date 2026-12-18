"""Transfer-partner ruleset loader shared by the Watcher and Strategist."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import Optional

import yaml

from .config import DATA_DIR


@lru_cache(maxsize=1)
def load_ruleset() -> dict:
    with open(DATA_DIR / "transfer_partners.yaml") as f:
        return yaml.safe_load(f) or {}


def currencies() -> dict:
    return load_ruleset().get("currencies", {})


def active_bonus(currency: str, program: str, today: Optional[date] = None) -> float:
    today = today or date.today()
    for b in load_ruleset().get("bonuses", []):
        if b.get("from") == currency and b.get("to") == program:
            try:
                exp = date.fromisoformat(str(b.get("expires")))
            except (TypeError, ValueError):
                continue
            if exp >= today:
                return float(b.get("bonus_pct", 0.0))
    return 0.0


def reachable_programs(owned_currencies: list[str]) -> set[str]:
    """Programs the traveler can actually reach via their owned point currencies.

    If `owned_currencies` is empty, every program in the ruleset is reachable.
    """
    curs = currencies()
    selected = owned_currencies or list(curs.keys())
    programs: set[str] = set()
    for code in selected:
        partners = (curs.get(code) or {}).get("partners") or {}
        programs.update(partners.keys())
    return programs
