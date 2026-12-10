"""The spoken names of facts, enums and historical measurements (RL §1.7, §2)."""

import re

from .keywords import EVENT_TYPES, FEATURES, OUT4
from .validate import AGE_BANDS, ENTRY_MODES, RAILS, SEGMENTS, VERDICTS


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
    "SALARIED": r"salaried(?: (?:customers?|workers?|employees?))?",
    "BUSINESS": r"business(?:es| customers?)?",
    "ELDERLY": r"elderly(?: customers?| people)?|senior citizens?",
    "EXPAT_FAMILY": r"expat(?:riate)? famil(?:y|ies)",
    "GENERAL": r"general(?: customers?| segment)?",
    "18-25": r"18\s*(?:[-–]|to|through|and)\s*25",
    "26-35": r"26\s*(?:[-–]|to|through|and)\s*35",
    "36-45": r"36\s*(?:[-–]|to|through|and)\s*45",
    "46-59": r"46\s*(?:[-–]|to|through|and)\s*59",
    "60+": r"60(?: years?(?: old)?)? (?:or more|or older|and older|and up)|at least 60",
    "INTERNAL": r"intrabank|within (?:the|this|the same|same) bank|internal(?: bank)? transfers?",
    "POS": r"point[ -]of[ -]sale|at a point[ -]of[ -]sale",
    "FRAUD": r"fraudulent",
    "LEGIT": r"legitimate",
    "LOGIN": r"log[ -]?ins?|log[ -]?in attempts?",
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
_ENUM_PATTERNS = {
    code: re.compile(
        rf"(?<![\w+-])(?:{re.escape(code)}|{ENUM_WORDS.get(code, re.escape(code))})(?![\w+-])",
        re.IGNORECASE,
    )
    for code in set().union(*ENUM_FIELDS.values())
}
# "No fraud reason" says nothing about an analyst verdict.
_ENUM_PATTERNS["FRAUD"] = re.compile(r"(?<![\w+-])(?:fraud(?!\s+reason\b)|fraudulent)(?![\w+-])", re.I)


def mentioned_enum(fact, value, text):
    return value in ENUM_FIELDS.get(fact, ()) and _ENUM_PATTERNS[value].search(text) is not None


def enum_value(fact, phrase):
    return next((value for value in sorted(ENUM_FIELDS.get(fact, ()))
                 if _ENUM_PATTERNS[value].fullmatch(phrase)), None)


NUMBER = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_BEFORE_NUMBER = {"at least": "gte", "no more than": "lte", "at most": "lte",
                  "more than": "gt", "less than": "lt"}
_AFTER_NUMBER = {"more": "gte", "later": "gte", "older": "gte",
                 "less": "lte", "fewer": "lte", "earlier": "lte", "younger": "lte"}
_PREFIX = "|".join(_BEFORE_NUMBER)
_SUFFIX = "|".join(_AFTER_NUMBER)
_UNIT = r"(?:taka|minutes?|days?|years?|percent|%)(?: ago| old)?"
NUMERIC = rf"(?:the number )?(?:(?:{_PREFIX}) )?{NUMBER}(?: {_UNIT})?(?: or (?:{_SUFFIX})(?: {_UNIT})?)?"
_NUMERIC = re.compile(rf"(?:the number )?(?:({_PREFIX}) )?({NUMBER})(?: {_UNIT})?(?: or ({_SUFFIX})(?: {_UNIT})?)?")


def number_comparison(phrase):
    match = _NUMERIC.fullmatch(phrase)
    if not match or (match[1] and match[3]):
        return None
    try:
        value = int(match[2].replace(",", ""))
    except ValueError:
        return None
    return _BEFORE_NUMBER.get(match[1], _AFTER_NUMBER.get(match[3], "eq")), value


def _without_article(phrase):
    return re.sub(r"^(?:the|this|current|our) ", "", phrase, count=1)


_NOUNS = {
    "event.type": r"(?:(?:current )?event )?(?:type|kind)(?: of (?:this|the) event)?",
    "event.amount": r"(?:event |transaction |payment |transfer )?amount(?: in (?:whole )?taka)?|amount of (?:this|the) (?:event|payment|transfer|transaction)",
    "event.account_id": r"(?:(?:customer's|sender's|own) )?account(?: id| identifier| number)?|customer's own account",
    "event.customer.id": r"customer(?:'s (?:id|identifier)| id| identifier)?",
    "event.customer.segment": r"customer(?:'s)? segment|segment of (?:this|the) customer",
    "event.customer.age_band": r"customer(?:'s)? (?:age band|age group)|age (?:band|group)",
    "event.customer.account_age_days": r"(?:customer's )?account age(?: in days)?|(?:number of )?days since (?:the |this |their |the customer's )?account (?:was opened|opened)",
    "event.customer.last_active_days": r"(?:number of )?days since (?:the |this )?customer was last active(?: before tonight)?|(?:customer's )?(?:days inactive|inactivity in days)",
    "event.customer.avg_monthly_out": r"(?:(?:customer's|their) )?(?:usual|average) monthly (?:outgoing (?:amount|payments)|spending|outflow)(?: in taka)?",
    "event.customer.home_geo": r"customer's (?:home (?:geo|area|city|district|location)|usual (?:city|district))|home (?:city|district|geo)",
    "event.geo": r"geo|(?:event |transaction |payment |transfer )?(?:location|place|city|district)|where (?:this|the) (?:event|transfer|payment|login) (?:happened|was made|took place)",
    "event.device_id": r"device(?:(?:'s)? id| identifier| used)?|device (?:used for|on) (?:this|the) (?:event|transfer|login|password reset)",
    "event.rail": r"(?:transfer )?rail|rail (?:used|of (?:this|the) transfer)",
    "event.memo": r"(?:(?:current|transfer|payment|cash-out) )?memo|memo (?:on|of|for) (?:this|the current) (?:transfer|payment|cash-out|event)",
    "event.counterparty.account_id": r"(?:payee|counterparty|recipient)(?:'s)? account(?: id| number)?|account of (?:the|this) (?:payee|recipient)",
    "event.counterparty.bank": r"(?:payee|counterparty|recipient)(?:'s)? bank|bank of (?:the|this) (?:payee|recipient)",
    "event.counterparty.name": r"(?:payee|counterparty|recipient)(?:'s)? name|name of (?:the|this) (?:payee|recipient)",
    "event.counterparty.first_seen": r"(?:payee's )?(?:first[- ]seen date|date (?:when )?(?:the |this )?customer first paid (?:the|this) payee)",
    "event.agent_id": r"(?:mfs )?agent(?: id| identifier)?|(?:mfs )?agent who (?:paid the cash out|handled (?:this|the) cash-out)",
    "event.card_id": r"card(?: id| identifier| used)?|card used (?:for|in) (?:this|the) payment",
    "event.merchant.id": r"merchant(?:'s)?(?: id| identifier)?",
    "event.merchant.category": r"merchant(?:'s)? category|what (?:the|this) merchant sells",
    "event.merchant.country": r"merchant(?:'s)? country|country of (?:the|this) merchant",
    "event.entry_mode": r"(?:card )?entry mode|how (?:the|this) card was used",
    "event.biller_category": r"bill(?:er's|er)? category|(?:kind|type) of bill",
    "event.source": r"salary (?:source|payer)|(?:employer|who paid (?:the|this)? ?salary)",
    "event.source_country": r"(?:remittance )?(?:source|origin) country|country (?:where |that )?(?:the|this) remittance (?:came|was sent) from",
    "event.success": r"(?:login )?success|whether (?:the|this) (?:log[ -]?in|login attempt) (?:succeeded|worked|was successful)",
    "event.old_device_id": r"old device(?: id)?|device before (?:the|this) change",
    "event.new_device_id": r"new device(?: id)?|device after (?:the|this) change",
    "event.method": r"(?:password )?reset method|method (?:of|for|used (?:in|for)) (?:this|the|the current) (?:password )?reset|how (?:the|this) password was reset",
    "event.beneficiary.account_id": r"(?:beneficiary|saved payee)(?:'s)? account(?: id| number)?|account (?:saved|added) as (?:a )?(?:payee|beneficiary)",
    "event.beneficiary.bank": r"(?:beneficiary|saved payee)(?:'s)? bank",
    "event.beneficiary.name": r"(?:beneficiary|saved payee)(?:'s)? name",
    "event.ref_seq": r"referenced (?:event )?(?:sequence number|seq)|(?:sequence number|seq) (?:of )?(?:the |an )?earlier event (?:the |this )?(?:analyst )?verdict (?:is about|refers to)",
    "event.verdict": r"(?:analyst(?:s'|s|'s)? )?verdict(?: (?:on|about) (?:the|an) earlier event)?",
    "account.balance": r"(?:(?:account(?:'s)?|customer's) )?(?:available |spendable )?balance(?: (?:immediately |just )?before (?:this|the) (?:event|payment|transaction))?|(?:amount|what) (?:the|this) customer could still spend(?: from (?:the|this) account)?(?: just before (?:this|the) event)?",
    "txn.hour": r"(?:local |dhaka )?hour(?: of (?:the day|(?:this|the) (?:event|transaction|payment)))?|hour (?:on|that) (?:the |a )?(?:clock in dhaka|dhaka clock)(?: showed)?(?: when (?:this|the) event (?:happened|occurred))?",
    "txn.geo_is_home": r"whether (?:the |this )?(?:event|transaction|payment|geo|location) (?:is|matches|was) (?:exactly )?(?:the |their )?customer's (?:home area|home geo|usual (?:city|district))|whether (?:this|the) payment (?:is|was) (?:made )?in (?:the|their) customer's home area",
    "txn.amount_pct_of_monthly_avg": r"(?:transaction |payment )?amount as (?:a |the )?(?:percentage|percent) of (?:the |this )?(?:customer's|their) (?:usual|average) monthly (?:spending|outgoing amount|outflow)",
    "counterparty.is_new": r"whether (?:the |this )?payee is new|whether (?:this|it) is a transfer to a payee (?:they|this customer|the customer) (?:have|has) never paid before",
    "counterparty.first_seen_days": r"(?:number of )?days since (?:the |this )?customer first paid (?:this|the) payee|how many days ago(?:, counted on a calendar in dhaka,)? (?:the |this )?customer first paid (?:this|the) payee",
    "counterparty.confirmed_fraud": r"whether (?:the |this )?payee (?:is|was|has been) (?:confirmed (?:as )?(?:fraud|fraudulent)|confirmed by (?:the )?analysts as (?:a )?fraudster)",
    "counterparty.mins_since_beneficiary_add": (
        r"(?:(?:full|whole) )?minutes since (?:(?:this|the) )?customer (?:last )?added (?:this|the) payee as (?:a )?beneficiary"
        r"|(?:(?:full|whole) )?minutes since (?:this|the) payee was (?:last )?added as (?:a )?beneficiary by (?:this|the) customer"
    ),
    "f.last_reset_method": r"(?:(?:password )?reset method (?:of|from)|method (?:of|used (?:for|in))) (?:the |this |their )?(?:customer's )?(?:latest|last|most recent)(?: earlier)? password reset",
    "f.new_device": r"(?:new device(?: id)?|device after the change) (?:of|from|in) (?:the |this |their )?(?:customer's )?(?:latest|last|most recent)(?: earlier)? device change",
    "f.last_memo": r"memo (?:of|on|from) (?:the |this |its |their )?(?:account's )?(?:latest|last|most recent)(?: earlier)? transfer(?: from (?:the |this |the same |same )?account)?",
    "f.last_out_memo": r"memo (?:of|on|from) (?:the |this |its |their )?(?:account's )?(?:latest|last|most recent)(?: earlier)? (?:transfer or mfs cash[ -]?out|mfs cash[ -]?out or transfer)(?: from (?:the |this |the same |same )?account)?",
}
_NOUN_PATTERNS = {fact: re.compile(words) for fact, words in _NOUNS.items()}

# The same history-event names work in "minutes since ..." and "was ... minutes ago".
_HISTORY = {
    "f.mins_since_device_change": r"device change|device (?:was |got )?changed",
    "f.mins_since_fail": r"(?:failed|unsuccessful) log[ -]?in(?: attempt)?",
    "f.mins_since_login": r"successful log[ -]?in(?: attempt)?",
    "f.mins_since_out": r"(?:one of )?(?:the )?outgoing payments?",
    "f.mins_since_reset": r"password reset|password (?:was |got )?reset",
    "f.mins_since_sim_swap": r"sim swap|sim(?: card)? (?:was |got )?swapped",
}
_HISTORY_PATTERNS = {fact: re.compile(words) for fact, words in _HISTORY.items()}


def history_fact(phrase):
    scoped = re.match(rf"(?P<entity>{_ENTITY})'s ", phrase)
    noun = phrase[scoped.end():] if scoped else re.sub(r"^(?:the |their |its )", "", phrase)
    noun = re.sub(r"^(?:(?:latest|last|most recent) )?(?:earlier )?", "", noun)
    ending = _KEY_AT_END.search(noun)
    if ending:
        noun = noun[:ending.start()]
    for fact, pattern in _HISTORY_PATTERNS.items():
        if pattern.fullmatch(noun):
            key = FEATURES[fact]["key"]
            if any(scope and _KEYS[_SCOPE.sub("", scope["entity"])] != key for scope in (scoped, ending)):
                return "UNDEFINED:minutes since " + phrase
            return fact
    return None


# All four types are spoken together for outgoing payments. Erase the gloss only
# after identifying its event types, so a subset cannot become all four types.
_EVENT_JOIN = re.compile(r",\s*(?:(?:and|or) )?| (?:and|or) ")
_OUTGOING = r"(?:outgoing(?: money)? payments?|money[ -]out payments?)"
_GLOSS = re.compile(rf"({_OUTGOING}) \(([^()]*)\)")


def _event_types(phrase, key=None):
    if re.fullmatch(_OUTGOING, phrase):
        return frozenset(OUT4)
    types = set()
    for name in _EVENT_JOIN.split(phrase):
        name = re.sub(r"^(?:(?:a|an|the|earlier|previous|prior|past) )*", "", name)
        if key == "card_id" and name in ("payment", "payments", "transaction", "transactions"):
            name = "card " + name
        event_type = enum_value("event.type", name)
        if not event_type:
            return None
        types.add(event_type)
    return frozenset(types)


def replace_outgoing_gloss(text):
    return _GLOSS.sub(lambda m: m[1] if _event_types(m[2]) == frozenset(OUT4) else m[0], text)


_CURRENT_EVENT = r"(?:this|the current) (?:event|one|transaction|(?:card|bill|outgoing) payment|payment|transfer|(?:mfs )?cash-out|log[ -]?in)"
_WINDOW = re.compile(
    r"\b(?:in|over|during|within|across) (?:the )?"
    r"(?:(?:last|past|previous|preceding) (?P<recent>[0-9]+) minutes?"
    rf"|(?P<before>[0-9]+) minutes? (?:just |immediately )?(?:before|prior to|leading up to) "
    rf"(?:{_CURRENT_EVENT}|now))\b"
)
_COUNT_CURRENT = re.compile(
    rf"(?<!\w)(?:,\s*|\(\s*)?(?:and )?(?:"
    rf"(?P<exclude>(?:not|without) (?:counting|including) {_CURRENT_EVENT}|excluding {_CURRENT_EVENT}"
    rf"|{_CURRENT_EVENT} (?:(?:is |was )?(?:not included|not counted|excluded)|does not count|doesn't count))"
    rf"|(?P<include>(?:count(?:ing)?|includ(?:e|ing)|plus) {_CURRENT_EVENT}"
    rf"|{_CURRENT_EVENT} (?:(?:is |was )?(?:also )?(?:included|counted)|(?:also )?counts)))"
    r"(?: too| as well)?(?: if (?:it (?:qualifies|is one)|applicable))?(?:\s*\))?"
)
_WINDOW_ENDPOINTS = re.compile(r"(?:,\s*|\(\s*)?both ends of (?:the )?window (?:are )?included\)?")


def window_parts(text):
    if "minute" not in text:
        return None
    text = _WINDOW_ENDPOINTS.sub(" ", text)
    match = _WINDOW.search(text)
    if match is None:
        return None
    try:
        minutes = int(match["recent"] or match["before"])
    except ValueError:
        return None
    remainder = text[:match.start()] + " " + text[match.end():]
    include = list(_COUNT_CURRENT.finditer(remainder))
    modes = {m["include"] is not None for m in include}
    if len(modes) > 1 or _WINDOW.search(remainder):
        return None
    remainder = " ".join(_COUNT_CURRENT.sub(" ", remainder).strip(" ,").split())
    return remainder, minutes, True in modes


_KEYS = {
    "account": "account_id", "customer": "customer.id", "card": "card_id",
    "device": "device_id", "payee": "counterparty.account_id", "payee account": "counterparty.account_id",
}
_ENTITY = r"(?:(?:the same|the current|this same|this|that|the|same|its|their) )?(?:payee account|account|customer|card|device|payee)"
_KEY_AT_END = re.compile(
    rf" (?:made |sent |carried out |recorded )?(?:from|of|on|with|by|to|using|for) (?P<entity>{_ENTITY})(?: used)?$"
)
_KEY_POSSESSIVE = re.compile(rf"^(?P<entity>{_ENTITY})'s ")
_AMOUNT_FILTER = re.compile(
    rf" (?:whose amounts? (?:is|was|are|were)|(?:each )?with (?:an? )?amount(?: of)?|of) (?P<value>{NUMERIC})(?: each| apiece)?$"
)
_FILTERS = {
    ("gte", 10000): FEATURES["f.dev_big_60m"]["flt"],
    ("lte", 100): FEATURES["f.small_card_10m"]["flt"],
}
_UNKNOWN_FILTER = object()
_NEW_PAYEE_FILTER = re.compile(
    r" to (?:new payees|payees (?:that |whom )?(?:it |they |the customer )?(?:(?:has|have) )?never (?:paid|transferred to) before)"
    r"(?: \((?:first_seen|first[- ]paid date) (?:is )?missing or null\))?$"
)
_SCOPE = re.compile(r"^(?:the same|the current|this same|this|that|the|same|its|their) ")


def _event_measure(phrase):
    """Read event types, the shared key and the filter from a measurement's subject."""
    phrase = _without_article(phrase)
    possessive = _KEY_POSSESSIVE.match(phrase)
    ending = _KEY_AT_END.search(phrase)
    key = None
    if possessive:
        key = _KEYS[_SCOPE.sub("", possessive["entity"])]
        phrase = phrase[possessive.end():]
    elif ending:
        key = _KEYS[_SCOPE.sub("", ending["entity"])]
        phrase = phrase[:ending.start()]

    filter_fn = None
    amount = _AMOUNT_FILTER.search(phrase)
    if amount:
        filter_fn = _FILTERS.get(number_comparison(amount["value"]), _UNKNOWN_FILTER)
        phrase = phrase[:amount.start()]
    new_payee = _NEW_PAYEE_FILTER.search(phrase)
    if new_payee:
        if filter_fn is not None:
            return None
        filter_fn = FEATURES["f.out_new_sum_90m"]["flt"]
        phrase = phrase[:new_payee.start()]
    ending = _KEY_AT_END.search(phrase)
    if ending:
        if key is not None:
            return None
        key = _KEYS[_SCOPE.sub("", ending["entity"])]
        phrase = phrase[:ending.start()]
    phrase = re.sub(r"^(?:(?:earlier|previous|past|prior) )+", "", phrase)
    failed = re.fullmatch(
        r"(?:failed |unsuccessful )(log[ -]?ins?(?: attempts?)?)"
        r"|(log[ -]?ins?(?: attempts?)?) (?:that failed|whose success (?:is|was) false)", phrase
    )
    if failed and filter_fn is None:
        filter_fn = FEATURES["f.dev_fail_30m"]["flt"]
        phrase = failed[1] or failed[2]
    elif re.fullmatch(r"successful log[ -]?ins?(?: attempts?)?", phrase) and filter_fn is None:
        filter_fn = FEATURES["f.mins_since_login"]["flt"]
        phrase = "logins"
    types = _event_types(phrase, key)
    return (types, key, filter_fn) if types else None


_DISTINCT_FIELDS = {
    "mfs agents": "agent_id", "agents": "agent_id", "devices": "device_id",
    "customers": "customer.id", "sending accounts": "account_id", "accounts": "account_id",
    "senders": "account_id",
}
_DIFFERENT = r"(?:different|distinct|unique|separate)"
_DISTINCT = re.compile(
    rf"{_DIFFERENT} ({'|'.join(_DISTINCT_FIELDS)})(?: \([a-z_.]+\))? "
    r"(?:among|in|across|over|for|used in|used for|seen in|involved in) (.+)"
)
_MEASURE = re.compile(
    r"(?:(?P<count>(?:total )?(?:number|count) of)"
    r"|(?P<sum>sum of (?:the )?amounts?(?: (?:over|of|from|among|across))?|(?:total|combined)(?: (?:amount|value|taka))? (?:of|from|over|across))"
    r"|(?P<max>(?:amount of (?:the )?)?(?:largest|maximum|highest|biggest)"
    r"(?: (?:amount|value)(?: (?:among|of|over|from|in|on))?)?)) (?P<events>.+)"
)
_FEATURE_BY_MEASURE = {
    (meta["kind"], frozenset(meta["types"]), meta["key"], meta["window"], meta["inc"], meta["flt"], meta["field"]): fact
    for fact, meta in FEATURES.items() if meta["window"] is not None
}


def measured_fact(phrase, minutes, included):
    match = _MEASURE.fullmatch(_without_article(phrase))
    if match is None:
        return None
    kind, description = next(key for key in ("count", "sum", "max") if match[key]), match["events"]
    field = None
    distinct = _DISTINCT.fullmatch(description) if kind == "count" else None
    if distinct:
        kind, field, description = "distinct", _DISTINCT_FIELDS[distinct[1]], distinct[2]
    measure = _event_measure(description)
    if measure is None:
        return None
    types, key, filter_fn = measure
    signature = (kind, types, key, minutes, included, filter_fn, field)
    fact = _FEATURE_BY_MEASURE.get(signature)
    return fact or f"UNDEFINED:{phrase} in {minutes} minutes" + (" including this event" if included else "")


def noun_fact(phrase):
    phrase = replace_outgoing_gloss(phrase)
    noun = _without_article(phrase)
    for fact, pattern in _NOUN_PATTERNS.items():
        if pattern.fullmatch(noun):
            return fact
    elapsed = re.fullmatch(r"(?:(?:number of|full|whole) )?minutes since (.+)", noun)
    if elapsed:
        return history_fact(elapsed[1])
    window = window_parts(phrase)
    return measured_fact(*window) if window else None


# Active voice measurements are read using the same descriptions as noun phrases.
_WINDOW_STATEMENTS = (
    (rf"(?P<entity>{_ENTITY}) (?:has )?(?:already )?(?:failed to log in|tried and failed to log in) (?P<value>{NUMERIC}) times",
     "number of failed logins by {entity}"),
    (rf"(?P<entity>{_ENTITY}) (?:has )?(?:already )?(?:made|sent|completed|recorded|processed|has|had|handled|saw|carried out|was used for) (?P<value>{NUMERIC}) (?P<events>.+)",
     "number of {events} by {entity}"),
    (rf"(?P<value>{NUMERIC}) (?P<events>.+?) (?:have been |were |was )?(?:made|sent|recorded|completed|processed) (?P<scope>(?:by|from|on|with|to) {_ENTITY})",
     "number of {events} {scope}"),
    (rf"there (?:have been|has been|were|was) (?P<value>{NUMERIC}) (?P<events>.+?) (?P<scope>(?:by|from|on|with|to|of) {_ENTITY})",
     "number of {events} {scope}"),
    (rf"(?P<value>{NUMERIC}) {_DIFFERENT} (?:sending )?(?:accounts|senders) (?:have )?(?:sent money|sent transfers|made transfers) to (?:this|the same|the) payee(?: in (?:earlier |previous )?transfers)?",
     "number of different sending accounts among transfers to this payee"),
    (rf"(?:the |this |the same )?payee (?:has )?(?:received|got) (?:earlier )?(?:transfers|money) from (?P<value>{NUMERIC}) {_DIFFERENT} (?:sending )?accounts",
     "number of different sending accounts among transfers to this payee"),
    (rf"(?P<value>{NUMERIC}) {_DIFFERENT} customers (?:have )?(?:logged in or (?:sent|made) transfers|made transfers or logged in) (?:on|from|with) (?P<entity>{_ENTITY})",
     "number of different customers among logins or transfers on {entity}"),
    (rf"(?P<entity>{_ENTITY}) (?:has )?(?:used|logged in on|cashed out through) (?P<value>{NUMERIC}) {_DIFFERENT} (?P<field>mfs agents|devices) (?:for|among|across|in) (?P<events>.+)",
     "number of different {field} among {events} by {entity}"),
    (rf"(?P<entity>{_ENTITY}) (?:has )?logged in (?:on|from|using) (?P<value>{NUMERIC}) {_DIFFERENT} devices",
     "number of different devices among logins by {entity}"),
    (rf"(?P<entity>{_ENTITY}) (?:has )?cashed out (?:at|through|using) (?P<value>{NUMERIC}) {_DIFFERENT} mfs agents",
     "number of different mfs agents among mfs cash-outs by {entity}"),
    (rf"(?P<entity>{_ENTITY}) (?:has )?(?:already )?(?:sent|spent|paid) (?P<value>{NUMERIC}) "
     r"(?:in total|(?:in total )?(?:across|over|on|in) (?P<events>.+))",
     "sum of amounts over {events} by {entity}"),
    (rf"(?P<entity>{_ENTITY}) (?:has )?(?:already )?(?:sent|spent|paid) (?P<value>{NUMERIC})(?: in total)? (?P<events>to (?:new payees|payees (?:that |whom )?(?:it |they |the customer )?(?:(?:has|have) )?never (?:paid|transferred to) before))",
     "sum of amounts over transfers {events} by {entity}"),
)
_WINDOW_PATTERNS = [(re.compile(words), noun) for words, noun in _WINDOW_STATEMENTS]


def window_comparison(phrase, minutes, included):
    for pattern, description in _WINDOW_PATTERNS:
        match = pattern.fullmatch(phrase)
        if match:
            parts = match.groupdict()
            if "events" in parts and parts["events"] is None:
                parts["events"] = "outgoing payments"
            fact = measured_fact(description.format_map(parts), minutes, included)
            if fact:
                return fact, match["value"]
    return None
