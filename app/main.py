"""RentPilot web dashboard and API (FastAPI). Run: uvicorn app.main:app"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import drafts, engine
from .engine import ActionError
from .language import FLAGS, fmt_when
from .store import APPROVAL_TOPICS, Session, get_session, reset_session

STATIC = Path(__file__).resolve().parent.parent / "static"
COOKIE = "rp_sid"

app = FastAPI(title="RentPilot", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    # Mutating API calls must be JSON: a plain HTML form on another site cannot send that.
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "Send JSON"}, status_code=415)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ActionError)
async def action_error(_: Request, exc: ActionError):
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


def session_for(request: Request) -> Session:
    return get_session(request.cookies.get(COOKIE))


def respond(request: Request, s: Session, data: dict | None = None) -> JSONResponse:
    res = JSONResponse(data if data is not None else state(s))
    if request.cookies.get(COOKIE) != s.sid:
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        res.set_cookie(COOKIE, s.sid, httponly=True, samesite="lax", secure=secure, max_age=2 * 60 * 60)
    return res


async def body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise ActionError(400, "Invalid JSON") from None
    if not isinstance(data, dict):
        raise ActionError(400, "Send a JSON object")
    return data


# ---------- pages


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/api/health")
def health():
    return {"ok": True, "engine": drafts.engine_name()}


# ---------- dashboard API


@app.get("/api/state")
def get_state(request: Request):
    s = session_for(request)
    engine.tick(s)
    return respond(request, s)


@app.post("/api/control/{action}")
def post_control(action: str, request: Request):
    s = session_for(request)
    if action == "reset":
        s = reset_session(s.sid)
    else:
        engine.control(s, action)
    engine.tick(s)
    return respond(request, s)


@app.post("/api/replies/{reply_id}/{action}")
async def post_decision(reply_id: int, action: str, request: Request):
    data = await body(request)
    s = session_for(request)
    engine.decide(s, reply_id, action, data.get("text"))
    return respond(request, s)


@app.post("/api/simulate/message")
async def post_guest_message(request: Request):
    data = await body(request)
    s = session_for(request)
    try:
        reservation_id = int(data.get("reservation_id"))
    except (TypeError, ValueError):
        raise ActionError(422, "Pick a trip") from None
    engine.simulate_message(s, reservation_id, str(data.get("body") or ""))
    return respond(request, s)


@app.post("/api/simulate/booking")
def post_booking(request: Request):
    s = session_for(request)
    engine.simulate_booking(s)
    engine.tick(s)
    return respond(request, s)


@app.post("/api/vehicles")
async def post_vehicle(request: Request):
    data = await body(request)
    s = session_for(request)
    engine.add_vehicle(s, data)
    return respond(request, s)


@app.patch("/api/vehicles/{vehicle_id}")
async def patch_vehicle(vehicle_id: int, request: Request):
    data = await body(request)
    s = session_for(request)
    engine.set_vehicle_active(s, vehicle_id, bool(data.get("active")))
    return respond(request, s)


@app.put("/api/settings")
async def put_settings(request: Request):
    data = await body(request)
    s = session_for(request)
    engine.update_settings(s, data)
    return respond(request, s)


@app.post("/api/report/send")
def post_report(request: Request):
    s = session_for(request)
    engine.send_report(s)
    return respond(request, s)


# ---------- state for the dashboard


def state(s: Session) -> dict:
    with s.lock:
        now = s.now()
        replies = s.all("SELECT * FROM replies ORDER BY id")
        by_platform = {r["platform_message_id"]: r for r in replies if r["platform_message_id"]}
        by_message = {r["message_id"]: r for r in replies if r["message_id"]}

        def reply_view(r: dict) -> dict:
            return {
                "id": r["id"], "kind": r["kind"], "language": r["language"], "flag": FLAGS.get(r["language"], "🌐"),
                "topic": drafts.topic_label(r["intent"]), "confidence": r["confidence"], "engine": r["engine"],
                "reason": r["reason"], "draft": r["draft"], "draft_en": r["draft_en"], "message_en": r["message_en"],
                "status": r["status"], "decided_by": r["decided_by"], "created_at": r["created_at"],
            }

        trips = []
        for r in s.all(
            """SELECT r.*, g.name AS guest, g.platform_user, v.name AS vehicle, v.plate,
                      (SELECT MAX(sent_at) FROM platform_messages p WHERE p.reservation_id = r.id) AS last_at
               FROM reservations r JOIN guests g ON g.id = r.guest_id JOIN vehicles v ON v.id = r.vehicle_id"""
        ):
            ctx = s.context(r["id"])
            messages = []
            for m in s.all("SELECT * FROM platform_messages WHERE reservation_id = ? ORDER BY sent_at", r["id"]):
                meta = by_platform.get(m["id"]) if m["sender"] == "host" else by_message.get(m["id"])
                messages.append({
                    "id": m["id"], "sender": m["sender"], "body": m["body"], "at": m["sent_at"],
                    "meta": reply_view(meta) if meta else None,
                })
            schedule = [
                {"kind": drafts.topic_label(x["kind"]), "due": fmt_when(s.local(x["due_at"]), "en"), "due_at": x["due_at"], "done": x["done_at"] is not None}
                for x in s.all("SELECT * FROM schedule WHERE reservation_id = ? ORDER BY due_at", r["id"])
            ]
            phase = "completed" if r["end_at"] < now else ("active" if r["start_at"] <= now else "upcoming")
            trips.append({
                "id": r["id"], "code": r["code"], "guest": r["guest"], "platform_user": r["platform_user"],
                "language": ctx["guest_language"], "flag": FLAGS.get(ctx["guest_language"], "🌐"),
                "trip_no": ctx["trip_no"], "vehicle": r["vehicle"], "plate": r["plate"],
                "start": fmt_when(ctx["start"], "en"), "end": fmt_when(ctx["end"], "en"), "start_at": r["start_at"],
                "phase": phase, "last_at": r["last_at"] or r["booked_at"], "messages": messages, "schedule": schedule,
                "pending": [reply_view(x) for x in replies if x["reservation_id"] == r["id"] and x["status"] == "pending"],
            })
        trips.sort(key=lambda t: -t["last_at"])

        by_id = {x["id"]: x for x in replies}
        telegram = [
            {
                **t,
                "reply_status": by_id[t["reply_id"]]["status"] if t["reply_id"] in by_id else None,
                "decided_by": by_id[t["reply_id"]]["decided_by"] if t["reply_id"] in by_id else None,
                "draft": by_id[t["reply_id"]]["draft"] if t["reply_id"] in by_id else None,
            }
            for t in s.all("SELECT * FROM telegram ORDER BY id DESC LIMIT 40")[::-1]
        ]

        restarting = s.crashed_at is not None
        return {
            "now": now,
            "clock": fmt_when(s.local(now), "en"),
            "offset_hours": round(s.offset / 3600),
            "status": {
                "running": s.running and not restarting,
                "crashed": restarting,
                "last_check": s.last_check,
                "engine": drafts.engine_name(),
            },
            "settings": s.settings,
            "approval_topics": [{"id": t, "label": drafts.topic_label(t)} for t in APPROVAL_TOPICS],
            "vehicles": s.all("SELECT * FROM vehicles ORDER BY id"),
            "trips": trips,
            "telegram": telegram,
            "activity": s.all("SELECT * FROM activity ORDER BY id DESC LIMIT 80"),
            "report": engine.report(s),
            "pending_count": sum(1 for x in replies if x["status"] == "pending"),
        }
