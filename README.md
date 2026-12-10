# Night Watch

Real-time fraud rule engine for the RUET CSE Fest 2K27 Byte City AI Hackathon (Mission 01).

- Endpoints: `GET /health`, `POST /decide`
- Stack: Python 3.12, FastAPI, one uvicorn worker, LLM rule compiler with a strict validator
- Build plan and phase gates: [BUILD_PLAN.md](BUILD_PLAN.md)
- Tickets, built in order: [TICKETS.md](TICKETS.md) (also GitHub issues NW-01…NW-53)
- Practice night fixture: `tests/fixtures/night_0.json`

## Run

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env   # set LLM_API_KEY (DeepSeek, OpenAI-compatible)
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Test

```bash
.venv/bin/python -m pytest -q              # offline: API gates P1-P9, operators, features, validator
.venv/bin/python -m pytest -q -m live      # live LLM compile goldens (needs LLM_API_KEY)
.venv/bin/python tests/runner.py --night tests/fixtures/night_0.json            # against a running server
.venv/bin/python tests/runner.py --night tests/fixtures/night_integration.json  # NW-50: live compile, verdicts, freeze, INTERNAL, capacity
PYTHONPATH=. .venv/bin/python tests/load.py --url http://localhost:8000          # 5 sessions: rush, out-of-order, duplicates
```

## Layout

| File | Role |
|---|---|
| `app/main.py` | HTTP layer: `/health`, `/decide`, raw JSON parsing, 1 MB cap, never 500 |
| `app/validate.py` | 400 error codes, in spec order |
| `app/session.py` | Per-session state, idempotency, reorder buffer, gap timer |
| `app/ledger.py` | Decision pipeline (PS §10.2), holds, capacity, freeze, verdicts, INTERNAL |
| `app/rules.py` | Operators, rule order, combine, facts echo |
| `app/features.py` | `event.*` paths, built-in facts, all `f.*` features |
| `app/keywords.py` | Single keyword table (feeds both the engine and the LLM prompt) |
| `app/compiler.py` | LLM rule compiler with hedged calls, a 5 s budget, literal validation and a disk cache seeded from `fixtures/compiled.json` |
| `app/persist.py` | SQLite event and response log (`NW_DB`, default `data/nightwatch.db`) with compiled rulesets for restart replay |

Rule changes take effect at their sequence. If any enabled rule fails to compile, the service caches a 422 response and consumes the sequence. A failed start uses its configured default with no active rules. A failed update keeps the previous ruleset.

On first replay of an older SQLite log, the service reconstructs and saves outcomes using the available translations. Earlier partial ruleset changes could have occurred between events, so the old event log may yield a different result on migration.

The supplied spec leaves multi-match decisions and repeated reasons open. Pending organizer clarification, the engine chooses the most severe matching decision and reports distinct reasons in evaluation order, omitting `NONE` when another code is present.

## Deploy

`Dockerfile` runs one uvicorn worker on `$PORT`. Set `LLM_API_KEY` (and optionally `LLM_BASE_URL`, `LLM_MODEL`) as host secrets; never commit `.env`.
Mount a persistent volume at `/srv/data` so the event log and compile cache survive restarts and redeploys.
