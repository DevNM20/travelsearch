"""Discord DM sender via a bot token.

A webhook can only post to a channel; to DM a person you need a bot that shares
a server with them and is allowed to DM. Flow: open (or reuse) a DM channel with
the user, then post the message there.

In mock mode (or without a token/user id) it prints instead of sending.
"""

from __future__ import annotations

from typing import Optional

import httpx

API = "https://discord.com/api/v10"


class DiscordBot:
    def __init__(self, bot_token: Optional[str], mock: bool = False, timeout: float = 20.0):
        self.bot_token = bot_token
        self.mock = mock
        self.timeout = timeout

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bot {self.bot_token}",
            "Content-Type": "application/json",
            "User-Agent": "travelsearch-bot/0.1",
        }

    def dm(self, user_id: str, content: str, embeds: Optional[list[dict]] = None) -> bool:
        payload: dict = {"content": content[:1900]}
        if embeds:
            payload["embeds"] = embeds

        if self.mock or not self.bot_token or not user_id:
            print("\n===== DISCORD DM (mock) =====")
            print(f"to user {user_id or '<unset>'}:")
            print(content)
            if embeds:
                for e in embeds:
                    print(f"[embed] {e.get('title', '')}")
            print("=============================\n")
            return True

        with httpx.Client(timeout=self.timeout, headers=self._headers()) as client:
            # 1) open a DM channel with the user
            ch = client.post(f"{API}/users/@me/channels", json={"recipient_id": str(user_id)})
            ch.raise_for_status()
            channel_id = ch.json()["id"]
            # 2) post the message
            msg = client.post(f"{API}/channels/{channel_id}/messages", json=payload)
            msg.raise_for_status()
        return True
