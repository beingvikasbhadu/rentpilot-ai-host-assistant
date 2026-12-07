import os
from zoneinfo import ZoneInfo

# The business's local time zone: every date a guest sees is in this zone.
TZ = ZoneInfo(os.getenv("BUSINESS_TZ", "America/Los_Angeles"))

# Optional. Without a key, replies come from the built-in multilingual templates (app/language.py).
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
# Cost guard for the public demo: model calls per day across all visitors, and per visitor.
OPENAI_DAILY_LIMIT = int(os.getenv("OPENAI_DAILY_LIMIT", "300"))
OPENAI_SESSION_LIMIT = int(os.getenv("OPENAI_SESSION_LIMIT", "25"))

# Public demo: every visitor gets a private sandbox with simulated data.
MAX_SESSIONS = int(os.getenv("MAX_SESSIONS", "300"))
SESSION_IDLE_SECONDS = 2 * 60 * 60

# How long the watchdog waits before restarting a crashed assistant.
WATCHDOG_RESTART_SECONDS = 4
