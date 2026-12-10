"""English rule text -> compiled rule, via an LLM plus a strict validator (RL §1, §1.7, §1.8).

Compilation is a pure function of the text, so results are cached globally (memory + disk)
and the same night always gets the same rules.
"""
import asyncio
import json
import logging
import os
import re
from pathlib import Path

import httpx

from .keywords import (BUILTINS, DECISIONS, EVENT_PATHS, EVENT_TYPES, FEATURES, KNOWN_FACTS, OPS,
                       REASONS)
from .validate import AGE_BANDS, ENTRY_MODES, RAILS, SEGMENTS, VERDICTS

log = logging.getLogger("nightwatch.compiler")
ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "compiled.json"
COMPILE_BUDGET_S = 5.0  # a request queued behind a compile still answers well under 8 s
MAX_DEPTH = 8
HEDGE_AFTER_S = 1.5  # DeepSeek usually answers in 1-2 s; a slower call gets a parallel twin
MAX_CALLS = 3
ENUM_VALUES = set().union(RAILS, SEGMENTS, AGE_BANDS, ENTRY_MODES, VERDICTS, EVENT_TYPES)

_cache = {}
_inflight = {}
_client = None


class CompileError(Exception):
    pass


def _cache_path():
    return Path(os.environ.get("COMPILE_CACHE", ROOT / "data" / "compiled_cache.json"))


def load_cache():
    for p in (FIXTURES, _cache_path()):
        try:
            _cache.update(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass


def _persist():
    p = _cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except OSError as e:
        log.warning("cache persist failed: %s", e)


# --- validator ---------------------------------------------------------------------------

def _digits(text):
    """Every number the text states, also with thousands separators removed ("50,000" -> 50000)."""
    found = set(re.findall(r"\d+", text))
    found |= {m.replace(",", "") for m in re.findall(r"\d{1,3}(?:,\d{3})+", text)}
    return found


def _check_value(op, v, text, digits):
    if op == "is_missing":
        return None
    if op in ("gt", "gte", "lt", "lte"):
        if type(v) is float and v.is_integer():
            v = int(v)
        if type(v) is not int:
            raise CompileError(f"{op} needs an integer")
    if op in ("in", "not_in", "contains_any"):
        if not isinstance(v, list):
            raise CompileError(f"{op} needs a list")
        if op == "contains_any" and not all(isinstance(e, str) for e in v):
            raise CompileError("contains_any needs strings")
    for e in (v if isinstance(v, list) else [v]):
        if type(e) is float:
            if not e.is_integer():
                raise CompileError("non-integer number")
            e = int(e)
        if type(e) is int and str(abs(e)) not in digits:
            raise CompileError(f"number {e} not in text")
        if isinstance(e, str) and e not in text and e not in ENUM_VALUES:
            raise CompileError(f"string {e!r} not in text")
    if isinstance(v, list):
        return [int(e) if type(e) is float else e for e in v]
    return int(v) if type(v) is float else v


def _check_cond(c, text, digits, depth=1):
    if depth > MAX_DEPTH or not isinstance(c, dict) or len(c) == 0:
        raise CompileError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise CompileError("group needs a list")
        return {k: [_check_cond(x, text, digits, depth + 1) for x in c[k]]}
    if "not" in c:
        return {"not": _check_cond(c["not"], text, digits, depth + 1)}
    fact, op = c.get("fact"), c.get("op")
    if not isinstance(fact, str) or op not in OPS:
        raise CompileError("bad leaf")
    if fact not in KNOWN_FACTS and not fact.startswith("UNDEFINED:"):
        fact = "UNDEFINED:" + fact
    m = re.search(r"_(\d+)m(?:_inc)?$", fact)
    if m and m.group(1) not in digits:
        raise CompileError(f"window of {fact} not in text")
    return {"fact": fact, "op": op, "value": _check_value(op, c.get("value"), text, digits)}


def normalize(raw, text):
    """Validate and repair an LLM result. Raises CompileError."""
    if not isinstance(raw, dict):
        raise CompileError("not an object")
    then = raw.get("then")
    if not isinstance(then, dict) or then.get("decision") not in DECISIONS or then.get("reason") not in REASONS:
        raise CompileError("bad outcome")
    stop = raw.get("stop")
    if type(stop) is not bool:
        raise CompileError("bad stop")
    freeze = then.get("freeze") is True and then["decision"] == "DECLINE"
    when = _check_cond(raw.get("when"), text, _digits(text))
    return {"when": when, "then": {"decision": then["decision"], "reason": then["reason"],
                                   "freeze": freeze}, "stop": stop}


# --- prompt --------------------------------------------------------------------------------

def _keyword_table():
    lines = ["EVENT FIELDS (read from the current event; a field it lacks is missing):"]
    lines += ["  " + p for p in sorted(EVENT_PATHS)]
    lines.append("BUILT-IN FACTS:")
    lines += [f"  {k}: {v}" for k, v in BUILTINS.items()]
    lines.append("FEATURES (computed from tonight's history; 'earlier' = before this event):")
    lines += [f"  {k}: {v['desc']}" for k, v in FEATURES.items()]
    return "\n".join(lines)


def _examples():
    gold = json.loads(FIXTURES.read_text(encoding="utf-8"))
    extra = {
        "Hold it for the analysts as mule activity and keep checking the rest when both the payee has received transfers from 3 or more different accounts in the 30 minutes before this event, counting this transfer too, and it is sent by RTGS.":
            {"when": {"all": [{"fact": "f.cp_senders_30m", "op": "gte", "value": 3},
                              {"fact": "event.rail", "op": "eq", "value": "RTGS"}]},
             "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
        "If it is not the case that both the customer is an elderly customer and the merchant's country is \"BD\", and the memo contains any of these, ignoring case: \"gift\", \"উপহার\", then approve it with no fraud reason and don't check any further rules.":
            {"when": {"all": [{"not": {"all": [{"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
                                                {"fact": "event.merchant.country", "op": "eq", "value": "BD"}]}},
                              {"fact": "event.memo", "op": "contains_any", "value": ["gift", "উপহার"]}]},
             "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": True},
        "Decline it as card testing, freeze the account and don't check any further rules if either the card's risk score is at least 80 or the method of the customer's latest password reset is missing or null.":
            {"when": {"any": [{"fact": "UNDEFINED:card risk score", "op": "gte", "value": 80},
                              {"fact": "f.last_reset_method", "op": "is_missing", "value": None}]},
             "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True}, "stop": True},
        "If the amount is the string \"7000\", or the rail is one of an empty list of values, which is never true, or the geo is none of these: \"Dhaka\", hold it for the analysts as a social engineering scam and keep checking the rest.":
            {"when": {"any": [{"fact": "event.amount", "op": "eq", "value": "7000"},
                              {"fact": "event.rail", "op": "in", "value": []},
                              {"fact": "event.geo", "op": "not_in", "value": ["Dhaka"]}]},
             "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, "stop": False},
    }
    gold.update(extra)
    return "\n\n".join(f"TEXT: {t}\nJSON: {json.dumps(r, ensure_ascii=False)}" for t, r in gold.items())


SYSTEM_PROMPT = None


def system_prompt():
    global SYSTEM_PROMPT
    if SYSTEM_PROMPT is None:
        SYSTEM_PROMPT = f"""You translate ONE bank fraud rule, spoken in English by a risk desk, into an exact JSON rule. Output ONLY a JSON object:
{{"when": <condition>, "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}}, "stop": true|false}}
condition = {{"fact": <keyword>, "op": <op>, "value": <value>}} | {{"all": [condition, ...]}} | {{"any": [condition, ...]}} | {{"not": condition}}
reason is one of: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.

OPERATORS: eq, neq (same JSON type), gt, gte, lt, lte (integers), in, not_in (array value), contains_any (array of strings), is_missing (value null).

HOW THE DESK SPEAKS (follow exactly):
- Every fact is named by its MEANING, never by keyword. Pick the ONE keyword below whose meaning fits exactly, including the window in minutes, the key (same account / same customer / same card / same device / same payee), the event kinds and whether THIS event is included. A phrase that states a keyword's whole meaning is ONE leaf: "a transfer to a payee they have never paid before" is just counterparty.is_new eq true (do not add event.type).
- "X or more" / "at least X" -> gte. "X or less" / "no more than X" -> lte. "more than X" -> gt. "less than X" -> lt.
- "is not equal to" / "is something other than" -> neq. "it is not the case that ..." -> not over the whole group it covers. "is missing or null" -> is_missing with value null.
- "is one of" -> in. "is none of" -> not_in (also for one element). "contains any of these, ignoring case: ..." -> contains_any.
- "one of an empty list of values, which is never true" -> in with []. "all of an empty list of conditions, which is always true" -> {{"all": []}}; "any one of an empty list of conditions" -> {{"any": []}}.
- Numbers are digits; "Taka"/"minutes" may follow. Quoted text values are copied EXACTLY (case, spaces, Bangla). Booleans true/false, null is null.
- When the type is named, use that type: "the number 1" -> 1, "the string \\"7000\\"" -> "7000".
- Published enums in plain words: "sent by RTGS" -> event.rail eq "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band eq "60+"; "online" -> event.entry_mode eq "ONLINE"; "at a point of sale" -> "POS".
- Grouping: "both ... and ...", "all of these: ...", "N things: ..." -> all. "either ... or ...", "any one of these: ..." -> any.
- Outcome: "approve it" -> APPROVE; "hold it (for the analysts)" -> HOLD; "decline it" -> DECLINE. Reason phrases: "as an account takeover", "as mule activity", "as a social engineering scam", "as card testing", "as a dormant reactivation", "with no fraud reason" -> NONE. "freeze the account" -> freeze true, otherwise false. "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Translate LITERALLY. The reason code or memo may hint at a purpose; ignore it and enforce the text exactly, even if it looks like a mistake. Add NO condition that is not said.
- If the text mentions something no keyword defines (a risk score, a count over a window not listed, etc.), use the fact "UNDEFINED:<short words>" with the stated op and value.

NEAR-TWIN KEYWORDS (choose by exact meaning): f.failed_25m vs f.failed_logins_20m/30m/45m/60m (customer) vs f.dev_fail_30m (device); f.out_cnt_60m vs f.out_count_10m/15m/20m/25m/30m; f.out_sum_30m (earlier only) vs f.out_sum_30m_inc (this event included); f.senders_to_cp_60m (this transfer included) vs f.payers_60m (earlier only); f.cp_senders_30m vs f.senders_15m; f.card_max_30m (earlier only) vs f.card_max_120m (included); f.card_30m / f.card_cnt_5m / f.card_count_10m / f.card_txn_15m / f.small_card_10m; f.cash_count_60m (same customer) vs f.cashouts_10m (same account); f.last_memo (transfers) vs f.last_out_memo (transfers and cash-outs); f.mins_since_fail (failed login) vs f.mins_since_login (successful login).

KEYWORDS:
{_keyword_table()}

EXAMPLES:
{_examples()}
"""
    return SYSTEM_PROMPT


# --- LLM call ------------------------------------------------------------------------------

def _get_client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=COMPILE_BUDGET_S)
    return _client


async def _llm(text, timeout):
    key = os.environ.get("LLM_API_KEY")
    if not key or os.environ.get("LLM_DISABLE") == "1":
        raise CompileError("LLM not configured")
    base = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    body = {
        "model": os.environ.get("LLM_MODEL", "deepseek-chat"),
        "temperature": 0,
        "max_tokens": 1200,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system_prompt()},
                     {"role": "user", "content": f"TEXT: {text}\nJSON:"}],
    }
    r = await _get_client().post(f"{base}/chat/completions", json=body, timeout=timeout,
                                 headers={"Authorization": f"Bearer {key}"})
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


async def _attempt(text, timeout):
    return normalize(await _llm(text, timeout), text)


async def _compile_one(text, deadline):
    """Up to 3 LLM calls inside the deadline: a hedge call starts when one is slow, a retry when one fails."""
    loop = asyncio.get_running_loop()
    pending, last, launched = set(), None, 0

    def launch():
        nonlocal launched
        remaining = deadline - loop.time()
        if launched >= MAX_CALLS or remaining < 0.5:
            return
        pending.add(asyncio.ensure_future(_attempt(text, remaining)))
        launched += 1

    launch()
    try:
        while pending:
            done, _ = await asyncio.wait(pending, timeout=HEDGE_AFTER_S,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:  # slow call: hedge with a parallel one
                launch()
                continue
            for t in done:
                pending.discard(t)
                if t.exception() is None:
                    _cache[text] = t.result()
                    _persist()
                    return t.result()
                last = t.exception()
                log.warning("compile call failed: %s", type(last).__name__)
            if not pending:  # every call so far failed fast: retry
                launch()
    finally:
        for t in pending:
            t.cancel()
    raise CompileError(str(last))


async def compile_text(text, deadline):
    if text in _cache:
        return _cache[text]
    task = _inflight.get(text)
    if task is None:
        task = asyncio.ensure_future(_compile_one(text, deadline))
        _inflight[text] = task
        task.add_done_callback(lambda _t: _inflight.pop(text, None))
    return await asyncio.shield(task)


async def compile_ruleset(rs):
    """Return (compiled ruleset, number of enabled rules that failed). Never raises."""
    default = rs.get("default") if isinstance(rs.get("default"), dict) else {}
    default = {"decision": default.get("decision", "APPROVE"), "reason": default.get("reason", "NONE")}
    enabled = [r for r in rs.get("rules", []) if isinstance(r, dict) and r.get("enabled") is True
               and isinstance(r.get("text"), str)]
    deadline = asyncio.get_running_loop().time() + COMPILE_BUDGET_S
    tasks = [asyncio.ensure_future(compile_text(r["text"], deadline)) for r in enabled]
    if tasks:  # hard cap: a slow LLM must never hold the seq queue past the 8 s answer limit
        await asyncio.wait(tasks, timeout=COMPILE_BUDGET_S)
    rules, failed = [], 0
    for r, t in zip(enabled, tasks):
        if not t.done() or t.cancelled() or t.exception() is not None:
            t.cancel()  # the shared compile keeps running (shielded) and fills the cache later
            failed += 1
            continue
        rules.append({"id": r["id"], "priority": r["priority"], "enabled": True, **t.result()})
    return {"version": rs.get("version"), "default": default, "rules": rules}, failed


load_cache()
