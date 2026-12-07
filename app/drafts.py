"""Drafting replies: OpenAI when a key is configured, the built-in templates otherwise (and as a fallback)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import date

from . import config
from .language import INTENT_LABELS, LANGUAGES, detect_intent, detect_language, render

INTENTS = ["damage", "refund", "cancel", "extend", "late", "pickup", "return", "fuel", "thanks", "general"]

_quota_lock = threading.Lock()
_quota = {"day": date.today(), "calls": 0}


def engine_name() -> str:
    return "openai" if config.OPENAI_API_KEY else "templates"


def local_draft(ctx: dict, text: str) -> dict:
    lang = detect_language(text)
    intent, confidence = detect_intent(text)
    template = {"extend": "extend_" + ctx["extend"]}.get(intent, intent)
    reply = render(template, lang, ctx, with_back=intent == "pickup")
    return {
        "language": lang,
        "intent": intent,
        "confidence": confidence,
        "reply": reply,
        "reply_en": None if lang == "en" else render(template, "en", ctx, with_back=intent == "pickup"),
        "message_en": None,
        "engine": "templates",
    }


def draft_reply(session, ctx: dict, text: str) -> dict:
    if config.OPENAI_API_KEY and session.ai_calls < config.OPENAI_SESSION_LIMIT and _take_quota():
        session.ai_calls += 1
        try:
            return _openai_draft(ctx, text)
        except Exception as exc:  # network error, timeout, bad JSON: never leave the guest without a draft
            session.log(f"OpenAI did not answer ({type(exc).__name__}); used the built-in templates instead.", "warn")
    return local_draft(ctx, text)


def scheduled(ctx: dict, kind: str) -> tuple[str, str | None, str]:
    """Welcome, pickup and return messages use the host's fixed wording, in the guest's language."""
    lang = ctx["guest_language"] if ctx["guest_language"] in LANGUAGES else "en"
    template = {"welcome": "welcome", "pickup_info": "pickup", "return_reminder": "return_reminder"}[kind]
    with_back = kind == "welcome"
    text = render(template, lang, ctx, with_back)
    return text, None if lang == "en" else render(template, "en", ctx, with_back), lang


def _take_quota() -> bool:
    with _quota_lock:
        if _quota["day"] != date.today():
            _quota.update(day=date.today(), calls=0)
        if _quota["calls"] >= config.OPENAI_DAILY_LIMIT:
            return False
        _quota["calls"] += 1
        return True


def _openai_draft(ctx: dict, text: str) -> dict:
    trip = {
        "trip_code": ctx["code"],
        "guest_first_name": ctx["guest"],
        "returning_guest_trip_number": ctx["trip_no"],
        "vehicle": ctx["vehicle"],
        "plate": ctx["plate"],
        "pickup_and_return_location": ctx["location"],
        "lockbox_code": ctx["lockbox"],
        "trip_start": ctx["start"].isoformat(),
        "trip_end": ctx["end"].isoformat(),
        "extension": {"free": "car is free after the trip", "busy": "car is booked right after the trip",
                      "until": f"car is free until {ctx['free_until'].isoformat() if ctx['free_until'] else ''}"}[ctx["extend"]],
        "late_return_grace_minutes": ctx["grace"],
        "late_fee_per_hour_usd": ctx["late_fee"],
        "host_name": ctx["host"],
        "business": ctx["business"],
    }
    system = (
        f"You write replies for {ctx['business']}, a car rental host on a peer-to-peer rental platform. "
        "Reply to the guest's latest message in the guest's language, warmly and briefly (under 70 words), "
        f"and sign as {ctx['host']}. Use only facts from the trip details and host instructions. Never invent "
        "prices, refunds, discounts, availability or policies; if unsure, say the host will check and reply soon. "
        "Return JSON with keys: language (ISO 639-1 code), intent (one of: " + ", ".join(INTENTS) + "), "
        "confidence (0 to 1, how sure you are the reply is correct and complete), reply, "
        "reply_en (the reply in English), message_en (the guest's message in English)."
    )
    user = json.dumps({
        "host_instructions": ctx["instructions"],
        "trip": trip,
        "recent_conversation": ctx["thread"],
        "guest_message": text,
    }, ensure_ascii=False)
    body = json.dumps({
        "model": config.OPENAI_MODEL,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=25) as res:
        content = json.loads(res.read())["choices"][0]["message"]["content"]
    data = json.loads(content)
    reply = str(data.get("reply", "")).strip()
    if not reply:
        raise ValueError("empty reply")
    intent = data.get("intent") if data.get("intent") in INTENTS else "general"
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    lang = str(data.get("language", "en"))[:5].lower()
    return {
        "language": lang,
        "intent": intent,
        "confidence": round(confidence, 2),
        "reply": reply[:1200],
        "reply_en": None if lang == "en" else (str(data.get("reply_en") or "")[:1200] or None),
        "message_en": None if lang == "en" else (str(data.get("message_en") or "")[:1200] or None),
        "engine": "openai",
    }


def topic_label(intent: str) -> str:
    return INTENT_LABELS.get(intent, intent.title())
