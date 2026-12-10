# Night Watch

Real-time fraud rule engine for the RUET CSE Fest 2K27 Byte City AI Hackathon (Mission 01).

- Endpoints: `GET /health`, `POST /decide`
- Runs on Python 3.12 and FastAPI with one uvicorn worker
- Build plan and phase gates: [BUILD_PLAN.md](BUILD_PLAN.md)
- Tickets, built in order: [TICKETS.md](TICKETS.md) (also GitHub issues NW-01…NW-53)
- Practice night fixture: `tests/fixtures/night_0.json`

## Run

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

The service compiles spoken rules locally. To enable the optional LLM fallback, copy `.env.example` to `.env` and set `LLM_API_KEY` for a DeepSeek or OpenAI-compatible endpoint.

## Test

```bash
.venv/bin/python -m pytest -q              # offline API checks, parser goldens, features, and validation
.venv/bin/python -m pytest -q -m live      # live tests of the LLM fallback (requires LLM_API_KEY)
.venv/bin/python tests/runner.py --night tests/fixtures/night_0.json            # against a running server
.venv/bin/python tests/runner.py --night tests/fixtures/night_integration.json  # compilation, verdicts, freeze, INTERNAL, capacity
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
| `app/keywords.py` | Keyword definitions shared by the evaluator, rule parser, and LLM prompt |
| `app/rule_parser.py` | Spoken rule grammar, typed literals, condition groups, and outcomes |
| `app/rule_phrases.py` | Spoken fact names, enums, and feature matching by event types, scope, window, filters, and current-event inclusion |
| `app/compiler.py` | Exact-text cache, local compilation, validation, and optional LLM calls within the 5 s compile budget |
| `app/persist.py` | SQLite event and response log (`NW_DB`, default `data/nightwatch.db`) with compiled rulesets for restart replay |

Rule changes take effect at their sequence. If any enabled rule fails to compile, the service caches a 422 response and consumes the sequence. A failed start uses its configured default with no active rules. A failed update keeps the previous ruleset.

On first replay of an older SQLite log, the service reconstructs and saves outcomes using the available translations. Earlier partial ruleset changes could have occurred between events, so the old event log may yield a different result on migration.

The supplied spec leaves multi-match decisions and repeated reasons open. Pending organizer clarification, the engine chooses the most severe matching decision and reports distinct reasons in evaluation order, omitting `NONE` when another code is present.

## Deploy

`Dockerfile` runs one uvicorn worker on `$PORT`. To enable the LLM fallback, set `LLM_API_KEY` as a host secret. `LLM_BASE_URL` and `LLM_MODEL` configure the provider and model.
Mount a persistent volume at `/srv/data` so the event log and compile cache survive restarts and redeploys.
