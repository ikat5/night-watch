"""Load test (NW-48) against a running service.

Usage: python tests/load.py [--url URL] [--sessions 5] [--runs 2]
Each session: SESSION_START, a 30-transfer rush sent at once, an out-of-order wave sent in reverse,
duplicate resends of the rush, then SESSION_END. Checks every answer arrives in < 8 s, duplicates
replay the same bytes, and every session (and every run) gets identical answers.
"""
import argparse
import asyncio
import json
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

T0 = datetime(2026, 12, 10, 22, 30, tzinfo=timezone(timedelta(hours=6)))
TEXTS = list(json.loads((Path(__file__).resolve().parent.parent / "fixtures" / "compiled.json")
                        .read_text(encoding="utf-8")))  # cached at boot, so no LLM call


def ts(minute):
    return (T0 + timedelta(minutes=minute)).isoformat()


def customer(cid):
    return {"id": cid, "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
            "home_geo": "Rajshahi", "account_age_days": 1460, "last_active_days": 1}


def night(sid):
    """All events of one night, seq 1..N (same content for every session except session_id)."""
    evs = []

    def ev(typ, minute, **f):
        e = {"session_id": sid, "seq": len(evs) + 1, "type": typ, "ts": ts(minute), "received_at": ts(minute)}
        e.update(f)
        evs.append(e)

    accts = [("A-1", "C-1", 80000), ("A-2", "C-2", 50000), ("A-3", "C-3", 0)]
    ev("SESSION_START", 0, config={
        "night_start": ts(0), "night_end": ts(330), "hold_capacity_per_hour": 3, "gap_timeout_ms": 2000,
        "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in accts],
        "rules": {"version": "L1", "default": {"decision": "APPROVE", "reason": "NONE"},
                  "rules": [{"id": f"R-{i}", "priority": i, "enabled": True, "text": t}
                            for i, t in enumerate(TEXTS, 1)]}})
    ev("LOGIN", 1, customer=customer("C-1"), device_id="D-1", geo="Dhaka", success=False)
    ev("LOGIN", 2, customer=customer("C-1"), device_id="D-1", geo="Dhaka", success=False)
    ev("SIM_SWAP", 3, customer=customer("C-1"))
    rnd = random.Random(42)
    for i in range(40):  # 30 for the rush, 10 for the out-of-order wave
        a, c = ("A-1", "C-1") if i % 2 == 0 else ("A-2", "C-2")
        ev("TRANSFER", 5 + i, customer=customer(c), account_id=a, amount=rnd.choice([500, 2500, 9000, 16000]),
           rail=rnd.choice(["NPSB", "BEFTN", "INTERNAL"]) if i % 5 else "NPSB", device_id="D-1", geo="Dhaka",
           counterparty={"account_id": "A-3" if i % 5 else f"X-{i % 7}", "bank": "B", "name": "N",
                         "first_seen": None if i % 3 else "2026-01-01"})
    ev("SESSION_END", 50)
    return evs


async def send(client, ev, lat):
    t = time.monotonic()
    r = await client.post("/decide", content=json.dumps(ev, ensure_ascii=False))
    lat.append(time.monotonic() - t)
    return r.status_code, r.content


async def one_session(client, lat):
    evs = night("L-" + uuid.uuid4().hex[:10])
    out = {1: await send(client, evs[0], lat)}
    for e in evs[1:4]:
        out[e["seq"]] = await send(client, e, lat)
    rush, wave = evs[4:34], evs[34:44]
    res = await asyncio.gather(*(send(client, e, lat) for e in rush))
    out.update({e["seq"]: r for e, r in zip(rush, res)})
    dups = random.Random(7).sample(rush, 10)
    res = await asyncio.gather(*(send(client, e, lat) for e in list(reversed(wave)) + dups))
    out.update({e["seq"]: r for e, r in zip(reversed(wave), res)})
    dup_ok = all(r == out[e["seq"]] for e, r in zip(dups, res[len(wave):]))
    out[evs[-1]["seq"]] = await send(client, evs[-1], lat)
    return [out[s] for s in sorted(out)], dup_ok


async def main(url, sessions, runs):
    lat, results, dup_ok = [], [], True
    async with httpx.AsyncClient(base_url=url, timeout=20) as client:
        for _ in range(runs):
            got = await asyncio.gather(*(one_session(client, lat) for _ in range(sessions)))
            results += [g[0] for g in got]
            dup_ok &= all(g[1] for g in got)
    first = results[0]
    same = all(r == first for r in results)
    statuses = sorted({s for s, _ in first})
    decisions = {}
    for s, body in first:
        d = json.loads(body).get("decision", f"err{s}")
        decisions[d] = decisions.get(d, 0) + 1
    worst = max(lat)
    print(f"requests={len(lat)} sessions={sessions}x{runs} statuses={statuses} decisions={decisions}")
    print(f"latency max={worst:.3f}s p50={sorted(lat)[len(lat) // 2]:.3f}s")
    print(f"identical_across_sessions_and_runs={same} duplicates_replay={dup_ok}")
    ok = same and dup_ok and worst < 8 and statuses == [200]
    print("PASS" if ok else "FAIL")
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--sessions", type=int, default=5)
    ap.add_argument("--runs", type=int, default=2)
    a = ap.parse_args()
    sys.exit(0 if asyncio.run(main(a.url, a.sessions, a.runs)) else 1)
