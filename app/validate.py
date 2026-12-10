"""Request validation (PS §7, §8.4). Returns an error code, or None when the event is valid."""
import re
from datetime import date, datetime

from .keywords import EVENT_TYPES, MONEY_IN, MONEY_OUT

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$", re.ASCII)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


def parse_ts(s):
    """Parse a contest timestamp; raises ValueError when malformed."""
    if not isinstance(s, str) or not TS_RE.match(s):
        raise ValueError(s)
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")


# --- field checkers: each raises Invalid -------------------------------------------------

def _get(obj, key):
    v = obj.get(key)
    if v is None:
        raise Invalid("MISSING_FIELD")
    return v


def _str(obj, key):
    v = _get(obj, key)
    if not isinstance(v, str):
        raise Invalid("INVALID_FIELD")
    return v


def _int(obj, key, minimum=None):
    v = _get(obj, key)
    if type(v) is not int or (minimum is not None and v < minimum):
        raise Invalid("INVALID_FIELD")
    return v


def _bool(obj, key):
    v = _get(obj, key)
    if type(v) is not bool:
        raise Invalid("INVALID_FIELD")
    return v


def _enum(obj, key, allowed):
    v = _get(obj, key)
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("INVALID_FIELD")
    return v


def _obj(obj, key):
    v = _get(obj, key)
    if not isinstance(v, dict):
        raise Invalid("INVALID_FIELD")
    return v


def _ts(obj, key):
    v = _get(obj, key)
    try:
        return parse_ts(v)
    except ValueError:
        raise Invalid("INVALID_FIELD")


def _customer(ev):
    c = _obj(ev, "customer")
    _str(c, "id")
    _enum(c, "segment", SEGMENTS)
    _enum(c, "age_band", AGE_BANDS)
    _int(c, "account_age_days", 0)
    _int(c, "last_active_days", 0)
    _int(c, "avg_monthly_out", 0)
    _str(c, "home_geo")
    return c


def _memo(ev):
    m = ev.get("memo")
    if m is not None and not isinstance(m, str):
        raise Invalid("INVALID_FIELD")


def _config(ev):
    cfg = _obj(ev, "config")
    _ts(cfg, "night_start")
    _ts(cfg, "night_end")
    _int(cfg, "hold_capacity_per_hour", 0)
    _int(cfg, "gap_timeout_ms", 0)
    accts = _get(cfg, "accounts")
    if not isinstance(accts, list):
        raise Invalid("INVALID_FIELD")
    for a in accts:
        if not isinstance(a, dict):
            raise Invalid("INVALID_FIELD")
        _str(a, "account_id")
        _str(a, "customer_id")
        _int(a, "balance", 0)
    _ruleset(cfg)


def _ruleset(obj):
    # Rulesets are always well-formed (RL §1.1); only check the shape we rely on.
    rs = _obj(obj, "rules")
    if not isinstance(rs.get("rules", []), list):
        raise Invalid("INVALID_FIELD")


def _type_fields(ev, t):
    if t == "SESSION_START":
        _config(ev)
        return
    if t == "RULES_UPDATE":
        _ruleset(ev)
        return
    if t == "SESSION_END":
        return
    if t == "ANALYST_VERDICT":
        _int(ev, "ref_seq", 1)
        _enum(ev, "verdict", VERDICTS)
        return
    _customer(ev)
    if t == "LOGIN":
        _str(ev, "device_id"); _str(ev, "geo"); _bool(ev, "success")
    elif t == "SIM_SWAP":
        pass
    elif t == "DEVICE_CHANGE":
        _str(ev, "old_device_id"); _str(ev, "new_device_id")
    elif t == "PASSWORD_RESET":
        _str(ev, "device_id"); _str(ev, "method")
    elif t == "BENEFICIARY_ADD":
        b = _obj(ev, "beneficiary")
        _str(b, "account_id"); _str(b, "bank"); _str(b, "name")
    else:  # money events
        _str(ev, "account_id")
        _int(ev, "amount", 1)
        if t == "TRANSFER":
            _enum(ev, "rail", RAILS); _str(ev, "device_id"); _str(ev, "geo")
            cp = _obj(ev, "counterparty")
            _str(cp, "account_id"); _str(cp, "bank"); _str(cp, "name")
            if "first_seen" not in cp:
                raise Invalid("MISSING_FIELD")
            fs = cp["first_seen"]
            if fs is not None:
                if not isinstance(fs, str) or not DATE_RE.match(fs):
                    raise Invalid("INVALID_FIELD")
                try:
                    date.fromisoformat(fs)
                except ValueError:
                    raise Invalid("INVALID_FIELD")
            _memo(ev)
        elif t == "MFS_CASHOUT":
            _str(ev, "agent_id"); _str(ev, "geo"); _memo(ev)
        elif t == "CARD_TXN":
            _str(ev, "card_id")
            m = _obj(ev, "merchant")
            _str(m, "id"); _str(m, "category"); _str(m, "country")
            _enum(ev, "entry_mode", ENTRY_MODES)
        elif t == "BILL_PAY":
            _str(ev, "biller_category")
        elif t == "SALARY_CREDIT":
            _str(ev, "source")
        elif t == "REMITTANCE_IN":
            _str(ev, "source_country")


def _accounts(ev, t, session):
    if t not in MONEY_IN and t not in MONEY_OUT:
        return
    accounts = session.accounts
    acct = accounts.get(ev["account_id"])
    if acct is None:
        raise Invalid("UNKNOWN_ACCOUNT")
    if acct.customer_id != ev["customer"]["id"]:
        raise Invalid("INVALID_FIELD")
    if t == "TRANSFER" and ev["rail"] == "INTERNAL":
        to = ev["counterparty"]["account_id"]
        if to not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
        if to == ev["account_id"]:
            raise Invalid("INVALID_FIELD")  # assumption A6: "another A- account"


def validate(ev, sessions):
    """Return None if valid, else the PS §8.4 error code. Never raises."""
    try:
        if not isinstance(ev, dict):
            raise Invalid("MALFORMED_JSON")
        _str(ev, "session_id")
        seq = _int(ev, "seq", 1)
        t = _str(ev, "type")
        ts = _ts(ev, "ts")
        ra = _ts(ev, "received_at")
        if t not in EVENT_TYPES:
            raise Invalid("UNKNOWN_TYPE")
        if ra < ts:
            raise Invalid("INVALID_FIELD")
        session = sessions.get(ev["session_id"])
        if t != "SESSION_START" and session is None:
            raise Invalid("UNKNOWN_SESSION")
        if (t == "SESSION_START") != (seq == 1):
            raise Invalid("INVALID_FIELD")
        _type_fields(ev, t)
        if session is not None:
            _accounts(ev, t, session)
        return None
    except Invalid as e:
        return e.code
