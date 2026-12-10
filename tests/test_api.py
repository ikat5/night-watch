"""Phase gates P1-P9 through the real /decide endpoint (in-process)."""
import asyncio
import json

from conftest import ACK, Night, customer, post, rule, run, ts


# --- P1 foundation ------------------------------------------------------------------------

def test_health():
    async def go(c):
        r = await c.get("/health")
        return r.status_code, r.json()
    assert run(go) == (200, {"status": "ok"})


def test_malformed_and_routes():
    async def go(c):
        out = [await post(c, b) for b in (b"xx", b"", b"[1]", b'"x"', b"5", b"null", b'{"a":NaN}')]
        r404 = (await c.get("/nope")).status_code
        r405 = (await c.get("/decide")).status_code
        return out, r404, r405
    out, r404, r405 = run(go)
    assert all(o == (400, {"error": "MALFORMED_JSON"}) for o in out)
    assert (r404, r405) == (404, 405)


# --- P2 validation ------------------------------------------------------------------------

def _valid_events(n):
    """One valid event per type (after SESSION_START), in seq order."""
    cu = customer()
    return [
        n.login(1, False),
        n.ev("SIM_SWAP", 2, customer=cu),
        n.ev("DEVICE_CHANGE", 3, customer=cu, old_device_id="D-1", new_device_id="D-2"),
        n.ev("PASSWORD_RESET", 4, customer=cu, device_id="D-2", method="SMS_OTP"),
        n.ev("BENEFICIARY_ADD", 5, customer=cu, beneficiary={"account_id": "X-1", "bank": "B", "name": "N"}),
        n.transfer(6, 100),
        n.ev("MFS_CASHOUT", 7, customer=cu, account_id="A-1", amount=100, agent_id="AG-1", geo="Dhaka"),
        n.ev("CARD_TXN", 8, customer=cu, account_id="A-1", amount=100, card_id="K-1",
             merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="POS"),
        n.ev("BILL_PAY", 9, customer=cu, account_id="A-1", amount=100, biller_category="ELECTRICITY"),
        n.ev("SALARY_CREDIT", 10, customer=cu, account_id="A-1", amount=100, source="ACME"),
        n.ev("REMITTANCE_IN", 11, customer=cu, account_id="A-1", amount=100, source_country="AE"),
        n.ev("ANALYST_VERDICT", 12, ref_seq=7, verdict="LEGIT"),
        n.ev("RULES_UPDATE", 13, rules={"version": "R2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}),
        n.ev("SESSION_END", 14),
    ]


def test_all_15_types_valid():
    n = Night()

    async def go(c):
        res = [await post(c, n.start)]
        for e in _valid_events(n):
            res.append(await post(c, e))
        return res
    res = run(go)
    assert [s for s, _ in res] == [200] * 15
    assert res[0][1] == ACK


def _mutate(e, path, value, delete=False):
    e = json.loads(json.dumps(e))
    obj = e
    parts = path.split(".")
    for p in parts[:-1]:
        obj = obj[p]
    if delete:
        del obj[parts[-1]]
    else:
        obj[parts[-1]] = value
    return e


def test_validation_codes():
    n = Night()
    good = n.transfer(1, 1000)

    cases = [
        (_mutate(good, "session_id", None, True), "MISSING_FIELD"),
        (_mutate(good, "seq", None, True), "MISSING_FIELD"),
        (_mutate(good, "ts", None, True), "MISSING_FIELD"),
        (_mutate(good, "received_at", None, True), "MISSING_FIELD"),
        (_mutate(good, "customer.home_geo", None, True), "MISSING_FIELD"),
        (_mutate(good, "customer", None), "MISSING_FIELD"),
        (_mutate(good, "amount", None), "MISSING_FIELD"),
        (_mutate(good, "counterparty.first_seen", None, True), "MISSING_FIELD"),
        (_mutate(good, "amount", 0), "INVALID_FIELD"),
        (_mutate(good, "amount", -100), "INVALID_FIELD"),
        (_mutate(good, "amount", "15000"), "INVALID_FIELD"),
        (_mutate(good, "amount", 15000.5), "INVALID_FIELD"),
        (_mutate(good, "amount", True), "INVALID_FIELD"),
        (_mutate(good, "seq", True), "INVALID_FIELD"),
        (_mutate(good, "seq", 0), "INVALID_FIELD"),
        (_mutate(good, "seq", "1"), "INVALID_FIELD"),
        (_mutate(good, "type", 5), "INVALID_FIELD"),
        (_mutate(good, "rail", "SWIFT"), "INVALID_FIELD"),
        (_mutate(good, "ts", "2026-12-10 22:31:00"), "INVALID_FIELD"),
        (_mutate(good, "ts", "2026-12-10T22:31:00+05:00"), "INVALID_FIELD"),
        (_mutate(good, "ts", "2026-02-30T22:31:00+06:00"), "INVALID_FIELD"),
        (_mutate(good, "received_at", ts(0, 59)), "INVALID_FIELD"),
        (_mutate(good, "counterparty.first_seen", "10-12-2026"), "INVALID_FIELD"),
        (_mutate(good, "memo", 5), "INVALID_FIELD"),
        (_mutate(good, "customer.segment", "VIP"), "INVALID_FIELD"),
        (_mutate(good, "customer.age_band", "70+"), "INVALID_FIELD"),
        (_mutate(good, "customer.account_age_days", -1), "INVALID_FIELD"),
        (_mutate(good, "customer.id", "C-9"), "INVALID_FIELD"),
        (_mutate(good, "type", "FOO"), "UNKNOWN_TYPE"),
        (_mutate(good, "session_id", "NOPE"), "UNKNOWN_SESSION"),
        (_mutate(good, "account_id", "A-999"), "UNKNOWN_ACCOUNT"),
        (_mutate(_mutate(good, "rail", "INTERNAL"), "counterparty.account_id", "A-999"), "UNKNOWN_ACCOUNT"),
    ]

    async def go(c):
        await post(c, n.start)
        return [(await post(c, e), code) for e, code in cases]
    for (status, body), code in run(go):
        assert (status, body) == (400, {"error": code}), code


def test_optional_fields_and_400_does_not_take_turn():
    n = Night()

    async def go(c):
        await post(c, n.start)
        bad = _mutate(n.transfer(1, 1000), "amount", 0)          # seq 2, invalid
        r1 = await post(c, bad)
        ok = n.transfer(1, 1000, seq=2, extra_field={"x": 1})     # same seq, valid
        r2 = await post(c, ok)
        r3 = await post(c, n.transfer(2, 1000, memo=None, first_seen=None))
        return r1, r2, r3
    r1, r2, r3 = run(go)
    assert r1 == (400, {"error": "INVALID_FIELD"})
    assert r2[0] == 200 and r2[1]["balance_after"] == 79000  # 400 changed nothing
    assert r3[0] == 200 and r3[1]["balance_after"] == 78000


# --- P3 sessions / isolation ------------------------------------------------------------------

def test_isolation_same_account_id():
    a, b = Night(accounts=(("A-1", "C-1", 50000),)), Night(accounts=(("A-1", "C-1", 100000),))

    async def go(c):
        await asyncio.gather(post(c, a.start), post(c, b.start))
        ra, rb = await asyncio.gather(post(c, a.transfer(1, 10000)), post(c, b.transfer(1, 1)))
        return ra, rb
    ra, rb = run(go)
    assert ra[1]["balance_after"] == 40000 and rb[1]["balance_after"] == 99999


def test_concurrent_session_start_creates_one_session():
    n = Night()

    async def go(c):
        return await asyncio.gather(post(c, n.start), post(c, n.start))
    assert run(go) == [(200, ACK), (200, ACK)]


# --- P4 ordering / idempotency ------------------------------------------------------------------

def test_out_of_order_and_duplicates():
    n = Night()

    async def go(c):
        await post(c, n.start)
        e2, e3 = n.transfer(1, 1000), n.transfer(2, 2000)

        async def late(e, d):
            await asyncio.sleep(d)
            return await post(c, e)
        r3, r2 = await asyncio.gather(late(e3, 0), late(e2, 0.05))
        dup = await post(c, e2)
        dup_ra = await post(c, dict(e2, received_at=ts(5)))
        mism = await post(c, dict(e2, geo="Khulna"))
        return r2, r3, dup, dup_ra, mism
    r2, r3, dup, dup_ra, mism = run(go)
    assert r2[1]["balance_after"] == 79000 and r3[1]["balance_after"] == 77000  # 2 before 3
    assert dup == r2 and dup_ra == r2
    assert mism == (409, {"error": "PAYLOAD_MISMATCH"})


def test_gap_timeout_and_stale():
    n = Night(gap_ms=300)

    async def go(c):
        await post(c, n.start)
        lost = n.transfer(1, 1000)            # seq 2, delivered late
        e3 = n.transfer(2, 2000)              # seq 3
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        r3 = await post(c, e3)
        waited = loop.time() - t0
        stale = await post(c, lost)
        return r3, waited, stale
    r3, waited, stale = run(go)
    assert r3[1]["balance_after"] == 78000 and 0.25 < waited < 1.5
    assert stale == (409, {"error": "STALE_SEQ"})


def test_many_lost_seqs_one_timeout():
    n = Night(gap_ms=300)

    async def go(c):
        await post(c, n.start)
        for _ in range(5):
            n.transfer(1, 1)                   # seqs 2-6 never sent
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        r = await post(c, n.transfer(2, 1000))  # seq 7
        return r, loop.time() - t0
    r, waited = run(go)
    assert r[0] == 200 and waited < 1.0


def test_concurrent_duplicate_copies():
    n = Night()

    async def go(c):
        await post(c, n.start)
        e2, e3 = n.transfer(1, 1000), n.transfer(2, 1000)
        copies = [post(c, e3) for _ in range(5)]

        async def later():
            await asyncio.sleep(0.05)
            return await post(c, e2)
        res = await asyncio.gather(*copies, later())
        conflict = None
        return res, conflict
    res, _ = run(go)
    assert all(r == res[0] for r in res[:5]) and res[0][1]["balance_after"] == 78000


def test_buffered_conflict_is_mismatch():
    n = Night(gap_ms=500)

    async def go(c):
        await post(c, n.start)
        e2, e3 = n.transfer(1, 1000), n.transfer(2, 1000)
        first = asyncio.ensure_future(post(c, e3))
        await asyncio.sleep(0.05)
        conflict = await post(c, dict(e3, amount=5))
        await post(c, e2)
        return conflict, await first
    conflict, first = run(go)
    assert conflict == (409, {"error": "PAYLOAD_MISMATCH"}) and first[0] == 200


# --- P5 ledger ---------------------------------------------------------------------------------------

def test_ledger_core():
    n = Night()
    cu = customer()

    async def go(c):
        await post(c, n.start)
        out = [await post(c, n.transfer(1, 15000)),
               await post(c, n.ev("SALARY_CREDIT", 2, customer=cu, account_id="A-1", amount=5000, source="X")),
               await post(c, n.ev("REMITTANCE_IN", 3, customer=cu, account_id="A-1", amount=1000, source_country="AE")),
               await post(c, n.transfer(4, 999999)),
               await post(c, n.transfer(5, 71000))]
        return out
    out = run(go)
    assert [b["balance_after"] for _, b in out] == [65000, 70000, 71000, 71000, 0]
    assert out[1][1]["reason_codes"] == ["NONE"] and "facts" not in out[1][1]
    assert out[3][1]["decision"] == "DECLINE" and out[3][1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert out[3][1]["matched_rules"] == [] and "facts" not in out[3][1]
    assert out[4][1]["decision"] == "APPROVE"
    assert all("explanation" in b for _, b in out)


def test_default_hold_reserves():
    n = Night(default=("HOLD", "NONE"))

    async def go(c):
        await post(c, n.start)
        return await post(c, n.transfer(1, 10000))
    s, b = run(go)
    assert b["decision"] == "HOLD" and b["balance_after"] == 70000 and b["facts"] == {}


def test_rush_is_deterministic():
    for _ in range(3):
        n = Night()

        async def go(c):
            await post(c, n.start)
            evs = [n.transfer(1, 10000) for _ in range(30)]
            return await asyncio.gather(*(post(c, e) for e in evs))
        res = run(go)
        decisions = [b["decision"] for _, b in res]
        assert decisions == ["APPROVE"] * 8 + ["DECLINE"] * 22
        assert res[-1][1]["balance_after"] == 0


# --- P6 rules --------------------------------------------------------------------------------------------

def test_rule_order_stop_and_facts():
    r_b = rule("T-order-B", {"fact": "event.amount", "op": "gte", "value": 1}, "HOLD", "MULE_ACTIVITY",
               rid="R-B", priority=5)
    r_a = rule("T-order-A", {"fact": "event.amount", "op": "gte", "value": 1}, "APPROVE", "NONE",
               rid="R-A", priority=5)
    r_stop = rule("T-order-stop", {"fact": "event.amount", "op": "gt", "value": 10**18}, "DECLINE",
                  "CARD_TESTING", stop=True, rid="R-0", priority=1)
    r_late = rule("T-order-late", {"fact": "f.out_count_10m", "op": "gte", "value": 99}, rid="R-Z",
                  priority=99)
    r_off = rule("T-order-off", {"fact": "f.tr_max_60m", "op": "gte", "value": 0}, rid="R-OFF",
                 enabled=False)
    n = Night(rules=[r_b, r_a, r_stop, r_late, r_off])

    async def go(c):
        await post(c, n.start)
        return await post(c, n.transfer(1, 100))
    _, b = run(go)
    assert b["matched_rules"] == ["R-A", "R-B"]
    assert b["decision"] == "HOLD" and b["reason_codes"] == ["MULE_ACTIVITY"]
    assert b["facts"] == {"f.out_count_10m": 0}  # no event.*, no disabled rule


def test_stop_rule_hides_later_rules_but_keeps_their_facts():
    r1 = rule("T-stop-1", {"fact": "event.amount", "op": "gte", "value": 1}, "APPROVE", "NONE", stop=True,
              rid="R-1", priority=1)
    r2 = rule("T-stop-2", {"fact": "f.mins_since_login", "op": "is_missing", "value": None}, "DECLINE",
              "ACCOUNT_TAKEOVER", rid="R-2", priority=2)
    n = Night(rules=[r1, r2])

    async def go(c):
        await post(c, n.start)
        return await post(c, n.transfer(1, 100))
    _, b = run(go)
    assert b["matched_rules"] == ["R-1"] and b["decision"] == "APPROVE"
    assert b["facts"] == {"f.mins_since_login": None}


def test_rules_update_replaces_and_history_survives():
    r = rule("T-upd", {"fact": "f.failed_logins_60m", "op": "gte", "value": 2}, "HOLD", rid="R-U")
    n = Night()

    async def go(c):
        await post(c, n.start)
        await post(c, n.login(1, False))
        await post(c, n.login(2, False))
        await post(c, n.ev("RULES_UPDATE", 3, rules={"version": "2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [r]}))
        return await post(c, n.transfer(4, 100))
    _, b = run(go)
    assert b["matched_rules"] == ["R-U"] and b["facts"] == {"f.failed_logins_60m": 2}


def test_failed_update_keeps_previous_rules():
    r = rule("T-keep", {"fact": "event.amount", "op": "gte", "value": 1}, "HOLD", rid="R-K")
    n = Night(rules=[r])

    async def go(c):
        await post(c, n.start)
        upd = await post(c, n.ev("RULES_UPDATE", 1, rules={"version": "2", "default": {"decision": "APPROVE", "reason": "NONE"},
                                                          "rules": [{"id": "R-X", "priority": 1, "enabled": True, "text": "uncompilable text never cached"}]}))
        return upd, await post(c, n.transfer(2, 100))
    upd, (_, b) = run(go)
    assert upd == (200, ACK) and b["matched_rules"] == ["R-K"]


# --- P7 Night 0 style features through the API ----------------------------------------------------

def test_night0_shape():
    r3 = rule("T-n0", {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                               {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}, "HOLD", rid="R-ATO-03")
    n = Night(rules=[r3])

    async def go(c):
        await post(c, n.start)
        await post(c, n.login(10, False))
        await post(c, n.login(33, False))
        await post(c, n.ev("SIM_SWAP", 35, customer=customer()))
        return await post(c, n.transfer(50, 15000, payee="X-771"))
    _, b = run(go)
    assert b["decision"] == "HOLD" and b["balance_after"] == 65000
    assert b["facts"] == {"f.failed_logins_45m": 2, "f.mins_since_sim_swap": 15}


# --- P8 capacity / freeze ------------------------------------------------------------------------------

def test_hold_capacity():
    r = rule("T-cap", {"fact": "event.amount", "op": "gte", "value": 1}, "HOLD", "MULE_ACTIVITY", rid="R-C")
    n = Night(rules=[r], cap=1)

    async def go(c):
        await post(c, n.start)
        return [await post(c, n.transfer(m, 100)) for m in (30, 40, 50, 95)]  # 23:00,23:10,23:20,00:05
    out = [b for _, b in run(go)]
    assert out[0]["decision"] == "HOLD"
    assert out[1]["decision"] == "APPROVE" and out[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert out[1]["matched_rules"] == ["R-C"] and out[2]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert out[3]["decision"] == "HOLD"
    assert [b["balance_after"] for b in out] == [79900, 79800, 79700, 79600]


def test_freeze():
    r = rule("T-frz", {"fact": "event.amount", "op": "gte", "value": 5000}, "DECLINE", freeze=True, stop=True, rid="R-F")
    n = Night(rules=[r])
    cu = customer()

    async def go(c):
        await post(c, n.start)
        return [await post(c, n.transfer(1, 6000)), await post(c, n.transfer(2, 10)),
                await post(c, n.ev("SALARY_CREDIT", 3, customer=cu, account_id="A-1", amount=500, source="X"))]
    a, b, s = [x for _, x in run(go)]
    assert a["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and a["balance_after"] == 80000
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["actions"] == []
    assert s["decision"] == "APPROVE" and s["balance_after"] == 80500


def test_default_decline_does_not_freeze():
    n = Night(default=("DECLINE", "NONE"))

    async def go(c):
        await post(c, n.start)
        return [await post(c, n.transfer(1, 10)), await post(c, n.transfer(2, 10))]
    a, b = [x for _, x in run(go)]
    assert a["actions"] == [] and b["reason_codes"] == ["NONE"]


# --- P9 verdicts / INTERNAL -------------------------------------------------------------------------------

def test_verdicts_and_internal():
    hold = rule("T-vh", {"fact": "event.amount", "op": "gte", "value": 15000}, "HOLD", rid="R-H")
    n = Night(accounts=(("A-1", "C-1", 80000), ("A-2", "C-2", 0)), rules=[hold])

    async def go(c):
        await post(c, n.start)
        out = {}
        out["h1"] = await post(c, n.transfer(1, 15000, payee="X-771"))                 # seq2 HOLD
        out["fraud"] = await post(c, n.ev("ANALYST_VERDICT", 2, ref_seq=2, verdict="FRAUD"))
        out["again"] = await post(c, n.ev("ANALYST_VERDICT", 3, ref_seq=2, verdict="LEGIT"))
        out["t1"] = await post(c, n.transfer(4, 10, payee="X-771"))                     # sees 80000
        out["h2"] = await post(c, n.transfer(5, 15000, payee="A-2", rail="INTERNAL"))  # seq6 HOLD
        out["legit"] = await post(c, n.ev("ANALYST_VERDICT", 6, ref_seq=6, verdict="LEGIT"))
        out["a2"] = await post(c, n.transfer(7, 15000, account="A-2", cid="C-2", rail="NPSB"))
        out["ia"] = await post(c, n.transfer(8, 100, payee="A-2", rail="INTERNAL"))
        out["future"] = await post(c, n.ev("ANALYST_VERDICT", 9, ref_seq=99, verdict="FRAUD"))
        out["a2b"] = await post(c, n.transfer(10, 100, account="A-2", cid="C-2"))
        return out
    o = {k: v[1] for k, v in run(go).items()}
    assert o["h1"]["decision"] == "HOLD" and o["h1"]["balance_after"] == 65000
    assert o["fraud"] == ACK and o["again"] == ACK
    assert o["t1"]["balance_after"] == 79990  # released, second verdict ignored
    assert o["h2"]["balance_after"] == 64990
    assert o["a2"]["decision"] == "HOLD" and o["a2"]["balance_after"] == 0  # A-2 got 15000 on LEGIT
    assert o["ia"]["balance_after"] == 64890
    assert o["a2b"]["balance_after"] == 0  # 0 + 100 internal credit - 100


def test_confirmed_fraud_payee():
    r = rule("T-cf", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}, "DECLINE",
             "MULE_ACTIVITY", rid="R-CF")
    n = Night(rules=[r])

    async def go(c):
        await post(c, n.start)
        a = await post(c, n.transfer(1, 100, payee="X-9"))
        await post(c, n.ev("ANALYST_VERDICT", 2, ref_seq=2, verdict="FRAUD"))
        b = await post(c, n.transfer(3, 100, payee="X-9"))
        d = await post(c, n.transfer(4, 100, payee="X-8"))
        return a, b, d
    a, b, d = [x for _, x in run(go)]
    assert a["decision"] == "APPROVE" and a["facts"] == {"counterparty.confirmed_fraud": False}
    assert b["decision"] == "DECLINE" and b["facts"] == {"counterparty.confirmed_fraud": True}
    assert d["decision"] == "APPROVE"
