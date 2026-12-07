"""Run: python -m pytest -q"""

import time

from fastapi.testclient import TestClient

from app import config, engine
from app.main import app
from app.store import Session


def fresh() -> Session:
    s = Session("test")
    engine.tick(s)
    return s


def test_first_check_answers_routine_and_holds_sensitive():
    s = fresh()
    sent = s.all("SELECT * FROM replies WHERE kind = 'reply' AND message_id IS NOT NULL AND created_at > ?", s.now() - 60)
    by_intent = {r["intent"]: r for r in sent}
    assert by_intent["return"]["status"] == "sent" and by_intent["return"]["decided_by"] == "auto"
    assert by_intent["damage"]["status"] == "pending" and by_intent["damage"]["language"] == "de"
    assert s.one("SELECT COUNT(*) AS n FROM telegram WHERE kind = 'approval'")["n"] == 1


def test_inbox_read_many_times_never_double_replies():
    s = fresh()
    before = s.one("SELECT COUNT(*) AS n FROM replies")["n"]
    for _ in range(5):
        engine.tick(s)
        engine.check_inbox(s)
    assert s.one("SELECT COUNT(*) AS n FROM replies")["n"] == before


def test_crash_recovery_skips_answered_messages():
    s = fresh()
    engine.control(s, "crash")
    engine.simulate_message(s, 4, "Bonjour, où est la voiture ?")  # arrives while down
    engine.tick(s)
    assert s.one("SELECT COUNT(*) AS n FROM replies WHERE language = 'fr' AND kind = 'reply'")["n"] == 0
    s.crashed_at = time.time() - config.WATCHDOG_RESTART_SECONDS - 1
    engine.tick(s)
    fr = s.all("SELECT * FROM replies WHERE language = 'fr' AND kind = 'reply'")
    assert len(fr) == 1 and fr[0]["status"] == "sent" and "boîte à clés" in fr[0]["final"]
    assert "0 duplicates" in s.all("SELECT text FROM telegram ORDER BY id DESC LIMIT 1")[0]["text"]


def test_approve_twice_is_rejected_and_edit_sends_edited_text():
    s = fresh()
    pending = s.one("SELECT id FROM replies WHERE status = 'pending'")["id"]
    engine.decide(s, pending, "edit", "Danke! Bitte schicken Sie Fotos.")
    assert s.one("SELECT final, decided_by FROM replies WHERE id = ?", pending) == {"final": "Danke! Bitte schicken Sie Fotos.", "decided_by": "host-edited"}
    try:
        engine.decide(s, pending, "approve")
        raise AssertionError("second decision should fail")
    except engine.ActionError as e:
        assert e.status == 409


def test_extension_reads_the_calendar():
    s = fresh()
    engine.simulate_message(s, 3, "Can I extend my trip by another day?")  # María's Tesla, next booking 18 h later
    engine.tick(s)
    r = s.one("SELECT * FROM replies WHERE intent = 'extend'")
    assert r["status"] == "pending" and "free until" in (r["draft_en"] or r["draft"])


def test_scheduled_messages_go_out_when_due_in_guest_language():
    s = fresh()
    engine.control(s, "skip")
    engine.tick(s)
    kinds = {(r["kind"], r["language"]) for r in s.all("SELECT kind, language FROM replies WHERE status = 'sent'")}
    assert ("pickup_info", "fr") in kinds and ("return_reminder", "de") in kinds


def test_returning_guest_is_greeted():
    s = fresh()
    welcome = s.one("SELECT final FROM replies WHERE kind = 'welcome' AND reservation_id = 3")["final"]
    assert "viaje n.º 3" in welcome


def test_api_sandboxes_are_private_and_json_only():
    a, b = TestClient(app), TestClient(app)
    pending = next(p for t in a.get("/api/state").json()["trips"] for p in t["pending"])
    b.get("/api/state")
    # Visitor B acting on the same id only touches B's own sandbox.
    assert b.post(f"/api/replies/{pending['id']}/approve", json={}).status_code == 200
    still = next(p for t in a.get("/api/state").json()["trips"] for p in t["pending"])
    assert still["id"] == pending["id"]
    assert a.post(f"/api/replies/{pending['id']}/approve", content="x", headers={"content-type": "text/plain"}).status_code == 415
    assert a.post(f"/api/replies/{pending['id']}/approve", json={}).status_code == 200
    assert a.post(f"/api/replies/{pending['id']}/approve", json={}).status_code == 409
