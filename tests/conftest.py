"""Shared helpers: in-process API client and event builders. The LLM is disabled; rules come from
pre-seeded compile-cache entries, so tests are deterministic and offline."""
import asyncio
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

os.environ["LLM_DISABLE"] = "1"
_TMP = tempfile.mkdtemp(prefix="nw-test-")
os.environ["COMPILE_CACHE"] = os.path.join(_TMP, "cache.json")
os.environ["NW_DB"] = os.path.join(_TMP, "log.db")

import httpx  # noqa: E402

from app import compiler  # noqa: E402
from app.main import app  # noqa: E402

T0 = datetime(2026, 12, 10, 22, 30, tzinfo=timezone(timedelta(hours=6)))


def ts(minutes=0, seconds=0):
    return (T0 + timedelta(minutes=minutes, seconds=seconds)).isoformat()


def customer(cid="C-1", **kw):
    c = {"id": cid, "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
         "home_geo": "Rajshahi", "account_age_days": 1460, "last_active_days": 1}
    c.update(kw)
    return c


def rule(text, when, decision="HOLD", reason="ACCOUNT_TAKEOVER", freeze=False, stop=False,
         rid=None, priority=10, enabled=True):
    """Seed the compile cache with `text` and return the ruleset entry for it."""
    compiler._cache[text] = {"when": when, "then": {"decision": decision, "reason": reason,
                                                    "freeze": freeze}, "stop": stop}
    return {"id": rid or "R-" + text[:8], "priority": priority, "enabled": enabled, "text": text}


class Night:
    """Builds events for one fresh session."""

    def __init__(self, accounts=(("A-1", "C-1", 80000),), rules=(), default=("APPROVE", "NONE"),
                 cap=5, gap_ms=300):
        self.sid = "S-" + uuid.uuid4().hex[:8]
        self.seq = 0
        self.start = self.ev("SESSION_START", 0, config={
            "night_start": ts(0), "night_end": ts(330), "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap_ms,
            "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in accounts],
            "rules": {"version": "T", "default": {"decision": default[0], "reason": default[1]},
                      "rules": list(rules)}})

    def ev(self, typ, minute, seq=None, **fields):
        if seq is None:
            self.seq += 1
            seq = self.seq
        e = {"session_id": self.sid, "seq": seq, "type": typ, "ts": ts(minute),
             "received_at": ts(minute)}
        e.update(fields)
        return e

    def transfer(self, minute, amount, account="A-1", cid="C-1", payee="X-1", first_seen=None,
                 rail="NPSB", device="D-1", geo="Dhaka", memo=None, **kw):
        f = dict(customer=customer(cid), account_id=account, amount=amount, rail=rail,
                 device_id=device, geo=geo,
                 counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen})
        if memo is not None:
            f["memo"] = memo
        f.update(kw)
        return self.ev("TRANSFER", minute, **f)

    def login(self, minute, success, cid="C-1", device="D-1"):
        return self.ev("LOGIN", minute, customer=customer(cid), device_id=device, geo="Dhaka",
                       success=success)


async def post(client, ev):
    body = ev if isinstance(ev, (bytes, str)) else json.dumps(ev, ensure_ascii=False)
    r = await client.post("/decide", content=body)
    return r.status_code, r.json()


def run(coro_fn):
    async def wrapper():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return await coro_fn(c)
    return asyncio.run(wrapper())


ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
