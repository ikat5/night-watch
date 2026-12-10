"""Unit checks: operators (RL §1.4), combine, features (RL §1.6), compiler validator (RL §1.8)."""
import json
from datetime import timedelta

import pytest

from app import compiler, rules
from app.features import Resolver, compute_feature
from conftest import T0, customer

# --- operators ------------------------------------------------------------------------------

L = rules.leaf


@pytest.mark.parametrize("f,op,v,want", [
    (5, "eq", 5, True), (True, "eq", 1, False), (1, "eq", True, False), ("a", "eq", "a", True),
    (None, "eq", None, False), (None, "neq", 5, False), (5, "neq", "5", False), (5, "neq", 6, True),
    (5, "gt", 4, True), (5, "gte", 5, True), (5, "lt", 5, False), (5, "lte", 5, True),
    (True, "gte", 0, False), ("5", "gt", 1, False), (None, "lt", 10, False),
    (10**20, "gt", 2**40, True),
    ("RTGS", "in", ["RTGS", "NPSB"], True), (1, "in", [True], False), ("X", "in", [], False),
    ("X", "not_in", ["Y"], True), ("Y", "not_in", ["Y"], False), (None, "not_in", ["Y"], False),
    (1, "not_in", ["1"], True), (5, "not_in", "abc", False),
    ("Gift for you", "contains_any", ["GIFT"], True), ("উপহার নিন", "contains_any", ["উপহার"], True),
    ("abc", "contains_any", [], False), ("abc", "contains_any", [""], True),
    (None, "contains_any", ["a"], False), (5, "contains_any", ["5"], False),
    ("Café", "contains_any", ["café"], True),
    (None, "is_missing", None, True), (0, "is_missing", None, False), (False, "is_missing", None, False),
    (5, "bogus", 5, False),
])
def test_leaf(f, op, v, want):
    assert L(f, op, v) is want


def test_groups():
    r = lambda _f: 1  # noqa: E731
    assert rules.evaluate({"all": []}, r) is True
    assert rules.evaluate({"any": []}, r) is False
    assert rules.evaluate({"not": {"any": []}}, r) is True
    leaf = {"fact": "x", "op": "eq", "value": 1}
    assert rules.evaluate({"all": [leaf, {"not": {"all": [leaf, {"any": [leaf]}]}}]}, r) is False


def test_combine():
    mk = lambda d, rs: {"then": {"decision": d, "reason": rs}}  # noqa: E731
    dflt = {"decision": "APPROVE", "reason": "NONE"}
    assert rules.combine([], dflt) == ("APPROVE", ["NONE"])
    assert rules.combine([mk("APPROVE", "NONE"), mk("HOLD", "MULE_ACTIVITY")], dflt) == ("HOLD", ["MULE_ACTIVITY"])
    assert rules.combine([mk("HOLD", "CARD_TESTING"), mk("DECLINE", "ACCOUNT_TAKEOVER"),
                          mk("HOLD", "CARD_TESTING")], dflt) == ("DECLINE", ["CARD_TESTING", "ACCOUNT_TAKEOVER"])
    assert rules.combine([mk("APPROVE", "NONE")], dflt) == ("APPROVE", ["NONE"])


def test_order_codepoint_ties():
    rs = [{"id": i, "priority": p, "enabled": e} for i, p, e in
          [("R-b", 1, True), ("R-B", 1, True), ("R-a", 0, True), ("R-z", 0, False)]]
    assert [r["id"] for r in rules.ordered(rs)] == ["R-a", "R-B", "R-b"]


# --- features ---------------------------------------------------------------------------------

def at(m, s=0):
    return T0 + timedelta(minutes=m, seconds=s)


def tr(acct="A-1", amount=100, payee="X-1", first_seen=None, cid="C-1", memo=None, device="D-1"):
    e = {"type": "TRANSFER", "account_id": acct, "amount": amount, "customer": customer(cid),
         "device_id": device, "counterparty": {"account_id": payee, "first_seen": first_seen}}
    if memo is not None:
        e["memo"] = memo
    return e


def login(ok, cid="C-1", device="D-1"):
    return {"type": "LOGIN", "success": ok, "customer": customer(cid), "device_id": device}


def test_window_edges_inclusive():
    hist = [(tr(), at(0)), (tr(), at(0, 1)), (tr(), at(19, 59))]
    # t = 30:00 -> window [20:00, 30:00]; 00:00 is out, 20:00 would be in
    assert compute_feature("f.out_count_10m", tr(), at(30), hist) == 0
    assert compute_feature("f.out_sum_30m", tr(), at(30), hist) == 300  # all three, 00:00 is exactly 30m ago
    hist2 = [(tr(amount=7), at(0))]
    assert compute_feature("f.out_sum_30m", tr(), at(30), hist2) == 7       # exactly W ago counts
    assert compute_feature("f.out_sum_30m", tr(), at(30, 1), hist2) == 0    # W + 1s is out


def test_key_and_null_key():
    hist = [(tr(acct="A-2"), at(1)), (tr(), at(2))]
    assert compute_feature("f.out_count_10m", tr(), at(5), hist) == 1
    cur = tr()
    del cur["device_id"]
    assert compute_feature("f.dev_fail_30m", cur, at(5), [(login(False), at(1))]) is None


def test_include_current_and_distinct():
    hist = [(tr(acct="A-2", payee="X-9"), at(1)), (tr(acct="A-3", payee="X-9"), at(2)),
            (tr(acct="A-2", payee="X-9"), at(3))]
    cur = tr(payee="X-9")
    assert compute_feature("f.senders_to_cp_60m", cur, at(5), hist) == 3   # A-2, A-3 + current A-1
    assert compute_feature("f.payers_60m", cur, at(5), hist) == 2          # earlier only


def test_latest_and_minutes():
    hist = [(login(False), at(1)), (login(True), at(3)), (login(False), at(4, 30))]
    cur = tr()
    assert compute_feature("f.mins_since_fail", cur, at(10), hist) == 5     # floor(5.5)
    assert compute_feature("f.mins_since_login", cur, at(10), hist) == 7
    assert compute_feature("f.failed_logins_45m", cur, at(10), hist) == 2
    assert compute_feature("f.mins_since_sim_swap", cur, at(10), hist) is None
    mh = [(tr(memo="hello"), at(1)), (tr(), at(2))]
    assert compute_feature("f.last_memo", cur, at(5), mh) is None            # latest has no memo


def test_builtins():
    cur = tr(amount=45000, first_seen="2026-12-01")
    cur["geo"] = "Rajshahi"
    hist = [({"type": "BENEFICIARY_ADD", "customer": customer(),
              "beneficiary": {"account_id": "X-1"}}, at(0))]
    r = Resolver(cur, at(12), hist, 80000, {"X-1"})
    assert r("account.balance") == 80000
    assert r("txn.hour") == 22
    assert r("txn.geo_is_home") is True
    assert r("txn.amount_pct_of_monthly_avg") == 150
    assert r("counterparty.is_new") is False
    assert r("counterparty.first_seen_days") == 9
    assert r("counterparty.confirmed_fraud") is True
    assert r("counterparty.mins_since_beneficiary_add") == 12
    assert r("event.counterparty.account_id") == "X-1"
    assert r("f.nonexistent") is None and r("UNDEFINED:risk score") is None


# --- compiler validator -------------------------------------------------------------------------

def test_validator_grounding_and_repair():
    text = "Hold it as mule activity and keep checking the rest when at least 50,000 Taka goes out in 30 minutes."
    raw = {"when": {"all": [{"fact": "f.out_sum_30m", "op": "gte", "value": 50000.0},
                            {"fact": "risk.score", "op": "gt", "value": 30}]},
           "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": True}, "stop": False}
    got = compiler.normalize(raw, text)
    assert got["when"]["all"][0]["value"] == 50000 and type(got["when"]["all"][0]["value"]) is int
    assert got["when"]["all"][1]["fact"] == "UNDEFINED:risk.score"
    assert got["then"]["freeze"] is False  # freeze only with DECLINE
    with pytest.raises(compiler.CompileError):
        compiler.normalize(dict(raw, when={"fact": "f.out_sum_60m", "op": "gte", "value": 50000}), text)
    with pytest.raises(compiler.CompileError):
        compiler.normalize(dict(raw, when={"fact": "event.amount", "op": "gte", "value": 999}), text)
    with pytest.raises(compiler.CompileError):
        compiler.normalize(dict(raw, then={"decision": "BLOCK", "reason": "NONE"}), text)


def test_validator_rejects_reserved_keyword_typos():
    text = "Hold it when failed logins or risk score is at least 2."
    base_then = {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}
    for typo in ("f.failed_login_45m", "event.customer.home", "txn.nope", "account.nope", "counterparty.nope"):
        with pytest.raises(compiler.CompileError):
            compiler.normalize({"when": {"fact": typo, "op": "gte", "value": 2}, "then": base_then, "stop": False}, text)
    got = compiler.normalize({"when": {"fact": "risk.score", "op": "gte", "value": 2}, "then": base_then, "stop": False}, text)
    assert got["when"]["fact"] == "UNDEFINED:risk.score"


def test_validator_whole_float_single_value_becomes_int():
    text = "Hold it when the amount is 50000 Taka or is one of these: 7."
    raw = {"then": {"decision": "HOLD", "reason": "NONE"}, "stop": False}
    for op in ("eq", "neq"):
        cond = {"fact": "event.amount", "op": op, "value": 50000.0}
        got = compiler.normalize(dict(raw, when=cond), text)["when"]["value"]
        assert got == 50000 and type(got) is int
    cond = {"fact": "event.amount", "op": "in", "value": [7.0]}
    assert compiler.normalize(dict(raw, when=cond), text)["when"]["value"] == [7]


@pytest.mark.parametrize("text,fact,op,correct,invalid", [
    ("The amount is at least 50,000 Taka.", "event.amount", "gte", 50000, 50),
    ("The amount is at least 12,345 Taka.", "event.amount", "gte", 12345, 345),
    ("The amount is less than -5 Taka.", "event.amount", "lt", -5, 5),
    ('The amount is the string "7000".', "event.amount", "eq", "7000", 7000),
    ('The memo contains any of these: "Cash", "উপহার".', "event.memo", "contains_any", ["Cash", "উপহার"], ["ash"]),
    ('The memo contains any of these: "".', "event.memo", "contains_any", [""], [" "]),
    ("The transfer is sent by RTGS.", "event.rail", "eq", "RTGS", "BEFTN"),
    ("The customer is an elderly customer.", "event.customer.segment", "eq", "ELDERLY", "BUSINESS"),
    ("The customer is aged 60 or more.", "event.customer.age_band", "eq", "60+", "46-59"),
    ("The payment is made at a point of sale.", "event.entry_mode", "eq", "POS", "ONLINE"),
    ("The analyst verdict is legitimate, with no fraud reason.", "event.verdict", "eq", "LEGIT", "FRAUD"),
])
def test_validator_requires_grounded_literals(text, fact, op, correct, invalid):
    cond = {"fact": fact, "op": op, "value": correct}
    raw = {"then": {"decision": "HOLD", "reason": "NONE"}, "stop": False, "when": cond}
    assert compiler.normalize(raw, text)["when"]["value"] == correct
    with pytest.raises(compiler.CompileError):
        compiler.normalize(dict(raw, when=dict(cond, value=invalid)), text)


def test_validator_rejects_none_literals_outside_is_missing():
    base_then = {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}
    for op in ("eq", "neq"):
        with pytest.raises(compiler.CompileError):
            compiler.normalize({"when": {"fact": "f.mins_since_login", "op": op, "value": None},
                                "then": base_then, "stop": False}, "Hold if login missing.")
    for op in ("in", "not_in"):
        with pytest.raises(compiler.CompileError):
            compiler.normalize({"when": {"fact": "event.memo", "op": op, "value": ["ok", None]},
                                "then": base_then, "stop": False}, 'Hold if memo is "ok".')


def test_compile_cache_revalidates_previous_translations(monkeypatch, tmp_path):
    valid = "The amount is at least 50 Taka."
    invalid = "The amount is at least 50,000 Taka."
    rule = {"when": {"fact": "event.amount", "op": "gte", "value": 50},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}
    path = tmp_path / "compiled_cache.json"
    path.write_text(json.dumps({valid: rule, invalid: rule}), encoding="utf-8")
    monkeypatch.setenv("COMPILE_CACHE", str(path))
    monkeypatch.setattr(compiler, "_cache", {})
    compiler.load_cache()
    assert compiler._cache[valid] == rule
    assert invalid not in compiler._cache


def test_system_prompt_lists_all_enums():
    from app import keywords, validate
    prompt = compiler.system_prompt()
    all_enums = (
        set(keywords.EVENT_TYPES)
        | validate.SEGMENTS
        | validate.AGE_BANDS
        | validate.RAILS
        | validate.ENTRY_MODES
        | validate.VERDICTS
    )
    missing = [e for e in sorted(all_enums) if e not in prompt]
    assert not missing, missing


# --- features not covered above (RL §2 Features, keywords.FEATURES desc) -----------------------------

def cash(acct="A-1", amount=100, agent="G-1", cid="C-1", memo=None):
    e = {"type": "MFS_CASHOUT", "account_id": acct, "amount": amount, "agent_id": agent,
         "customer": customer(cid)}
    if memo is not None:
        e["memo"] = memo
    return e


def card(amount=100, card_id="K-1", acct="A-1"):
    return {"type": "CARD_TXN", "account_id": acct, "amount": amount, "card_id": card_id,
            "customer": customer(), "merchant": {"id": "M-1", "category": "x", "country": "BD"},
            "entry_mode": "ONLINE"}


def test_account_cashout_features():
    hist = [(cash(agent="G-1", amount=500), at(0)), (cash(agent="G-2", amount=900), at(40)),
            (cash(acct="A-2", agent="G-9", amount=9999), at(45)), (cash(agent="G-1", amount=300), at(50))]
    # agents_90m: distinct agents of the same account, this cash-out included if it is one
    assert compute_feature("f.agents_90m", cash(agent="G-3"), at(55), hist) == 3
    assert compute_feature("f.agents_90m", tr(), at(55), hist) == 2
    assert compute_feature("f.cashouts_10m", cash(), at(55), hist) == 1        # same ACCOUNT only
    assert compute_feature("f.cash_count_60m", cash(), at(55), hist) == 4      # same CUSTOMER (A-2 is C-1 too)
    assert compute_feature("f.cash_max_45m", cash(), at(55), hist) == 900      # 00:00 is out, A-2 excluded
    assert compute_feature("f.cash_max_45m", cash(), at(55), []) is None


def test_customer_features():
    hist = [(tr(amount=100), at(0)), (login(True), at(1)), (tr(amount=250, acct="A-2"), at(2)),
            (tr(amount=7, cid="C-2", acct="A-3"), at(3)),
            ({"type": "PASSWORD_RESET", "customer": customer(), "method": "OTP"}, at(4)),
            ({"type": "PASSWORD_RESET", "customer": customer(), "method": "BRANCH"}, at(5)),
            ({"type": "DEVICE_CHANGE", "customer": customer(), "old_device_id": "D-1",
              "new_device_id": "D-9"}, at(6))]
    cur = tr()
    assert compute_feature("f.cust_amt_60m", cur, at(10), hist) == 350        # logins have no amount
    assert compute_feature("f.last_reset_method", cur, at(10), hist) == "BRANCH"
    assert compute_feature("f.last_reset_method", cur, at(10), hist[:3]) is None
    assert compute_feature("f.new_device", cur, at(10), hist) == "D-9"
    assert compute_feature("f.mins_since_device_change", cur, at(10), hist) == 4


def test_card_features():
    hist = [(card(900), at(0)), (card(50), at(80)), (card(100, card_id="K-2"), at(85)),
            (card(101), at(92)), (card(100), at(95))]
    cur = card(300)
    assert compute_feature("f.card_max_30m", cur, at(100), hist) == 101       # earlier only
    assert compute_feature("f.card_max_120m", cur, at(100), hist) == 900      # this one included
    assert compute_feature("f.card_max_120m", card(2000), at(100), hist) == 2000
    assert compute_feature("f.card_max_30m", cur, at(100), []) is None
    assert compute_feature("f.small_card_10m", cur, at(100), hist) == 1       # 100 counts, 101 does not
    assert compute_feature("f.card_count_10m", cur, at(100), hist) == 2
    for f in ("f.card_30m", "f.card_max_120m", "f.small_card_10m"):
        assert compute_feature(f, tr(), at(100), hist) is None                # no card_id on a transfer


def test_device_features():
    hist = [(tr(amount=10000), at(0)), (tr(amount=9999), at(1)), (cash(amount=50000), at(2)),
            (tr(amount=20000, device="D-2"), at(3)), (login(True, cid="C-2"), at(4)),
            (login(True, cid="C-3", device="D-2"), at(5)), (tr(cid="C-1"), at(6))]
    cur = tr()
    assert compute_feature("f.dev_big_60m", cur, at(10), hist) == 1           # cash-outs carry no device
    assert compute_feature("f.dev_people_60m", cur, at(10), hist) == 2        # C-1, C-2 on D-1
    assert compute_feature("f.dev_big_60m", card(), at(10), hist) is None
    assert compute_feature("f.dev_people_60m", cash(), at(10), hist) is None


def test_memo_features():
    hist = [(tr(memo="a"), at(1)), (cash(memo="b"), at(2))]
    cur = tr()
    assert compute_feature("f.last_memo", cur, at(5), hist) == "a"
    assert compute_feature("f.last_out_memo", cur, at(5), hist) == "b"
    assert compute_feature("f.last_memo", cur, at(5), hist + [(tr(memo=""), at(3))]) == ""
    assert compute_feature("f.last_out_memo", cur, at(5), hist + [(cash(), at(3))]) is None
    assert compute_feature("f.last_memo", cur, at(5), [(tr(memo="x", acct="A-2"), at(1))]) is None


def test_builtins_missing_cases():
    c = card(500)
    r = Resolver(c, at(12), [], 1000, set())
    assert r("txn.geo_is_home") is None                       # CARD_TXN carries no geo
    assert r("account.balance") == 1000 and r("txn.amount_pct_of_monthly_avg") == 1
    for f in ("counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
              "counterparty.mins_since_beneficiary_add"):
        assert r(f) is None                                   # transfers only
    t = tr(first_seen=None)
    t["geo"] = "Dhaka"
    r = Resolver(t, at(12), [], 1000, set())
    assert r("counterparty.is_new") is True and r("counterparty.first_seen_days") is None
    assert r("counterparty.confirmed_fraud") is False and r("counterparty.mins_since_beneficiary_add") is None
    assert r("txn.geo_is_home") is False
    r = Resolver(login(True), at(12), [], 1000, set())
    for f in ("account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
              "counterparty.is_new"):
        assert r(f) is None                                   # money-out events only


def test_compile_one_launches_with_short_budget_and_llm_strips_fences(monkeypatch):
    import asyncio
    # 1. _parse_json_content strips optional markdown fences
    assert compiler._parse_json_content('```json\n{"a": 1}\n```') == {"a": 1}
    assert compiler._parse_json_content('  ```\n{"a": 2}\n```  ') == {"a": 2}
    assert compiler._parse_json_content('{"a": 3}') == {"a": 3}

    # 2. _llm sends max_tokens=2048 and strips fences from response content
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": '```json\n{"ok": true}\n```'}}]}

    class FakeClient:
        async def post(self, url, json, timeout, headers):
            captured["max_tokens"] = json["max_tokens"]
            return FakeResp()

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_DISABLE", raising=False)
    monkeypatch.setattr(compiler, "_get_client", lambda: FakeClient())
    assert asyncio.run(compiler._llm("hello", 1.0)) == {"ok": True}
    assert captured["max_tokens"] == 2048

    # 3. _compile_one still launches first call when 0 < remaining < 0.5
    calls = {"n": 0}

    async def fast_llm(text, timeout):
        calls["n"] += 1
        return {"when": {"fact": "event.amount", "op": "gte", "value": 1},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}

    monkeypatch.setattr(compiler, "_llm", fast_llm)
    monkeypatch.setattr(compiler, "_cache", dict(compiler._cache))
    monkeypatch.setattr(compiler, "_persist", lambda: None)

    async def go():
        loop = asyncio.get_running_loop()
        return await compiler._compile_one("short budget amount at least 1", loop.time() + 0.25)

    res = asyncio.run(go())
    assert calls["n"] == 1 and res["when"]["value"] == 1
