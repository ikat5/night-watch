"""Compile the spoken rule grammar in RL §1.7 into the evaluator's condition tree."""

import re
import time
from collections import deque

from .rule_phrases import (NUMERIC, enum_value, history_fact, measured_fact, noun_fact, number_comparison,
                           replace_outgoing_gloss, window_comparison, window_parts)


MAX_DEPTH = 8
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|“([^”]*)”|["“”]', re.DOTALL)
_QUOTE_TOKEN = re.compile(r"\x00q([0-9]+)\x00")
_PUNCTUATION = str.maketrans({"’": "'", "‘": "'", "–": "-", "−": "-", "‑": "-"})


class RuleSyntaxError(ValueError):
    """The rule could not be translated completely by the parser."""


def _separate_quotes(text, mask=False):
    pieces, literals = [], []
    end = 0
    for match in _QUOTED.finditer(text):
        if match[1] is None and match[2] is None:
            raise RuleSyntaxError("unclosed quoted value")
        segment = text[end:match.start()]
        if mask and "\x00" in segment:
            raise RuleSyntaxError("unexpected rule text character")
        pieces.append(segment)
        pieces.append(f"\x00q{len(literals)}\x00" if mask else " ")
        literals.append(re.sub(r'\\(["\\])', r"\1", match[1]) if match[1] is not None else match[2])
        end = match.end()
    pieces.append(text[end:])
    if mask and "\x00" in pieces[-1]:
        raise RuleSyntaxError("unexpected rule text character")
    return "".join(pieces).translate(_PUNCTUATION), literals


def grounded_text(text):
    """Keep exact quoted values separate from words the rule uses as syntax."""
    unquoted, literals = _separate_quotes(text)
    return " ".join(unquoted.split()), set(literals)


def _hide_quotes(text):
    visible, literals = _separate_quotes(text, mask=True)
    return " ".join(visible.lower().split()), literals


_REASONS = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
    "no fraud reason": "NONE",
}
_OUTCOME = re.compile(
    rf"\b(approve|hold|decline) it(?:,? \(?for the analysts\)?)?,? "
    rf"(?:as (?:an? )?|with )({'|'.join(_REASONS)})\b"
)
_DIRECTIVE = re.compile(
    r"(?:[.;] *(?:(?:once|when|if) (?:that|it|this|the rule|this rule) matches|if so|then|in that case),? *)?"
    r"(?:, *)?(?:\band )?\b(freeze the account|don't check any further rules|do not check any further rules|keep checking the rest)\b"
)
_CONDITION_START = re.compile(r"^(?:this (?:applies|holds) )?(?:if|when|whenever|provided that|in the case that)\b[ ,:]*")
_CONDITION_END = re.compile(r"\b(?:then|in that case|if so|when (?:that|it|this) matches)\b[ ,.:\-]*$")


def _rule_parts(text):
    outcomes = list(_OUTCOME.finditer(text))
    if len(outcomes) != 1:
        raise RuleSyntaxError("expected one decision and reason")
    outcome = outcomes[0]
    before, after = text[:outcome.start()], text[outcome.end():]
    directives = [m[1] for m in _DIRECTIVE.finditer(after)]
    stops = [s for s in directives if s != "freeze the account"]
    if len(stops) != 1 or directives.count("freeze the account") > 1:
        raise RuleSyntaxError("expected one instruction to stop or continue")
    after = _DIRECTIVE.sub("", after).strip(" .,;:")
    before = _CONDITION_END.sub("", before).strip(" .,;:")
    if bool(before) == bool(after):
        raise RuleSyntaxError("expected one condition")
    condition = _CONDITION_START.sub("", before or after)
    decision = outcome[1].upper()
    then = {"decision": decision, "reason": _REASONS[outcome[2]],
            "freeze": decision == "DECLINE" and "freeze the account" in directives}
    return condition, then, stops[0] != "keep checking the rest"


_EMPTY_GROUP = re.compile(
    r"(all|any(?: one)?) of an empty list of conditions"
    r"(?: (?:hold|holds|are (?:true|met)|(?:is|are) satisfied))?"
    r"(?:,? which (?:is|are) (?:always true|always false|never true))?"
    r"(?:,? holds?)?"
)
_NEGATION = "it is not the case that "
_WORDS_TO_COUNT = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                   "eight": 8, "nine": 9, "ten": 10}
_COUNTED_GROUP = re.compile(
    rf"(?:these |all )?(?P<count>[0-9]+|{'|'.join(_WORDS_TO_COUNT)}) (?:things|conditions)"
    r"(?: come together| (?:are (?:true|met)|hold))? *: *"
)
_MARKED_GROUPS = (
    (re.compile(r"both(?: of (?:these|the following)(?: conditions| things)?)?(?: are (?:true|met))?(?: *: *| +)"), "all", 2),
    (re.compile(r"either(?: of (?:these|the following)(?: conditions| things)?)?(?: (?:is|are) (?:true|met))?(?: *: *| +)"), "any", 2),
    (re.compile(r"all of (?:these|the following)(?: conditions| things)?(?: (?:are (?:true|met)|hold))?(?: *: *| +)"), "all", None),
    (re.compile(r"any(?: one)? of (?:these|the following)(?: conditions| things)?(?: (?:is|are) (?:true|met))?(?: *: *| +)"), "any", None),
)
# Commas can separate conditions, elements of a list, or modifiers of a fact.
# Quotes and parenthesized qualifiers keep their separators local.
_DELIMITERS = re.compile(r"[()]|,(?![0-9])(?: (and|or)\b)?|\b(and|or)\b")
_GROUP_LEAD_IN = re.compile(r"^(?:(?:on top of|in addition to) (?:both of )?(?:those|these),? )")


def _condition_breaks(text):
    depth = 0
    cuts = []
    for token in _DELIMITERS.finditer(text):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth -= 1
            if depth < 0:
                return None
        elif not depth:
            cuts.append((token.start(), token.end(), token[1] or token[2]))
    return cuts if depth == 0 else None


_LIST_START = re.compile(r"^(?:these|the following)(?: values| strings| words| items)? *: *|^: *")
_LIST_COMMA = re.compile(r", *(?:(?:and|or) )?")
_LIST_JOIN = re.compile(r" (?:and|or) ")
_EMPTY_LIST = re.compile(r"an empty list(?: of (?:values|strings|words|items))?(?:,? which is (?:never true|always true|always false))?")
_LIST_OPS = {"one of": "in", "none of": "not_in", "not one of": "not_in"}
_JOIN = re.compile(r"\b(?P<join>"
                   r"(?:is|are|was|were) (?:not equal to|something other than|other than)|"
                   r"does not equal|(?:is|are|was|were) (?:equal to|one of|none of|not one of)|"
                   r"contains any of (?:these|the following)(?: strings| words| values)?(?:,? ignoring case| \(ignoring case\))?|"
                   r"(?:add|adds) up to|equals?|is|are|was|were)\b")
_UNKNOWN_NOUN = re.compile(r"[a-z]+(?:['-][a-z]+)*(?: [a-z]+(?:['-][a-z]+)*)*")
_NOT_A_NOUN = re.compile(r"\b(?:and|or|either|both|then|when|if|which|is|are|was|were|has|have|"
                         r"earlier|latest|last|previous|prior|ago|before|after|never|whether|used|made)\b")
_REFERENCE = "previous history event"
_HISTORY_REFERENCES = {
    "f.last_reset_method": "f.mins_since_reset", "f.new_device": "f.mins_since_device_change",
    "f.mins_since_reset": "f.mins_since_reset", "f.mins_since_device_change": "f.mins_since_device_change",
    "f.mins_since_sim_swap": "f.mins_since_sim_swap", "f.mins_since_fail": "f.mins_since_fail",
    "f.mins_since_login": "f.mins_since_login", "f.mins_since_out": "f.mins_since_out",
    "counterparty.mins_since_beneficiary_add": "counterparty.mins_since_beneficiary_add",
}
_HISTORY_ELAPSED = re.compile(rf"(?P<event>.+?) (?:(?:was|happened|occurred|took place) )?(?P<value>{NUMERIC})")
_HISTORY_METHOD = re.compile(
    r"(?:(?:the |this )?customer's |their |the )?(?:latest|last|most recent)(?: earlier)? password reset "
    r"(?:was done |was made |was performed )?(?:with|using) (?:a |the )?method (?P<value>.+)"
)
_NUMERIC_STATEMENTS = (
    ("event.customer.last_active_days",
     r"(?:the |this )?customer(?:'s account)? (?:has been|was|is) (?:inactive|dormant) for {value}"),
    ("event.customer.account_age_days",
     r"(?:(?:the |this )?customer's |their |the |this )?account (?:was opened|has been open for|is) {value}"),
    ("counterparty.first_seen_days",
     r"(?:(?:the|this) customer|they) first paid (?:the|this) payee {value}"),
    ("counterparty.mins_since_beneficiary_add",
     r"(?:(?:the|this) customer|they) (?:last )?added (?:the|this) payee as (?:a )?beneficiary {value}"),
    ("txn.amount_pct_of_monthly_avg",
     r"(?:the |this )?(?:payment |transaction |transfer )?amount (?:is|was) {value} (?:percent|%) of "
     r"(?:(?:the |this )?customer's |their )?(?:usual|average) monthly (?:spending|outgoing amount|outflow)"),
)
_NUMERIC_PATTERNS = [(fact, re.compile(words.format(value=rf"(?P<value>{NUMERIC})")))
                     for fact, words in _NUMERIC_STATEMENTS]
_HOUR_STATEMENT = re.compile(
    rf"(?:(?:(?:the|this) )?(?:event|transaction|transfer|payment) "
    rf"(?:(?:happens|happened|takes place|took place|is made|was made|is|was) )?)?"
    rf"(?:(?:at )?hour (?P<value>{NUMERIC})|(?P<bound>before|after) hour (?P<limit>{NUMERIC}))"
    rf"(?: (?:dhaka time|in dhaka))?(?: and (?P<end>before|after) hour (?P<end_value>{NUMERIC}))?"
)
_ENUM_STATEMENTS = (
    ("event.rail", r"(?:(?:the|this) (?:transfer|payment|money) |(?:it|this) )?(?:(?:is|was|gets) )?(?:sent|made|routed) (?:by|via|over|using|through) (.+)"),
    ("event.rail", r"(?:the|this) (?:transfer|payment) (?:uses|used|goes through|went through) (.+)"),
    ("event.entry_mode", r"(?:(?:(?:the|this) )?(?:card payment|payment|card transaction|card)|it) (?:is|was) (?:(?:made|used|done) )?(?:at (?:a |the )?)?(.+)"),
    ("event.customer.age_band", r"(?:(?:the|this) )?customer (?:is|was) (?:aged|ages?) (.+)"),
    ("event.customer.segment", r"(?:(?:the|this) )?customer (?:is|was) (?:an? )?(.+)"),
    ("event.type", r"(?:(?:(?:this|the|current) )?(?:event|transaction)|this|it) (?:is|was) (?:an? )?(.+)"),
)
_ENUM_STATEMENT_PATTERNS = [(fact, re.compile(words)) for fact, words in _ENUM_STATEMENTS]
_HOME_SUFFIX = re.compile(r" (?:(?P<away>outside|away from)|in) (?:the |this |their )?customer's (?:home area|home city|home district|usual city|usual district)$")
_NEW_PAYEE = re.compile(
    r"(?:(?:(?:this|it) (?:is|was)|(?:this|it)'s) )?a transfer to "
    r"(?:a new payee|a payee (?:(?:that |whom )?(?:they|this customer|the customer) (?:has|have) )?never (?:paid|transferred to) before)"
    r"|(?:(?:the|this) customer|they) (?:has|have) never paid (?:this|the) payee before"
    r"|(?:the|this) payee is (?P<negated>not )?new"
)
_FRAUD_PAYEE = re.compile(
    r"(?:the|this) payee (?:is|was|has been) (?P<negated>not )?confirmed "
    r"(?:(?:as (?:fraud|fraudulent|a fraudster)) by (?:the |bank's )?analysts"
    r"|by (?:the |bank's )?analysts as (?:fraud|fraudulent|a fraudster))"
    r"(?: (?:earlier )?tonight| earlier)?"
)
_NO_SUCCESS = re.compile(
    r"(?:the|this) customer (?:(?:has not|hasn't|has never) (?:logged in successfully|successfully logged in)|has no (?:earlier |previous )?successful log[ -]?in)"
    r"(?: (?:earlier )?tonight| before this event)?"
)
_LOGIN_STATUS = re.compile(
    r"(?:(?:the|this) )?(?:log[ -]?in(?: attempt)?) (?P<success>succeeded|worked|was successful|failed|did not succeed|did not work|was unsuccessful)"
)
_MISSING = object()
_LINKED_NUMERIC = re.compile(rf"({NUMERIC}) (and|or) (?:(?:is|was) )?({NUMERIC})")


def _leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


def _numeric_leaf(fact, phrase, override="eq"):
    comparison = number_comparison(phrase)
    if comparison is None:
        return None
    op, value = comparison
    if override != "eq" and op != "eq":
        return None
    return _leaf(fact, op if override == "eq" else override, value)


class _Parser:
    def __init__(self, literals, deadline):
        self.literals = literals
        self.deadline = deadline
        self.atoms = {}

    def _check_deadline(self):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise RuleSyntaxError("local parse timed out")

    def condition(self, text, depth=1):
        if depth > MAX_DEPTH:
            return None
        result = self.atom(text, depth)
        if result is not None:
            return result
        for kind in ("all", "any"):
            result = self.group(text, kind, depth, minimum=2)
            if result is not None:
                return result
        return None

    def atom(self, text, depth):
        self._check_deadline()
        text = text.strip()
        if not text or depth > MAX_DEPTH:
            return None
        unwrapped = text
        while unwrapped.startswith("(") and unwrapped.endswith(")") and _condition_breaks(unwrapped[1:-1]) is not None:
            self._check_deadline()
            unwrapped = unwrapped[1:-1].strip()
        if unwrapped != text:
            return self.condition(unwrapped, depth)
        if len(text) > 4096:
            return self._atom(text, depth)
        key = (text, depth)
        if key not in self.atoms:
            self.atoms[key] = self._atom(text, depth)
        return self.atoms[key]

    def _atom(self, text, depth):
        empty = _EMPTY_GROUP.fullmatch(text)
        if empty:
            return {"all" if empty[1] == "all" else "any": []}
        if text.startswith(_NEGATION):
            child = self.condition(text[len(_NEGATION):], depth + 1)
            return {"not": child} if child is not None else None
        count = _COUNTED_GROUP.match(text)
        if count:
            try:
                expected = _WORDS_TO_COUNT[count["count"]] if count["count"] in _WORDS_TO_COUNT else int(count["count"])
            except ValueError:
                return None
            return self.group(text[count.end():], "all", depth, expected)
        for marker, kind, expected in _MARKED_GROUPS:
            match = marker.match(text)
            if match:
                return self.group(text[match.end():], kind, depth, expected)
        if ", which means " in text:
            assertion, explanation = text.split(", which means ", 1)
            left, right = self.leaf(assertion), self.leaf(explanation)
            return left if left is not None and left == right else None
        return self.leaf(text)

    def group(self, text, kind, depth, expected=None, minimum=1):
        cuts = _condition_breaks(text)
        if cuts is None:
            return None
        joiner = "and" if kind == "all" else "or"
        cuts = [(start, end) for start, end, token in cuts if token in (None, joiner)]
        cuts.append((len(text), len(text)))
        if expected is not None and not 1 <= expected <= len(cuts):
            return None
        if len(cuts) < minimum:
            return None

        # Try a complete child at each possible boundary. A comma inside a list, or
        # an "or" in "or more", consumes more text when the shorter split cannot finish.
        last = len(cuts) - 1
        stack = [(0, 0)]
        children = []
        dead_ends = set()
        while stack:
            self._check_deadline()
            start, edge = stack[-1]
            remaining = expected - len(children) if expected is not None else None
            required = max(minimum - len(children), 1) if remaining is None else remaining
            if edge > last - required + 1:
                dead_ends.add((start, required))
                stack.pop()
                if children:
                    children.pop()
                continue
            if remaining == 1:
                edge = last
            stack[-1] = (start, edge + 1)
            right_required = required - 1 if remaining is not None else max(required - 1, 1)
            if (edge + 1, right_required) in dead_ends:
                continue

            offset = cuts[start - 1][1] if start else 0
            clause = _GROUP_LEAD_IN.sub("", text[offset:cuts[edge][0]].strip())
            child = self.atom(clause, depth + 1)
            if child is None:
                continue
            if edge == last:
                return {kind: [*children, child]}
            children.append(child)
            stack.append((edge + 1, edge + 1))
        return None

    def value(self, text, fact):
        text = text.strip()
        if text.startswith("the string "):
            match = _QUOTE_TOKEN.fullmatch(text.removeprefix("the string "))
            return self.literals[int(match[1])] if match else _MISSING
        match = _QUOTE_TOKEN.fullmatch(text)
        if match:
            return self.literals[int(match[1])]
        if text in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[text]
        enum = enum_value(fact, text)
        if enum is not None:
            return enum
        comparison = number_comparison(text)
        return comparison[1] if comparison and comparison[0] == "eq" else _MISSING

    def values(self, text, fact):
        text = _LIST_START.sub("", text.lstrip(": "))
        if _EMPTY_LIST.fullmatch(text):
            return []
        values = []
        for item in _LIST_COMMA.split(text):
            value = self.value(item, fact)
            if value is not _MISSING:
                values.append(value)
                continue
            joined = [self.value(word, fact) for word in _LIST_JOIN.split(item)]
            if _MISSING in joined:
                return None
            values.extend(joined)
        return values

    def compare(self, fact, op, phrase):
        phrase = phrase.strip()
        if op in ("in", "not_in", "contains_any"):
            values = self.values(phrase, fact)
            if values is not None and (op != "contains_any" or all(isinstance(v, str) for v in values)):
                return _leaf(fact, op, values)
            return None
        if op == "eq" and phrase in ("missing or null", "missing", "absent or null"):
            return _leaf(fact, "is_missing", None)
        value = self.value(phrase, fact)
        if value is not _MISSING:
            return _leaf(fact, op, value)
        return _numeric_leaf(fact, phrase) if op == "eq" else None

    def comparison(self, text, window=None):
        # Values can contain one further copula in an empty-list explanation
        # or a shared numeric comparison. Earlier joins belong to the subject
        # or another clause.
        for match in deque(_JOIN.finditer(text), maxlen=2):
            self._check_deadline()
            subject, phrase = text[:match.start()].strip(), text[match.end():].strip()
            if not subject or not phrase:
                continue
            join = match["join"]
            if join in ("add up to", "adds up to"):
                subject = "sum of amounts over " + subject
            fact = noun_fact(subject) if window is None else measured_fact(subject, *window)
            if fact is None:
                if window is not None or _NOT_A_NOUN.search(subject) or not _UNKNOWN_NOUN.fullmatch(subject):
                    continue
                fact = "UNDEFINED:" + subject.removeprefix("the ")
            op = "eq"
            if join.startswith("contains"):
                op = "contains_any"
            elif join.endswith(("not equal to", "other than")) or join == "does not equal":
                op = "neq"
            else:
                suffix = re.sub(r"^(?:is|are|was|were) ", "", join)
                op = _LIST_OPS.get(suffix, op)
            result = self.compare(fact, op, phrase)
            if result is not None:
                return result
            if op == "eq":
                linked = _LINKED_NUMERIC.fullmatch(phrase)
                if linked:
                    left, right = _numeric_leaf(fact, linked[1]), _numeric_leaf(fact, linked[3])
                    if left is not None and right is not None:
                        return {"all" if linked[2] == "and" else "any": [left, right]}
        return None

    def leaf(self, text):
        window = window_parts(text)
        if window:
            comparison = window_comparison(*window)
            if comparison:
                return _numeric_leaf(*comparison)
            condition = self.comparison(window[0], window[1:])
            if condition is not None:
                return condition
        for fact, pattern in _NUMERIC_PATTERNS:
            match = pattern.fullmatch(text)
            if match:
                return _numeric_leaf(fact, match["value"])
        hour = _HOUR_STATEMENT.fullmatch(text)
        if hour:
            bounds = {"before": "lt", "after": "gt", None: "eq"}
            start = _numeric_leaf("txn.hour", hour["value"] or hour["limit"], bounds[hour["bound"]])
            if hour["end"] and start:
                end = _numeric_leaf("txn.hour", hour["end_value"], bounds[hour["end"]])
                return {"all": [start, end]} if end else None
            return start
        home = _HOME_SUFFIX.search(text)
        for fact, pattern in _ENUM_STATEMENT_PATTERNS:
            match = pattern.fullmatch(text)
            mode_at_home = pattern.fullmatch(text[:home.start()]) if home and fact == "event.entry_mode" else None
            read = match if mode_at_home is None else mode_at_home
            if read:
                value = enum_value(fact, read[1])
                if value is not None:
                    condition = _leaf(fact, "eq", value)
                    return {"all": [condition, _leaf("txn.geo_is_home", "eq", home["away"] is None)]} if mode_at_home else condition
        if home and re.fullmatch(r"(?:(?:the|this) )?(?:event|transaction|transfer|payment|login) (?:is|was|happened|occurred|took place)(?: made)?", text[:home.start()]):
            return _leaf("txn.geo_is_home", "eq", home["away"] is None)
        match = _NEW_PAYEE.fullmatch(text)
        if match:
            return _leaf("counterparty.is_new", "eq", match["negated"] is None)
        match = _FRAUD_PAYEE.fullmatch(text)
        if match:
            return _leaf("counterparty.confirmed_fraud", "eq", match["negated"] is None)
        if _NO_SUCCESS.fullmatch(text):
            return _leaf("f.mins_since_login", "is_missing", None)
        match = _LOGIN_STATUS.fullmatch(text)
        if match:
            return _leaf("event.success", "eq", match["success"] in ("succeeded", "worked", "was successful"))
        match = _HISTORY_METHOD.fullmatch(text)
        if match:
            value = match["value"]
            stem = next((s for s in ("something other than ", "other than ") if value.startswith(s)), "")
            return self.compare("f.last_reset_method", "neq" if stem else "eq", value.removeprefix(stem))
        if "minute" in text:
            match = _HISTORY_ELAPSED.fullmatch(text)
            if match:
                name = match["event"]
                fact = _REFERENCE if name == "it" and "it happened " in text else history_fact(name)
                if fact:
                    return _numeric_leaf(fact, match["value"])
        return self.comparison(text)


def _resolve_history_reference(condition, previous=None):
    if "fact" in condition:
        fact = condition["fact"]
        if fact == _REFERENCE:
            if previous not in _HISTORY_REFERENCES:
                raise RuleSyntaxError("unknown event in elapsed-time comparison")
            fact = _HISTORY_REFERENCES[previous]
            condition["fact"] = fact
        return fact
    if "not" in condition:
        return _resolve_history_reference(condition["not"], previous)
    for children in condition.values():
        for child in children:
            previous = _resolve_history_reference(child, previous)
    return previous


def parse_rule(text, deadline=None):
    """Return the compiled rule or raise RuleSyntaxError if any clause is unresolved."""
    if deadline is not None and time.monotonic() >= deadline:
        raise RuleSyntaxError("local parse timed out")
    visible, literals = _hide_quotes(text)
    condition, then, stop = _rule_parts(visible)
    parser = _Parser(literals, deadline)
    when = parser.condition(replace_outgoing_gloss(condition))
    if when is None:
        raise RuleSyntaxError("unrecognized condition")
    _resolve_history_reference(when)
    return {"when": when, "then": then, "stop": stop}
