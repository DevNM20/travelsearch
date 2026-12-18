"""Discord webhook sender. In mock mode it prints the payload instead of posting."""

from __future__ import annotations

from typing import Optional

import httpx


class DiscordClient:
    def __init__(self, webhook_url: Optional[str], mock: bool = False, timeout: float = 20.0):
        self.webhook_url = webhook_url
        self.mock = mock
        self.timeout = timeout

    def send(self, content: str, embeds: Optional[list[dict]] = None) -> bool:
        payload: dict = {"content": content[:1900]}
        if embeds:
            payload["embeds"] = embeds

        if self.mock or not self.webhook_url:
            print("\n===== DISCORD (mock) =====")
            print(content)
            if embeds:
                for e in embeds:
                    print(f"[embed] {e.get('title', '')}")
                    if e.get("description"):
                        print(e["description"])
            print("==========================\n")
            return True

        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(self.webhook_url, json=payload)
            resp.raise_for_status()
        return True
