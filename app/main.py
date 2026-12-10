"""HTTP layer: GET /health and POST /decide (PS §5)."""
import asyncio
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import Response


def _load_dotenv():
    p = Path(__file__).resolve().parent.parent / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

from contextlib import asynccontextmanager  # noqa: E402

from . import persist  # noqa: E402
from .session import err, handle  # noqa: E402  (env must be loaded first)

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("nightwatch")
MAX_BODY = 1_000_000



@asynccontextmanager
async def lifespan(_app):
    await persist.replay()  # NW-49: rebuild every night from the event log before serving
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def _json(status, body):
    return Response(content=body, status_code=status, media_type="application/json")


def _reject_constant(name):
    raise ValueError(name)  # NaN / Infinity are not JSON


@app.get("/health")
async def health():
    return _json(200, b'{"status":"ok"}')


@app.post("/decide")
async def decide(request: Request):
    loop = asyncio.get_running_loop()
    start = loop.time()
    body = await request.body()
    if len(body) > MAX_BODY:
        return _json(*err(400, "MALFORMED_JSON"))
    try:
        ev = json.loads(body, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _json(*err(400, "MALFORMED_JSON"))
    if not isinstance(ev, dict):
        return _json(*err(400, "MALFORMED_JSON"))
    try:
        status, out = await handle(ev, start)
    except Exception:  # never answer 500 (PS §5.1)
        log.exception("unhandled error")
        status, out = err(400, "INVALID_FIELD")
    log.info("sid=%s seq=%s type=%s status=%s ms=%d", ev.get("session_id"), ev.get("seq"),
             ev.get("type"), status, (loop.time() - start) * 1000)
    return _json(status, out)
