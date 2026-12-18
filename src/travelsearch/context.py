"""Shared runtime context handed to every stage (config, DB, providers)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .config import Settings
from .providers.discord import DiscordClient
from .providers.discord_bot import DiscordBot
from .providers.fx import FXClient
from .providers.places import PlacesClient
from .providers.seats_aero import SeatsAeroClient
from .providers.travelpayouts import TravelpayoutsClient


@dataclass
class AgentContext:
    settings: Settings
    conn: sqlite3.Connection
    seats: SeatsAeroClient
    fares: TravelpayoutsClient
    fx: FXClient
    places: PlacesClient
    discord: DiscordClient
    discord_bot: DiscordBot
    use_llm: bool = True

    @classmethod
    def build(cls, settings: Settings, conn: sqlite3.Connection, use_llm: bool) -> "AgentContext":
        mock = settings.mock
        return cls(
            settings=settings,
            conn=conn,
            seats=SeatsAeroClient(settings.seats_aero_api_key, mock=mock),
            fares=TravelpayoutsClient(settings.travelpayouts_token, mock=mock),
            fx=FXClient(mock=mock),
            places=PlacesClient(mock=mock),
            discord=DiscordClient(settings.discord_webhook_url, mock=mock),
            discord_bot=DiscordBot(settings.discord_bot_token, mock=mock),
            use_llm=use_llm,
        )
