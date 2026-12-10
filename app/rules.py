"""Rule evaluation (RL §1.2-1.4) and decision combination (PS §10.2 step 4)."""
import unicodedata

from .keywords import ECHOABLE

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _is_int(x):
    return type(x) is int


def _nfc_lower(s):
    return unicodedata.normalize("NFC", s).lower()


def leaf(f, op, v):
    """One comparison. Missing/null (None) or a type the op rejects is False, except is_missing."""
    if op == "is_missing":
        return f is None
    if f is None:
        return False
    if op == "eq":
        return type(f) is type(v) and f == v
    if op == "neq":
        return type(f) is type(v) and f != v
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_int(f) and _is_int(v)):
            return False
        return {"gt": f > v, "gte": f >= v, "lt": f < v, "lte": f <= v}[op]
    if op in ("in", "not_in"):
        if not isinstance(v, list):
            return False
        hit = any(type(e) is type(f) and e == f for e in v)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(f, str) or not isinstance(v, list):
            return False
        fs = _nfc_lower(f)
        return any(isinstance(e, str) and _nfc_lower(e) in fs for e in v)
    return False


def evaluate(cond, resolve):
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return isinstance(cond["all"], list) and all(evaluate(c, resolve) for c in cond["all"])
    if "any" in cond:
        return isinstance(cond["any"], list) and any(evaluate(c, resolve) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], resolve)
    if "fact" in cond:
        return leaf(resolve(cond["fact"]), cond.get("op"), cond.get("value"))
    return False


def facts_read(cond, out):
    """Collect fact keywords in order of first appearance."""
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if isinstance(cond.get(k), list):
            for c in cond[k]:
                facts_read(c, out)
    if "not" in cond:
        facts_read(cond["not"], out)
    f = cond.get("fact")
    if isinstance(f, str) and f not in out:
        out.append(f)


def ordered(rules):
    """Enabled rules, lower priority first, ties by id code point (RL §1.2)."""
    return sorted((r for r in rules if r.get("enabled", True)), key=lambda r: (r["priority"], r["id"]))


def combine(matched, default):
    """Assumption A1: most severe matched decision wins; reasons in evaluation order, deduplicated."""
    if not matched:
        return default["decision"], [default["reason"]]
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons = []
    for r in matched:
        if r["then"]["reason"] not in reasons:
            reasons.append(r["then"]["reason"])
    if len(reasons) > 1 and "NONE" in reasons:
        reasons.remove("NONE")
    return decision, reasons


def run(ruleset, resolve):
    """Evaluate a compiled ruleset. Returns decision, reasons, matched ids, freeze flag, facts."""
    rules = ordered(ruleset["rules"])
    matched = []
    for r in rules:
        if evaluate(r["when"], resolve):
            matched.append(r)
            if r["stop"]:
                break
    decision, reasons = combine(matched, ruleset["default"])
    freeze = decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    names = []
    for r in rules:  # facts of every enabled rule, even after a stop (PS §8.2)
        facts_read(r["when"], names)
    facts = {n: resolve(n) for n in names if n in ECHOABLE}
    return {"decision": decision, "reasons": reasons, "matched": [r["id"] for r in matched],
            "freeze": freeze, "facts": facts}
