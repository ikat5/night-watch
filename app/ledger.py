"""Bank mechanics: the decision pipeline (PS §10.2), holds, freeze, capacity, verdicts (§10.3-10.5)."""
from . import rules
from .features import Resolver
from .keywords import MONEY_IN


class Account:
    __slots__ = ("customer_id", "available", "frozen")

    def __init__(self, customer_id, balance):
        self.customer_id, self.available, self.frozen = customer_id, balance, False


class Hold:
    __slots__ = ("account", "amount", "internal_to", "open")

    def __init__(self, account, amount, internal_to):
        self.account, self.amount, self.internal_to, self.open = account, amount, internal_to, True


def _explain(decision, matched, reasons, facts):
    who = f"by {', '.join(matched)}" if matched else "by default"
    s = f"{decision} {who} ({', '.join(reasons)})"
    if facts:
        s += "; facts: " + ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
    return s + "."


def _fmt(v):
    return "null" if v is None else "true" if v is True else "false" if v is False else str(v)


def _resp(decision, reasons, matched, actions, balance, explanation, facts=None):
    body = {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
            "actions": actions, "balance_after": balance}
    if facts is not None:
        body["facts"] = facts
    body["explanation"] = explanation
    return body


def money_event(s, ev, seq, t):
    """Run the 7-step pipeline for one valid money event and apply its effect."""
    acct = s.accounts[ev["account_id"]]
    amount = ev["amount"]
    # 1. money coming in
    if ev["type"] in MONEY_IN:
        acct.available += amount
        return _resp("APPROVE", ["NONE"], [], [], acct.available,
                     f"APPROVE: credit of {amount} to {ev['account_id']}.")
    # 2. frozen account
    if acct.frozen:
        return _resp("DECLINE", ["ACCOUNT_FROZEN"], [], [], acct.available,
                     f"DECLINE: account {ev['account_id']} is frozen.")
    # 3. funds
    if acct.available < amount:
        return _resp("DECLINE", ["INSUFFICIENT_FUNDS"], [], [], acct.available,
                     f"DECLINE: available {acct.available} is lower than {amount}.")
    # 4. rule engine
    resolve = Resolver(ev, t, s.history, acct.available, s.fraud_payees)
    res = rules.run(s.ruleset, resolve)
    decision, reasons, matched = res["decision"], res["reasons"], res["matched"]
    # 5. hold capacity (per Dhaka clock hour of ts)
    if decision == "HOLD":
        hour = (t.date(), t.hour)
        if s.hold_used.get(hour, 0) >= s.hold_capacity:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        else:
            s.hold_used[hour] = s.hold_used.get(hour, 0) + 1
    # 6. freeze
    actions = []
    if decision == "DECLINE" and res["freeze"]:
        actions = [{"type": "FREEZE", "account_id": ev["account_id"]}]
        acct.frozen = True
    # 7. apply
    internal_to = None
    if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
        internal_to = ev["counterparty"]["account_id"]
    if decision == "APPROVE":
        acct.available -= amount
        if internal_to:
            s.accounts[internal_to].available += amount
    elif decision == "HOLD":
        acct.available -= amount
        s.holds[seq] = Hold(ev["account_id"], amount, internal_to)
    expl = _explain(decision, matched, reasons, res["facts"])
    return _resp(decision, reasons, matched, actions, acct.available, expl, res["facts"])


def verdict(s, ev):
    """ANALYST_VERDICT side effects (PS §10.4). The response is always ACK."""
    ref = ev["ref_seq"]
    hold = s.holds.get(ref)
    if hold is not None and hold.open:
        hold.open = False
        if ev["verdict"] == "FRAUD":
            s.accounts[hold.account].available += hold.amount  # released
        elif hold.internal_to:
            s.accounts[hold.internal_to].available += hold.amount  # captured; receiver credited
    if ev["verdict"] == "FRAUD":
        past = s.by_seq.get(ref)
        if past is not None and past.get("type") == "TRANSFER":
            s.fraud_payees.add(past["counterparty"]["account_id"])
