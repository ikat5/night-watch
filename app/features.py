"""Fact resolution: event.* paths, built-in facts and f.* features (RL §1.5, §1.6).

Missing and null are the same for every operator, so both are represented as None.
"""
from datetime import date

from .keywords import BUILTINS, EVENT_PATHS, FEATURES, MONEY_OUT


def get_path(obj, path):
    for part in path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _same(a, b):
    return a is not None and type(a) is type(b) and a == b


def _hashable(v):
    try:
        hash(v)
        return (type(v).__name__, v)
    except TypeError:
        return (type(v).__name__, repr(v))


def _minutes(t, t0):
    return int((t - t0).total_seconds() // 60)


def compute_feature(name, cur, t, history):
    """history: list of (event, ts) already processed tonight, in seq order."""
    spec = FEATURES[name]
    keyval = get_path(cur, spec["key"])
    if keyval is None:
        return None  # current event has no value at the key (RL §1.6 item 3)
    types, flt, window = spec["types"], spec["flt"], spec["window"]
    cands = []
    for ev, ts in history:
        if ev.get("type") not in types or not _same(get_path(ev, spec["key"]), keyval):
            continue
        if window is not None and not (t.timestamp() - window * 60 <= ts.timestamp() <= t.timestamp()):
            continue
        if flt is not None and not flt(ev):
            continue
        cands.append((ev, ts))
    if spec["inc"] and cur.get("type") in types and (flt is None or flt(cur)):
        cands.append((cur, t))

    kind = spec["kind"]
    if kind == "count":
        return len(cands)
    if kind == "sum":
        return sum(ev["amount"] for ev, _ in cands if type(ev.get("amount")) is int)
    if kind == "max":
        amounts = [ev["amount"] for ev, _ in cands if type(ev.get("amount")) is int]
        return max(amounts) if amounts else None
    if kind == "distinct":
        return len({_hashable(v) for v in (get_path(ev, spec["field"]) for ev, _ in cands) if v is not None})
    if kind == "latest":
        return get_path(cands[-1][0], spec["field"]) if cands else None
    if kind == "mins":
        return _minutes(t, cands[-1][1]) if cands else None
    raise ValueError(kind)


def compute_builtin(name, cur, t, history, balance_before, fraud_payees):
    typ = cur.get("type")
    if typ not in MONEY_OUT:
        return None
    if name == "account.balance":
        return balance_before
    if name == "txn.hour":
        return t.hour  # ts is always +06:00, i.e. the Dhaka clock
    if name == "txn.geo_is_home":
        geo = cur.get("geo")
        return None if geo is None else geo == get_path(cur, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get_path(cur, "customer.avg_monthly_out")
        amt = cur.get("amount")
        if type(amt) is not int or type(avg) is not int:
            return None
        return amt * 100 // max(1, avg)
    if typ != "TRANSFER":
        return None
    cp = cur.get("counterparty") or {}
    fs = cp.get("first_seen")
    if name == "counterparty.is_new":
        return fs is None
    if name == "counterparty.first_seen_days":
        return None if fs is None else (t.date() - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        cid, payee = get_path(cur, "customer.id"), cp.get("account_id")
        for ev, ts in reversed(history):
            if (ev.get("type") == "BENEFICIARY_ADD" and _same(get_path(ev, "customer.id"), cid)
                    and _same(get_path(ev, "beneficiary.account_id"), payee)):
                return _minutes(t, ts)
        return None
    return None


class Resolver:
    """Resolves fact keywords for one event, caching each value."""

    def __init__(self, cur, t, history, balance_before, fraud_payees):
        self.cur, self.t, self.history = cur, t, history
        self.balance_before, self.fraud_payees = balance_before, fraud_payees
        self.cache = {}

    def __call__(self, fact):
        if fact not in self.cache:
            self.cache[fact] = self._resolve(fact)
        return self.cache[fact]

    def _resolve(self, fact):
        if not isinstance(fact, str):
            return None
        if fact in EVENT_PATHS:
            return get_path(self.cur, fact[len("event."):])
        if fact in FEATURES:
            return compute_feature(fact, self.cur, self.t, self.history)
        if fact in BUILTINS:
            return compute_builtin(fact, self.cur, self.t, self.history,
                                   self.balance_before, self.fraud_payees)
        return None  # undefined keyword reads as missing (RL §1.6 item 5)
