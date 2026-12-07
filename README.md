# RentPilot: AI messaging assistant for car rental hosts

A 24/7 assistant that runs on the host's own Windows PC. It watches guest messages, replies in the guest's language, sends welcome, pickup and return messages on time, and asks the host on Telegram before answering anything sensitive.

**Live demo (simulated guests only):** https://rentpilot-demo.onrender.com. Every visitor gets a private sandbox.

## What the demo shows

| Requirement | In the demo |
|---|---|
| Monitor incoming guest messages | The assistant checks the platform inbox every few seconds ("Play the guest" sends messages into it) |
| Personalised replies | Uses the guest's name, car, plate, location, lockbox code and trip times |
| Detect and translate languages | English, Spanish, French, German and Portuguese; host sees an English version of every draft |
| Read reservation and vehicle details | Extension requests check the car's calendar: free, free until the next trip, or booked |
| Welcome, pickup and return messages | Scheduled per trip (on booking, 24 h before pickup, 3 h before return) in the guest's language |
| Recognise returning customers | By platform user id; "Great to have you back for trip #3!" |
| Telegram alerts and approvals | Phone mock with Approve / Edit / Reject on every held reply |
| Approval rules | Damage, money, cancellations and extensions (each switchable), plus anything the assistant is unsure about |
| Daily report | Messages, auto-replies, approvals, reply times, languages, next 24 h pickups and returns |
| No duplicate messages | Every guest message id is claimed in the database before replying (primary key), and every send is a conditional update |
| Recover from failures | "Simulate crash": the watchdog restarts it, re-reads the inbox, skips what was answered, and alerts Telegram |
| Simple dashboard | Inbox, trips and automations, vehicles, instructions, report, activity log, pause switch |

## Security and privacy

- Runs locally. The only outside connections are OpenAI (optional) and Telegram, with the owner's own keys.
- No remote access, no telemetry, no developer servers. Three open-source dependencies, pinned (`requirements.txt`).
- The browser connector uses a dedicated browser profile the owner logs into; passwords are never stored or seen.
- Development and testing use simulated data only (`app/store.py`).
- Full source code; tests in `tests/` cover the duplicate guard, approvals, crash recovery and language handling.

**Platform terms:** many rental platforms do not allow automated access. Before connecting a real account, confirm the platform's terms; prefer an official API or approved integration if one exists. `app/connectors.py` keeps the platform code in one replaceable place.

## How it works

```
app/connectors.py   reads and sends platform messages (simulated in the demo; Playwright in production)
app/engine.py       the assistant: inbox check, duplicate guard, approval routing, scheduler, watchdog, report
app/drafts.py       OpenAI drafting with a cost cap, falling back to the built-in templates
app/language.py     language and topic detection, multilingual templates, local date formats
app/store.py        SQLite schema and simulated data
app/main.py         dashboard API (FastAPI)
static/             dashboard (plain HTML, CSS and JavaScript)
```

## Run on Windows

Install Python 3.12, then double-click `start.bat`. The dashboard opens at http://localhost:8000.

Optional, for model-written replies: set `OPENAI_API_KEY` (and `OPENAI_MODEL`) as environment variables before starting.

## Run the tests

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

## Monthly running cost

The PC is already running, Telegram bots are free, and there are no per-vehicle fees. OpenAI usage for a small model is usually a few dollars a month for hundreds of messages.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/beingvikasbhadu/rentpilot-ai-host-assistant)
