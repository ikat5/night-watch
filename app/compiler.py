"""English rule text -> compiled rule, via an LLM plus a strict validator (RL §1, §1.7, §1.8).

Validated translations are cached by text in memory and on disk.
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
COMPILE_BUDGET_S = 5.0
MAX_DEPTH = 8
HEDGE_AFTER_S = 1.5  # DeepSeek usually answers in 1-2 s; a slower call gets a parallel twin
MAX_CALLS = 3
ENUM_FIELDS = {
    "event.rail": RAILS,
    "event.customer.segment": SEGMENTS,
    "event.customer.age_band": AGE_BANDS,
    "event.entry_mode": ENTRY_MODES,
    "event.verdict": VERDICTS,
    "event.type": EVENT_TYPES,
}
ENUM_WORDS = {
    "STUDENT": r"students?",
    "BUSINESS": r"business(?:es)?",
    "ELDERLY": r"senior citizens?",
    "EXPAT_FAMILY": r"expat(?:riate)? famil(?:y|ies)",
    "18-25": r"18\s*(?:[-–]|to|through|and)\s*25",
    "26-35": r"26\s*(?:[-–]|to|through|and)\s*35",
    "36-45": r"36\s*(?:[-–]|to|through|and)\s*45",
    "46-59": r"46\s*(?:[-–]|to|through|and)\s*59",
    "60+": r"60(?: years?(?: old)?)?\s+(?:or more|or older|and older|and up)|at least 60",
    "INTERNAL": r"intrabank|within (?:the|this|the same|same) bank",
    "POS": r"point[ -]of[ -]sale",
    "FRAUD": r"fraudulent",
    "LEGIT": r"legitimate",
    "LOGIN": r"log[ -]?ins?",
    "DEVICE_CHANGE": r"device changes?",
    "SIM_SWAP": r"SIM swaps?",
    "PASSWORD_RESET": r"password resets?",
    "BENEFICIARY_ADD": r"beneficiary (?:adds?|additions?)|adding a beneficiary",
    "TRANSFER": r"transfers?",
    "MFS_CASHOUT": r"MFS cash[ -]?outs?",
    "CARD_TXN": r"card (?:payments?|transactions?)",
    "BILL_PAY": r"bill payments?",
    "SALARY_CREDIT": r"salary credits?",
    "REMITTANCE_IN": r"incoming remittances?",
    "ANALYST_VERDICT": r"analyst verdicts?",
    "SESSION_START": r"session starts?",
    "SESSION_END": r"session ends?",
    "RULES_UPDATE": r"rules(?:et)? updates?",
}
QUOTED = re.compile(r'"([^"]*)"')
NUMBER = re.compile(r"(?<![\w.+-])(?<![0-9],)[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?![\w+-]|[.,][0-9])")
RESERVED_FACT_PREFIXES = ("f.", "event.", "txn.", "account.", "counterparty.")

_cache = {}
_inflight = {}
_client = None


class CompileError(Exception):
    pass


def _cache_path():
    return Path(os.environ.get("COMPILE_CACHE", ROOT / "data" / "compiled_cache.json"))


def load_cache():
    for p in (_cache_path(), FIXTURES):
        try:
            entries = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(entries, dict):
            continue
        for text, rule in entries.items():
            try:
                _cache[text] = normalize(rule, text)
            except CompileError:
                log.warning("ignoring an invalid translation in %s", p.name)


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

def _mentioned_enum(fact, value, text):
    if value not in ENUM_FIELDS.get(fact, ()):
        return False
    code = r"fraud(?!\s+reason\b)" if value == "FRAUD" else re.escape(value)
    words = ENUM_WORDS.get(value)
    alternatives = f"{code}|{words}" if words else code
    return re.search(rf"(?<![\w+-])(?:{alternatives})(?![\w+-])", text, re.IGNORECASE) is not None


def _check_value(fact, op, value, text, numbers, strings):
    if op == "is_missing":
        return None
    array = op in ("in", "not_in", "contains_any")
    if array and not isinstance(value, list):
        raise CompileError(f"{op} needs a list")
    normalized = []
    for literal in value if array else [value]:
        if type(literal) is float:
            if not literal.is_integer():
                raise CompileError("non-integer number")
            literal = int(literal)
        if type(literal) not in (int, str, bool):
            raise CompileError("expected a scalar literal")
        if op in ("gt", "gte", "lt", "lte") and type(literal) is not int:
            raise CompileError(f"{op} needs an integer")
        if op == "contains_any" and not isinstance(literal, str):
            raise CompileError("contains_any needs strings")
        if type(literal) is int and str(literal) not in numbers:
            raise CompileError(f"number {literal} not in text")
        if isinstance(literal, str) and literal not in strings and not _mentioned_enum(fact, literal, text):
            raise CompileError(f"string {literal!r} not in text")
        normalized.append(literal)
    return normalized if array else normalized[0]


def _check_cond(c, text, numbers, strings, depth=1):
    if depth > MAX_DEPTH or not isinstance(c, dict) or len(c) == 0:
        raise CompileError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if len(c) != 1 or not isinstance(c[k], list):
            raise CompileError("bad group")
        return {k: [_check_cond(x, text, numbers, strings, depth + 1) for x in c[k]]}
    if set(c) == {"not"}:
        return {"not": _check_cond(c["not"], text, numbers, strings, depth + 1)}
    fact, op = c.get("fact"), c.get("op")
    if (set(c) != {"fact", "op", "value"} or not isinstance(fact, str)
            or not isinstance(op, str) or op not in OPS):
        raise CompileError("bad leaf")
    if fact not in KNOWN_FACTS and not fact.startswith("UNDEFINED:"):
        if fact.startswith(RESERVED_FACT_PREFIXES):
            raise CompileError(f"unknown keyword {fact!r}")
        fact = "UNDEFINED:" + fact
    m = re.search(r"_(\d+)m(?:_inc)?$", fact)
    if m and m.group(1) not in numbers:
        raise CompileError(f"window of {fact} not in text")
    return {"fact": fact, "op": op, "value": _check_value(fact, op, c["value"], text, numbers, strings)}


def normalize(raw, text):
    """Validate and repair an LLM result. Raises CompileError."""
    if not isinstance(raw, dict):
        raise CompileError("not an object")
    then = raw.get("then")
    if not isinstance(then, dict):
        raise CompileError("bad outcome")
    decision, reason = then.get("decision"), then.get("reason")
    if (not isinstance(decision, str) or decision not in DECISIONS
            or not isinstance(reason, str) or reason not in REASONS):
        raise CompileError("bad outcome")
    stop = raw.get("stop")
    if type(stop) is not bool:
        raise CompileError("bad stop")
    freeze = then.get("freeze") is True and decision == "DECLINE"
    strings = set(QUOTED.findall(text))
    unquoted = QUOTED.sub(" ", text)
    numbers = {token.removeprefix("+").replace(",", "") for token in NUMBER.findall(unquoted)}
    when = _check_cond(raw.get("when"), unquoted, numbers, strings)
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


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
- Enum values — event.type: LOGIN ("log-in"), DEVICE_CHANGE ("device change"), SIM_SWAP ("SIM swap"), PASSWORD_RESET ("password reset"), BENEFICIARY_ADD ("beneficiary add"), TRANSFER ("transfer"), MFS_CASHOUT ("MFS cash-out"), CARD_TXN ("card payment"), BILL_PAY ("bill payment"), SALARY_CREDIT ("salary credit"), REMITTANCE_IN ("incoming remittance"), ANALYST_VERDICT ("analyst verdict"), SESSION_START, SESSION_END, RULES_UPDATE; event.rail: NPSB, BEFTN, RTGS, INTERNAL ("intrabank"); event.entry_mode: ONLINE, POS ("point of sale"); event.verdict: FRAUD ("fraudulent"), LEGIT ("legitimate").
- Customer enums — event.customer.segment: STUDENT, SALARIED, BUSINESS, ELDERLY ("senior citizen"), EXPAT_FAMILY ("expat family"), GENERAL; event.customer.age_band: 18-25, 26-35, 36-45, 46-59, 60+ ("60 or more").
- Grouping: "both ... and ...", "all of these: ...", "N things: ..." -> all. "either ... or ...", "any one of these: ..." -> any.
- Outcome: "approve it" -> APPROVE; "hold it (for the analysts)" -> HOLD; "decline it" -> DECLINE. Reason phrases: "as an account takeover", "as mule activity", "as a social engineering scam", "as card testing", "as a dormant reactivation", "with no fraud reason" -> NONE. "freeze the account" -> freeze true, otherwise false. "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Translate LITERALLY. The reason code or memo may hint at a purpose; ignore it and enforce the text exactly, even if it looks like a mistake. Add NO condition that is not said.
- NEVER invent keyword names starting with f., event., txn., account., or counterparty. (only use exact keywords listed below). If the text mentions something no keyword defines (a risk score, a count over a window not listed, etc.), ALWAYS use the fact "UNDEFINED:<short words>" with the stated op and value.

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


def _parse_json_content(content):
    """Parse LLM completion text, stripping optional markdown code fences."""
    s = content.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*\n?", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\n?```\s*$", "", s)
    return json.loads(s)


async def _llm(text, timeout):
    key = os.environ.get("LLM_API_KEY")
    if not key or os.environ.get("LLM_DISABLE") == "1":
        raise CompileError("LLM not configured")
    base = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    body = {
        "model": os.environ.get("LLM_MODEL", "deepseek-chat"),
        "temperature": 0,
        "max_tokens": 2048,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system_prompt()},
                     {"role": "user", "content": f"TEXT: {text}\nJSON:"}],
    }
    r = await _get_client().post(f"{base}/chat/completions", json=body, timeout=timeout,
                                 headers={"Authorization": f"Bearer {key}"})
    r.raise_for_status()
    return _parse_json_content(r.json()["choices"][0]["message"]["content"])


async def _attempt(text, timeout):
    return normalize(await _llm(text, timeout), text)


async def _compile_one(text, deadline):
    """Up to 3 LLM calls inside the deadline: a hedge call starts when one is slow, a retry when one fails."""
    loop = asyncio.get_running_loop()
    pending, last, launched = set(), None, 0

    def launch():
        nonlocal launched
        remaining = deadline - loop.time()
        if launched >= MAX_CALLS or remaining <= 0 or (launched > 0 and remaining < 0.5):
            return
        pending.add(asyncio.ensure_future(_attempt(text, remaining)))
        launched += 1

    launch()
    try:
        while pending:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            done, _ = await asyncio.wait(pending, timeout=min(HEDGE_AFTER_S, remaining),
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
            if t.done() and not t.cancelled():
                t.exception()
            else:
                t.cancel()
    raise CompileError(str(last) if last is not None else "compile timeout")


def _compile_done(text, task):
    _inflight.pop(text, None)
    if not task.cancelled():
        task.exception()


async def compile_text(text, deadline):
    if text in _cache:
        return _cache[text]
    task = _inflight.get(text)
    if task is None:
        task = asyncio.ensure_future(_compile_one(text, deadline))
        _inflight[text] = task
        task.add_done_callback(lambda t: _compile_done(text, t))
    async with asyncio.timeout_at(deadline):
        return await asyncio.shield(task)


def empty_ruleset(rs):
    default = rs.get("default") if isinstance(rs.get("default"), dict) else {}
    default = {"decision": default.get("decision", "APPROVE"), "reason": default.get("reason", "NONE")}
    return {"version": rs.get("version"), "default": default, "rules": []}


async def compile_ruleset(rs):
    """Return a complete compiled ruleset or None if any enabled rule failed."""
    enabled = [r for r in rs.get("rules", []) if isinstance(r, dict) and r.get("enabled") is True]
    if any(not isinstance(r.get("text"), str) or not isinstance(r.get("id"), str)
           or type(r.get("priority")) is not int for r in enabled):
        return None
    deadline = asyncio.get_running_loop().time() + COMPILE_BUDGET_S
    translations = await asyncio.gather(*(compile_text(r["text"], deadline) for r in enabled),
                                        return_exceptions=True)
    if any(isinstance(r, BaseException) for r in translations):
        return None
    ruleset = empty_ruleset(rs)
    ruleset["rules"] = [{"id": r["id"], "priority": r["priority"], "enabled": True, **translation}
                        for r, translation in zip(enabled, translations)]
    return ruleset


load_cache()
