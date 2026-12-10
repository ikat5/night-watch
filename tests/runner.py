"""Replay a night file (Night 0 format) against a running service.

Usage: python tests/runner.py [--url URL] --night FILE
Compares status and every graded body field with strict JSON types; prints a report.
"""
import argparse
import asyncio
import json
import sys
import time

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


def same(a, b):
    """Strict structural equality: true != 1, key order ignored, array order kept."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def diff(expected, actual):
    out = []
    for k in GRADED:
        if k not in expected:
            continue
        if k == "facts" and isinstance(expected[k], dict):
            got = actual.get("facts") if isinstance(actual.get("facts"), dict) else {}
            for fk, fv in expected[k].items():
                if not same(fv, got.get(fk, None)):
                    out.append(f"facts.{fk}: expected {fv!r} got {got.get(fk, '<absent>')!r}")
        elif not same(expected[k], actual.get(k)):
            out.append(f"{k}: expected {expected[k]!r} got {actual.get(k, '<absent>')!r}")
    return out


async def send(client, url, event):
    t0 = time.monotonic()
    r = await client.post(url + "/decide", content=json.dumps(event, ensure_ascii=False).encode())
    return r.status_code, r.json(), time.monotonic() - t0


def wave_order(waves, kind, block):
    """The send order (list of seqs) of the block-th wave of this kind, if the night file has it."""
    same_kind = [w for w in waves if w.get("kind") == kind]
    if isinstance(block, int) and block < len(same_kind):
        return same_kind[block].get("order")
    return None


async def run_night(url, deliveries, client, waves=()):
    results = {}
    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        if d.get("wave", "seq") == "seq":
            results[i] = await send(client, url, d["event"])
            i += 1
            continue
        j = i  # a concurrent block: same wave kind and block id
        while j < len(deliveries) and deliveries[j].get("wave") == d["wave"] and deliveries[j].get("block") == d.get("block"):
            j += 1
        idx = list(range(i, j))
        order = wave_order(waves, d["wave"], d.get("block"))
        if order:
            idx.sort(key=lambda k: order.index(deliveries[k]["event"]["seq"])
                     if deliveries[k]["event"]["seq"] in order else len(order))

        async def staggered(k, delay):
            await asyncio.sleep(delay)
            results[k] = await send(client, url, deliveries[k]["event"])

        gap = 0.05 if d["wave"] == "ooo" else 0.0
        await asyncio.gather(*(staggered(k, n * gap) for n, k in enumerate(idx)))
        i = j
    return results


def report(deliveries, results):
    passed = 0
    for i, d in enumerate(deliveries):
        status, body, secs = results[i]
        problems = []
        if status != d["status"]:
            problems.append(f"status: expected {d['status']} got {status}")
        problems += diff(d["body"], body)
        if secs > 8:
            problems.append(f"latency {secs:.2f}s > 8s")
        ev = d["event"]
        tag = f"seq={ev.get('seq')} {ev.get('type')}"
        if problems:
            print(f"FAIL {tag}  " + "; ".join(problems))
        else:
            passed += 1
            print(f"PASS {tag}  {secs * 1000:.0f}ms")
    print(f"{passed}/{len(deliveries)} passed")
    return passed == len(deliveries)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--night", required=True)
    ap.add_argument("--session-suffix", default=str(int(time.time())),
                    help="appended to session ids so reruns do not hit stored answers")
    a = ap.parse_args()
    night = json.load(open(a.night, encoding="utf-8"))
    deliveries = night["deliveries"]
    for d in deliveries:
        d["event"] = dict(d["event"], session_id=d["event"]["session_id"] + "-" + a.session_suffix)
    async with httpx.AsyncClient(timeout=10) as client:
        results = await run_night(a.url.rstrip("/"), deliveries, client, night.get("waves", []))
    sys.exit(0 if report(deliveries, results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
