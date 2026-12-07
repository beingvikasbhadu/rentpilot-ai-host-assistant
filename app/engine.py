"""The assistant: watches the inbox, drafts replies, routes sensitive ones to the host, sends scheduled
messages, and recovers from crashes without sending anything twice."""

from __future__ import annotations

import random
import time
from collections import Counter
from datetime import timedelta

from . import config, drafts
from .connectors import inbox
from .language import FLAGS, LANGUAGES, fmt_when
from .store import APPROVAL_TOPICS, Session, schedule_trip


class ActionError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def lang_name(code: str) -> str:
    return LANGUAGES.get(code, code.upper())


# ---------- main loop


def tick(s: Session) -> None:
    """One pass of the assistant. Runs on every dashboard refresh (every 2 s) for this sandbox."""
    with s.lock:
        s.last_seen = time.time()
        if s.crashed_at is not None:
            if time.time() - s.crashed_at >= config.WATCHDOG_RESTART_SECONDS:
                _recover(s)
            return
        if not s.running:
            return
        s.last_check = s.now()
        check_inbox(s)
        run_schedule(s)


def check_inbox(s: Session) -> int:
    """Handle every new guest message. Returns how many visible messages were already handled."""
    already = 0
    for m in inbox.read_messages(s):
        if s.one("SELECT 1 FROM handled WHERE message_id = ?", m["id"]):
            already += 1
            continue
        handle_message(s, m)
    return already


def handle_message(s: Session, m: dict) -> None:
    # Claim the message first. INSERT OR IGNORE on the primary key means only one pass can ever win.
    if s.run("INSERT OR IGNORE INTO handled (message_id, handled_at) VALUES (?, ?)", m["id"], s.now()).rowcount == 0:
        return
    ctx = s.context(m["reservation_id"])
    d = drafts.draft_reply(s, ctx, m["body"])
    reason = approval_reason(s, d["intent"], d["confidence"])
    reply_id = s.run(
        """INSERT INTO replies (reservation_id, message_id, kind, language, intent, confidence, engine, needs_approval, reason,
               draft, draft_en, message_en, status, created_at)
           VALUES (?, ?, 'reply', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
        m["reservation_id"], m["id"], d["language"], d["intent"], d["confidence"], d["engine"], int(reason is not None),
        reason, d["reply"], d["reply_en"], d["message_en"], s.now(),
    ).lastrowid
    who = f"{ctx['guest_full']} ({lang_name(d['language'])}, {drafts.topic_label(d['intent']).lower()})"
    if reason is None:
        send_reply(s, reply_id, d["reply"], "auto")
        s.log(f"Replied automatically to {who}.")
    else:
        _ask_host(s, reply_id, ctx, reason, m["body"], d)
        s.log(f"Held the reply to {who} for your approval: {reason.lower()}.", "warn")


def approval_reason(s: Session, intent: str, confidence: float) -> str | None:
    if s.settings["approval"].get(intent):
        return f"{drafts.topic_label(intent)}"
    if confidence < 0.6:
        return "Not sure how to answer"
    if not s.settings["auto_send"]:
        return "Auto-send is off"
    return None


def _ask_host(s: Session, reply_id: int, ctx: dict, reason: str, guest_text: str | None, d: dict) -> None:
    flag = FLAGS.get(d["language"], "🌐")
    lines = [f"⚠️ Needs your OK · {reason}", f"{ctx['guest_full']} · {ctx['vehicle']} · {ctx['code']}"]
    if ctx["trip_no"] > 1:
        lines[-1] += f" · returning guest, trip #{ctx['trip_no']}"
    if guest_text:
        lines += ["", f"💬 {flag} “{guest_text}”"]
        if d.get("message_en"):
            lines.append(f"🇺🇸 “{d['message_en']}”")
    lines += ["", f"✍️ Draft ({lang_name(d['language'])}):", d["reply"]]
    if d.get("reply_en"):
        lines += ["", f"English: {d['reply_en']}"]
    s.telegram("approval", "\n".join(lines), reply_id)


def send_reply(s: Session, reply_id: int, text: str, decided_by: str) -> None:
    r = s.one("SELECT * FROM replies WHERE id = ?", reply_id)
    # Mark as sent before posting, conditionally: a double tap on Approve cannot send twice.
    if s.run("UPDATE replies SET status = 'sent', decided_by = ?, final = ?, sent_at = ? WHERE id = ? AND status = 'pending'",
             decided_by, text, s.now(), reply_id).rowcount == 0:
        raise ActionError(409, "This reply was already handled.")
    platform_id = inbox.send_message(s, r["reservation_id"], text)
    s.run("UPDATE replies SET platform_message_id = ? WHERE id = ?", platform_id, reply_id)


def run_schedule(s: Session) -> None:
    for row in s.all("SELECT * FROM schedule WHERE done_at IS NULL AND due_at <= ? ORDER BY due_at", s.now()):
        if s.run("UPDATE schedule SET done_at = ? WHERE id = ? AND done_at IS NULL", s.now(), row["id"]).rowcount == 0:
            continue
        ctx = s.context(row["reservation_id"])
        text, text_en, lang = drafts.scheduled(ctx, row["kind"])
        reason = None if s.settings["auto_send"] else "Auto-send is off"
        reply_id = s.run(
            """INSERT INTO replies (reservation_id, kind, language, intent, confidence, engine, needs_approval, reason, draft, draft_en,
                   status, created_at)
               VALUES (?, ?, ?, ?, 1, 'templates', ?, ?, ?, ?, 'pending', ?)""",
            row["reservation_id"], row["kind"], lang, row["kind"], int(reason is not None), reason, text, text_en, s.now(),
        ).lastrowid
        label = drafts.topic_label(row["kind"]).lower()
        if reason is None:
            send_reply(s, reply_id, text, "auto")
            s.log(f"Sent the {label} to {ctx['guest_full']} ({lang_name(lang)}).")
        else:
            _ask_host(s, reply_id, ctx, reason, None, {"language": lang, "reply": text, "reply_en": text_en})
            s.log(f"The {label} for {ctx['guest_full']} is waiting for your approval (auto-send is off).", "warn")


def _recover(s: Session) -> None:
    down = round(time.time() - s.crashed_at)
    s.crashed_at = None
    s.running = True
    s.last_check = s.now()
    # A restarted browser reads the whole visible inbox again; the duplicate guard skips what was answered.
    already = check_inbox(s)
    run_schedule(s)
    s.log(f"Watchdog restarted the assistant after {down} s. Re-read the inbox: {already} messages were already answered and skipped, so nobody got a duplicate.")
    s.telegram("alert", f"🟢 Back online after {down} s. I re-checked the inbox: {already} already-answered messages skipped, 0 duplicates sent.")


# ---------- host actions


def decide(s: Session, reply_id: int, action: str, text: str | None = None) -> None:
    with s.lock:
        r = s.one("SELECT * FROM replies WHERE id = ?", reply_id)
        if r is None:
            raise ActionError(404, "Reply not found.")
        if r["status"] != "pending":
            raise ActionError(409, "This reply was already handled.")
        guest = s.one("SELECT g.name FROM reservations r JOIN guests g ON g.id = r.guest_id WHERE r.id = ?", r["reservation_id"])["name"]
        if action == "approve":
            send_reply(s, reply_id, r["draft"], "host")
            s.log(f"You approved the reply to {guest}. Sent.")
        elif action == "edit":
            text = (text or "").strip()
            if not 2 <= len(text) <= 1000:
                raise ActionError(422, "The reply must be 2 to 1000 characters.")
            send_reply(s, reply_id, text, "host-edited")
            s.log(f"You edited and sent the reply to {guest}.")
        elif action == "reject":
            s.run("UPDATE replies SET status = 'rejected', decided_by = 'host' WHERE id = ? AND status = 'pending'", reply_id)
            s.log(f"You rejected the draft for {guest}. Nothing was sent; reply yourself on the platform.")
        else:
            raise ActionError(404, "Unknown action.")


def control(s: Session, action: str) -> None:
    with s.lock:
        if action == "pause":
            s.running = False
            s.log("Automation paused from the dashboard. Messages wait in the inbox.", "warn")
            s.telegram("info", "⏸ Automation paused. Guests' messages will wait until you resume.")
        elif action == "resume":
            s.running = True
            s.log("Automation resumed.")
            s.telegram("info", "▶️ Automation resumed.")
        elif action == "crash":
            if s.crashed_at is None:
                s.crashed_at = time.time()
                s.log("The assistant crashed (simulated: the browser window closed unexpectedly).", "error")
                s.telegram("alert", "🔴 RentPilot stopped: the browser closed unexpectedly. The watchdog is restarting it.")
        elif action == "skip":
            s.offset += 6 * 3600
            s.log("⏩ Demo clock moved 6 hours ahead.")
        else:
            raise ActionError(404, "Unknown action.")


def simulate_message(s: Session, reservation_id: int, body: str) -> None:
    body = (body or "").strip()
    if not 2 <= len(body) <= 500:
        raise ActionError(422, "Write a message of 2 to 500 characters.")
    with s.lock:
        r = s.one("SELECT r.id, g.name FROM reservations r JOIN guests g ON g.id = r.guest_id WHERE r.id = ?", reservation_id)
        if r is None:
            raise ActionError(404, "Trip not found.")
        s.run("INSERT INTO platform_messages (id, reservation_id, sender, body, sent_at) VALUES (?, ?, 'guest', ?, ?)",
              s.next_platform_id(), reservation_id, body, s.now())


NEW_GUESTS = [
    ("Chloé Dubois", "fr"), ("Diego Ramírez", "es"), ("Hannah Becker", "de"), ("Ana Lima", "pt"),
    ("Michael Brown", "en"), ("Olivia Johnson", "en"),
]


def simulate_booking(s: Session) -> str:
    with s.lock:
        returning = s.all("SELECT * FROM guests WHERE id IN (SELECT guest_id FROM reservations WHERE end_at < ?)", s.now())
        known = {g["name"] for g in s.all("SELECT name FROM guests")}
        fresh = [g for g in NEW_GUESTS if g[0] not in known]
        if returning and (not fresh or random.random() < 0.5):
            guest_id = random.choice(returning)["id"]
        elif fresh:
            name, lang = random.choice(fresh)
            guest_id = s.run("INSERT INTO guests (name, platform_user, language, prior_trips) VALUES (?, ?, ?, 0)",
                             name, f"user_{random.randint(10000, 99999)}", lang).lastrowid
        else:
            guest_id = random.choice(s.all("SELECT id FROM guests"))["id"]

        base = s.local(s.now()).replace(minute=0, second=0, microsecond=0)
        for _ in range(40):
            start = base + timedelta(days=random.randint(2, 9), hours=random.choice([0, 2, 4, 6]) - base.hour + 9)
            end = start + timedelta(days=random.randint(2, 4))
            vehicles = s.all(
                """SELECT id FROM vehicles WHERE active = 1 AND id NOT IN (
                       SELECT vehicle_id FROM reservations WHERE start_at < ? AND end_at > ?)""",
                end.timestamp() + 3 * 3600, start.timestamp() - 3 * 3600,
            )
            if vehicles:
                break
        else:
            raise ActionError(409, "Every car is booked for the next week. Add a vehicle first.")
        n = s.one("SELECT COUNT(*) AS n FROM reservations")["n"]
        code = f"R-{1040 + n}"
        rid = s.run("INSERT INTO reservations (code, guest_id, vehicle_id, start_at, end_at, booked_at) VALUES (?, ?, ?, ?, ?, ?)",
                    code, guest_id, random.choice(vehicles)["id"], start.timestamp(), end.timestamp(), s.now()).lastrowid
        schedule_trip(s, rid)
        ctx = s.context(rid)
        note = f", returning guest (trip #{ctx['trip_no']})" if ctx["trip_no"] > 1 else ""
        s.log(f"📥 New booking {code} on the platform: {ctx['guest_full']}, {ctx['vehicle']}{note}.")
        return code


def add_vehicle(s: Session, data: dict) -> None:
    fields = {k: str(data.get(k) or "").strip() for k in ("name", "plate", "location", "lockbox")}
    limits = {"name": 60, "plate": 12, "location": 120, "lockbox": 12}
    for key, limit in limits.items():
        if not 2 <= len(fields[key]) <= limit:
            raise ActionError(422, f"{key.title()} must be 2 to {limit} characters.")
    with s.lock:
        s.run("INSERT INTO vehicles (name, plate, location, lockbox) VALUES (?, ?, ?, ?)",
              fields["name"], fields["plate"].upper(), fields["location"], fields["lockbox"])
        s.log(f"Added vehicle: {fields['name']} ({fields['plate'].upper()}).")


def set_vehicle_active(s: Session, vehicle_id: int, active: bool) -> None:
    with s.lock:
        if s.run("UPDATE vehicles SET active = ? WHERE id = ?", int(active), vehicle_id).rowcount == 0:
            raise ActionError(404, "Vehicle not found.")


def update_settings(s: Session, data: dict) -> None:
    with s.lock:
        new = dict(s.settings)
        for key, limit in (("business", 60), ("host", 30)):
            value = str(data.get(key, new[key])).strip()
            if not 1 <= len(value) <= limit:
                raise ActionError(422, f"{key.title()} must be 1 to {limit} characters.")
            new[key] = value
        for key, low, high in (("grace", 0, 240), ("late_fee", 0, 500)):
            try:
                value = int(data.get(key, new[key]))
            except (TypeError, ValueError):
                raise ActionError(422, f"{key.replace('_', ' ').title()} must be a whole number.") from None
            if not low <= value <= high:
                raise ActionError(422, f"{key.replace('_', ' ').title()} must be {low} to {high}.")
            new[key] = value
        instructions = str(data.get("instructions", new["instructions"]))
        if len(instructions) > 2000:
            raise ActionError(422, "Instructions must be under 2000 characters.")
        new["instructions"] = instructions
        new["auto_send"] = bool(data.get("auto_send", new["auto_send"]))
        approval = data.get("approval", new["approval"])
        new["approval"] = {t: bool(approval.get(t, True)) if isinstance(approval, dict) else True for t in APPROVAL_TOPICS}
        s.settings = new
        s.log("Settings saved.")


# ---------- reporting


def report(s: Session) -> dict:
    now = s.now()
    since = now - 24 * 3600
    received = s.one("SELECT COUNT(*) AS n FROM platform_messages WHERE sender = 'guest' AND sent_at >= ?", since)["n"]
    rows = s.all("SELECT * FROM replies WHERE created_at >= ?", since)
    by = Counter((r["status"], r["decided_by"]) for r in rows if r["kind"] == "reply")
    times = [
        r["sent_at"] - m["sent_at"]
        for r in rows if r["kind"] == "reply" and r["status"] == "sent"
        for m in [s.one("SELECT sent_at FROM platform_messages WHERE id = ?", r["message_id"])] if m
    ]
    langs = Counter(lang_name(r["language"]) for r in rows if r["kind"] == "reply")
    trips = lambda col: [  # noqa: E731
        f"{t['name'].split()[0]} · {t['vehicle']} · {fmt_when(s.local(t[col]), 'en')}"
        for t in s.all(f"""SELECT g.name, v.name AS vehicle, r.{col} FROM reservations r JOIN guests g ON g.id = r.guest_id
                           JOIN vehicles v ON v.id = r.vehicle_id WHERE r.{col} BETWEEN ? AND ? ORDER BY r.{col}""", now, now + 24 * 3600)
    ]
    return {
        "received": received,
        "auto": by[("sent", "auto")],
        "approved": by[("sent", "host")],
        "edited": by[("sent", "host-edited")],
        "rejected": by[("rejected", "host")],
        "pending": sum(1 for r in rows if r["status"] == "pending"),
        "scheduled": sum(1 for r in rows if r["kind"] != "reply" and r["status"] == "sent"),
        "avg_response": round(sum(times) / len(times)) if times else None,
        "languages": dict(langs.most_common()),
        "pickups": trips("start_at"),
        "returns": trips("end_at"),
        "alerts": s.one("SELECT COUNT(*) AS n FROM telegram WHERE kind = 'alert' AND created_at >= ?", since)["n"],
    }


def send_report(s: Session) -> None:
    with s.lock:
        r = report(s)
        avg = "–" if r["avg_response"] is None else f"{r['avg_response']} s"
        lines = [
            f"📊 Daily report · {fmt_when(s.local(s.now()), 'en').split(' at ')[0]}",
            "",
            f"Messages received: {r['received']}",
            f"Answered automatically: {r['auto']} (avg. reply time {avg})",
            f"Approved by you: {r['approved']} · edited: {r['edited']} · rejected: {r['rejected']}",
            f"Scheduled messages sent: {r['scheduled']}",
            f"Waiting for you: {r['pending']}",
        ]
        if r["languages"]:
            lines.append("Languages: " + ", ".join(f"{k} {v}" for k, v in r["languages"].items()))
        lines += ["", "Next 24 h pickups: " + ("; ".join(r["pickups"]) or "none"), "Next 24 h returns: " + ("; ".join(r["returns"]) or "none")]
        if r["alerts"]:
            lines.append(f"Alerts: {r['alerts']} (see above)")
        s.telegram("report", "\n".join(lines))
        s.log("Daily report sent to Telegram.")
