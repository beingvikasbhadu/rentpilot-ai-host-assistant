"""Per-visitor sandbox: a private in-memory SQLite database with simulated customers and trips.

In the real install there is one SQLite file on the host's PC; the schema is the same.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta

from . import config

SCHEMA = """
CREATE TABLE vehicles (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    plate TEXT NOT NULL,
    location TEXT NOT NULL,
    lockbox TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE guests (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    platform_user TEXT NOT NULL UNIQUE,   -- the platform's user id: how returning guests are recognised
    language TEXT NOT NULL,
    prior_trips INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE reservations (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    guest_id INTEGER NOT NULL REFERENCES guests(id),
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    start_at REAL NOT NULL,
    end_at REAL NOT NULL,
    booked_at REAL NOT NULL
);
-- What the rental platform shows. In production the connector reads this from the website.
CREATE TABLE platform_messages (
    id TEXT PRIMARY KEY,
    reservation_id INTEGER NOT NULL REFERENCES reservations(id),
    sender TEXT NOT NULL,                  -- guest | host
    body TEXT NOT NULL,
    sent_at REAL NOT NULL
);
-- One row per guest message the assistant has taken on. The primary key makes a double reply impossible,
-- even if the inbox is read twice after a crash or two checks overlap.
CREATE TABLE handled (
    message_id TEXT PRIMARY KEY,
    handled_at REAL NOT NULL
);
CREATE TABLE replies (
    id INTEGER PRIMARY KEY,
    reservation_id INTEGER NOT NULL REFERENCES reservations(id),
    message_id TEXT,                       -- the guest message answered (NULL for scheduled messages)
    kind TEXT NOT NULL,                    -- reply | welcome | pickup_info | return_reminder
    language TEXT NOT NULL,
    intent TEXT NOT NULL,
    confidence REAL NOT NULL,
    engine TEXT NOT NULL,                  -- templates | openai
    needs_approval INTEGER NOT NULL,
    reason TEXT,
    draft TEXT NOT NULL,
    draft_en TEXT,
    message_en TEXT,
    final TEXT,
    status TEXT NOT NULL,                  -- pending | sent | rejected
    decided_by TEXT,                       -- auto | host | host-edited
    created_at REAL NOT NULL,
    sent_at REAL,
    platform_message_id TEXT
);
CREATE TABLE schedule (
    id INTEGER PRIMARY KEY,
    reservation_id INTEGER NOT NULL REFERENCES reservations(id),
    kind TEXT NOT NULL,
    due_at REAL NOT NULL,
    done_at REAL,
    UNIQUE (reservation_id, kind)
);
CREATE TABLE telegram (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                    -- approval | alert | report | info
    text TEXT NOT NULL,
    reply_id INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE activity (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    level TEXT NOT NULL,
    text TEXT NOT NULL
);
"""

APPROVAL_TOPICS = ["damage", "refund", "cancel", "extend"]


def default_settings() -> dict:
    return {
        "business": "Sunset Car Rentals",
        "host": "Alex",
        "grace": 30,
        "late_fee": 25,
        "auto_send": True,
        "approval": {topic: True for topic in APPROVAL_TOPICS},
        "instructions": (
            "Be warm and brief. Guests are travellers, often tired after a flight.\n"
            "Never promise refunds, discounts or free extra days: send those to me.\n"
            "Cars are cleaned before every trip. Pets are allowed in the RAV4 only.\n"
            "Smoking in any car is a $150 cleaning fee."
        ),
    }


class Session:
    def __init__(self, sid: str):
        self.sid = sid
        self.lock = threading.RLock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.settings = default_settings()
        self.offset = 0.0            # demo clock: "skip ahead" moves this forward
        self.running = True
        self.crashed_at: float | None = None
        self.last_check: float | None = None
        self.msg_seq = 41_000
        self.ai_calls = 0
        self.last_seen = time.time()
        seed(self)

    # ----- clock

    def now(self) -> float:
        return time.time() + self.offset

    def local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, config.TZ)

    # ----- db helpers

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        return self.db.execute(sql, args)

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def log(self, text: str, level: str = "info") -> None:
        self.run("INSERT INTO activity (at, level, text) VALUES (?, ?, ?)", self.now(), level, text)

    def telegram(self, kind: str, text: str, reply_id: int | None = None) -> None:
        self.run("INSERT INTO telegram (kind, text, reply_id, created_at) VALUES (?, ?, ?, ?)", kind, text, reply_id, self.now())

    def next_platform_id(self) -> str:
        self.msg_seq += 1
        return f"msg_{self.msg_seq}"

    # ----- context for drafting

    def trip_no(self, reservation: dict) -> int:
        guest = self.one("SELECT prior_trips FROM guests WHERE id = ?", reservation["guest_id"])
        earlier = self.one(
            "SELECT COUNT(*) AS n FROM reservations WHERE guest_id = ? AND start_at <= ?",
            reservation["guest_id"], reservation["start_at"],
        )["n"]
        return guest["prior_trips"] + earlier

    def context(self, reservation_id: int) -> dict:
        r = self.one(
            """SELECT r.*, g.name AS guest_name, g.language, g.platform_user, v.name AS vehicle, v.plate, v.location, v.lockbox
               FROM reservations r JOIN guests g ON g.id = r.guest_id JOIN vehicles v ON v.id = r.vehicle_id
               WHERE r.id = ?""",
            reservation_id,
        )
        nxt = self.one(
            "SELECT start_at FROM reservations WHERE vehicle_id = ? AND start_at >= ? AND id != ? ORDER BY start_at LIMIT 1",
            r["vehicle_id"], r["end_at"], r["id"],
        )
        gap = None if nxt is None else nxt["start_at"] - r["end_at"]
        thread = self.all(
            "SELECT sender, body FROM platform_messages WHERE reservation_id = ? ORDER BY sent_at DESC LIMIT 6", reservation_id
        )[::-1]
        return {
            "reservation_id": r["id"],
            "code": r["code"],
            "guest": r["guest_name"].split()[0],
            "guest_full": r["guest_name"],
            "guest_language": r["language"],
            "trip_no": self.trip_no(r),
            "vehicle": r["vehicle"],
            "plate": r["plate"],
            "location": r["location"],
            "lockbox": r["lockbox"],
            "start": self.local(r["start_at"]),
            "end": self.local(r["end_at"]),
            # Extension rules read from the calendar: free, free until the next trip (2 h turnaround), or busy.
            "extend": "free" if gap is None else ("busy" if gap < 3 * 3600 else "until"),
            "free_until": None if gap is None or gap < 3 * 3600 else self.local(nxt["start_at"] - 2 * 3600),
            "host": self.settings["host"],
            "business": self.settings["business"],
            "grace": self.settings["grace"],
            "late_fee": self.settings["late_fee"],
            "instructions": self.settings["instructions"],
            "thread": thread,
        }


# ---------- sessions

_sessions: "OrderedDict[str, Session]" = OrderedDict()
_lock = threading.Lock()


def get_session(sid: str | None) -> Session:
    with _lock:
        now = time.time()
        for key in [k for k, s in _sessions.items() if now - s.last_seen > config.SESSION_IDLE_SECONDS]:
            del _sessions[key]
        if sid and sid in _sessions:
            _sessions.move_to_end(sid)
            return _sessions[sid]
        while len(_sessions) >= config.MAX_SESSIONS:
            _sessions.popitem(last=False)
        session = Session(secrets.token_urlsafe(24))
        _sessions[session.sid] = session
        return session


def reset_session(sid: str) -> Session:
    with _lock:
        _sessions.pop(sid, None)
    return get_session(None)


# ---------- seed data (all fictional)


def seed(s: Session) -> None:
    from . import drafts  # local import: drafts needs Session type only at runtime

    now = s.now()
    base = s.local(now).replace(minute=0, second=0, microsecond=0)
    at = lambda hours: (base + timedelta(hours=hours)).timestamp()  # noqa: E731

    vehicles = [
        ("Tesla Model 3", "8TES314", "LAX Economy Parking, Lot C, row 14", "4521"),
        ("Toyota RAV4 Hybrid", "9RAV207", "600 S Grand Ave garage, level P2, Los Angeles", "7730"),
        ("Jeep Wrangler", "7JEP552", "1450 Ocean Ave garage, Santa Monica", "1189"),
        ("Honda Civic", "8CIV903", "Burbank Airport short-term lot, row F", "3364"),
    ]
    for v in vehicles:
        s.run("INSERT INTO vehicles (name, plate, location, lockbox) VALUES (?, ?, ?, ?)", *v)

    guests = [
        ("Emily Carter", "user_58213", "en", 1),
        ("María González", "user_31877", "es", 2),
        ("Lucas Martin", "user_77410", "fr", 0),
        ("Jonas Weber", "user_66025", "de", 0),
        ("Rafael Souza", "user_90342", "pt", 0),
        ("David Kim", "user_12456", "en", 0),
    ]
    for g in guests:
        s.run("INSERT INTO guests (name, platform_user, language, prior_trips) VALUES (?, ?, ?, ?)", *g)

    # code, guest, vehicle, start (h from now), end, booked (h from now)
    trips = [
        ("R-1040", 6, 3, -192, -120, -240),
        ("R-1041", 1, 2, -26, 22, -96),
        ("R-1042", 2, 1, 6, 78, -72),
        ("R-1043", 3, 3, 28, 100, -30),
        ("R-1044", 4, 4, -50, 8, -120),
        ("R-1045", 5, 1, 96, 150, -2),
    ]
    for code, guest, vehicle, start, end, booked in trips:
        rid = s.run(
            "INSERT INTO reservations (code, guest_id, vehicle_id, start_at, end_at, booked_at) VALUES (?, ?, ?, ?, ?, ?)",
            code, guest, vehicle, at(start), at(end), at(booked),
        ).lastrowid
        schedule_trip(s, rid)

    # History: scheduled messages that were already due went out on time, plus a few guest messages.
    for row in s.all("SELECT * FROM schedule WHERE due_at <= ? ORDER BY due_at", now):
        text, text_en, lang = drafts.scheduled(s.context(row["reservation_id"]), row["kind"])
        s.run("UPDATE schedule SET done_at = ? WHERE id = ?", row["due_at"], row["id"])
        _seed_sent(s, row["reservation_id"], None, row["kind"], lang, row["kind"], text, text_en, row["due_at"])

    for reservation_id, body, hours in [
        (2, "Picked it up, all good. Thanks!", -25),   # Emily, R-1041
        (5, "Alles gut, danke!", -49),                 # Jonas, R-1044
        (3, "¡Perfecto, gracias!", -17),               # María, R-1042
    ]:
        msg_id = s.next_platform_id()
        s.run("INSERT INTO platform_messages (id, reservation_id, sender, body, sent_at) VALUES (?, ?, 'guest', ?, ?)",
              msg_id, reservation_id, body, at(hours))
        s.run("INSERT INTO handled (message_id, handled_at) VALUES (?, ?)", msg_id, at(hours))
        d = drafts.local_draft(s.context(reservation_id), body)
        _seed_sent(s, reservation_id, msg_id, "reply", d["language"], d["intent"], d["reply"], d["reply_en"], at(hours) + 40)

    # Two new messages waiting in the inbox: the assistant picks them up on its first check.
    for reservation_id, body in [
        (5, "Hallo Alex, ich habe beim Einsteigen einen kleinen Kratzer an der hinteren Stoßstange bemerkt. Was soll ich tun?"),
        (2, "Hi Alex! Should I drop the car off at the same garage tomorrow?"),
    ]:
        s.run("INSERT INTO platform_messages (id, reservation_id, sender, body, sent_at) VALUES (?, ?, 'guest', ?, ?)",
              s.next_platform_id(), reservation_id, body, now - 25)

    s.telegram("info", "✅ RentPilot is connected. I'll message you here when a reply needs your OK, and every evening with a report.")
    s.log("Assistant started. Watching the inbox every few seconds.")


def schedule_trip(s: Session, reservation_id: int) -> None:
    r = s.one("SELECT * FROM reservations WHERE id = ?", reservation_id)
    for kind, due in [
        ("welcome", r["booked_at"] + 60),
        ("pickup_info", r["start_at"] - 24 * 3600),
        ("return_reminder", r["end_at"] - 3 * 3600),
    ]:
        s.run("INSERT INTO schedule (reservation_id, kind, due_at) VALUES (?, ?, ?)", reservation_id, kind, max(due, r["booked_at"] + 60))


def _seed_sent(s, reservation_id, message_id, kind, lang, intent, text, text_en, when) -> None:
    pid = s.next_platform_id()
    s.run("INSERT INTO platform_messages (id, reservation_id, sender, body, sent_at) VALUES (?, ?, 'host', ?, ?)", pid, reservation_id, text, when)
    s.run(
        """INSERT INTO replies (reservation_id, message_id, kind, language, intent, confidence, engine, needs_approval, draft, draft_en,
               final, status, decided_by, created_at, sent_at, platform_message_id)
           VALUES (?, ?, ?, ?, ?, 1, 'templates', 0, ?, ?, ?, 'sent', 'auto', ?, ?, ?)""",
        reservation_id, message_id, kind, lang, intent, text, text_en, text, when, when, pid,
    )
