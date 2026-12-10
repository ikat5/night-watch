# Night Watch

Real-time fraud rule engine for the RUET CSE Fest 2K27 Byte City AI Hackathon (Mission 01).

- Endpoints: `GET /health`, `POST /decide`
- Stack: Python 3.12, FastAPI, one uvicorn worker, LLM rule compiler with a strict validator
- Build plan and phase gates: [BUILD_PLAN.md](BUILD_PLAN.md)
- Tickets, built in order: [TICKETS.md](TICKETS.md) (also GitHub issues NW-01…NW-53)
- Practice night fixture: `tests/fixtures/night_0.json`

## Run (once Phase 1 is built)

```bash
pip install -r requirements.txt
cp .env.example .env   # set LLM_API_KEY
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
python tests/runner.py --night tests/fixtures/night_0.json
```
