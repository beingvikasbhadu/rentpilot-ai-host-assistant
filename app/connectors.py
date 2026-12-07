"""How the assistant reads and sends messages on the rental platform.

The demo uses SimulatedInbox (fake data in the local database). The real install swaps in
PlaywrightInbox: the same two methods, driving the platform's website in a dedicated browser
profile that the host logs into once. The assistant never sees or stores the host's password.

Before going live, check the platform's terms of service. If it offers an official API or an
approved messaging integration, use that instead of browser automation.
"""

from __future__ import annotations

from typing import Protocol


class InboxConnector(Protocol):
    def read_messages(self, session) -> list[dict]:
        """Guest messages currently visible in the inbox: {id, reservation_id, body, sent_at}."""

    def send_message(self, session, reservation_id: int, text: str) -> str:
        """Post a reply in the trip's conversation; returns the platform's message id."""


class SimulatedInbox:
    def read_messages(self, session) -> list[dict]:
        # The real inbox shows recent conversations; the assistant may see the same message many times.
        return session.all(
            "SELECT id, reservation_id, body, sent_at FROM platform_messages WHERE sender = 'guest' ORDER BY sent_at DESC LIMIT 50"
        )[::-1]

    def send_message(self, session, reservation_id: int, text: str) -> str:
        msg_id = session.next_platform_id()
        session.run(
            "INSERT INTO platform_messages (id, reservation_id, sender, body, sent_at) VALUES (?, ?, 'host', ?, ?)",
            msg_id, reservation_id, text, session.now(),
        )
        return msg_id


class PlaywrightInbox:
    """Production connector outline. Selectors are filled in once the platform is known.

    - Runs Chromium with a persistent profile folder (user_data_dir) on the host's PC.
    - The host logs in once in that window; the session cookie stays in the profile.
    - Reads conversations at a human pace (every 1-2 minutes), never in parallel.
    - Message ids come from the page (data attributes or URLs), which is what the
      duplicate guard keys on.
    """

    SELECTORS = {
        "inbox_url": "https://<platform>/inbox",
        "thread": "[data-testid='conversation']",
        "message": "[data-testid='message']",
        "composer": "textarea[name='message']",
        "send": "button[type='submit']",
    }

    def __init__(self, profile_dir: str):
        self.profile_dir = profile_dir

    def read_messages(self, session) -> list[dict]:  # pragma: no cover - needs the real platform
        raise NotImplementedError("Configured during setup on the host's PC")

    def send_message(self, session, reservation_id: int, text: str) -> str:  # pragma: no cover
        raise NotImplementedError("Configured during setup on the host's PC")


inbox: InboxConnector = SimulatedInbox()
