"""Unit checks: operators (RL §1.4), combine, features (RL §1.6), compiler validator (RL §1.8)."""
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
