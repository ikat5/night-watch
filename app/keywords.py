"""Single source of truth for the Rule Language keyword table (RL §2)."""

EVENT_TYPES = frozenset({
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
    "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
    "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
})
MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
OUT4 = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE")
OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")

# RL §2 "Event fields": the only event.* paths a rule can read.
EVENT_PATHS = frozenset("event." + p for p in (
    "type", "amount", "account_id",
    "customer.id", "customer.segment", "customer.age_band", "customer.account_age_days",
    "customer.last_active_days", "customer.avg_monthly_out", "customer.home_geo",
    "geo", "device_id", "rail", "memo",
    "counterparty.account_id", "counterparty.bank", "counterparty.name", "counterparty.first_seen",
    "agent_id", "card_id", "merchant.id", "merchant.category", "merchant.country", "entry_mode",
    "biller_category", "source", "source_country", "success", "old_device_id", "new_device_id",
    "method", "beneficiary.account_id", "beneficiary.bank", "beneficiary.name", "ref_seq", "verdict",
))

BUILTINS = {
    "account.balance": "What the customer could still spend from account_id just before this event. Money-out events only.",
    "txn.hour": "The hour a clock in Dhaka showed when the event happened, 0-23. Money-out events only.",
    "txn.geo_is_home": "Whether geo is exactly customer.home_geo. Money-out events that carry a geo; missing on the others.",
    "txn.amount_pct_of_monthly_avg": "floor(amount x 100 / max(1, avg_monthly_out)). Money-out events only.",
    "counterparty.is_new": "Whether this is a transfer to a payee this customer has never paid before (first_seen is null). Transfers only.",
    "counterparty.first_seen_days": "How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if first_seen is null. Transfers only.",
    "counterparty.confirmed_fraud": "Whether the bank's analysts have confirmed this payee as a fraudster (a FRAUD verdict on an earlier transfer to it). Transfers only.",
    "counterparty.mins_since_beneficiary_add": "Full minutes since this customer last added this payee as a beneficiary. Missing if never. Transfers only.",
}


def _success_false(e):
    return e.get("success") is False


def _success_true(e):
    return e.get("success") is True


def _amount_ge_10000(e):
    a = e.get("amount")
    return type(a) is int and a >= 10000


def _amount_le_100(e):
    a = e.get("amount")
    return type(a) is int and a <= 100


def _first_seen_null(e):
    cp = e.get("counterparty")
    return not isinstance(cp, dict) or cp.get("first_seen") is None


# kind: count | sum | max | distinct | latest | mins
# key: dotted path shared between the current and past event
FEATURES = {}


def _f(name, kind, types, key, window=None, inc=False, flt=None, field=None, desc=""):
    FEATURES["f." + name] = dict(kind=kind, types=tuple(types), key=key, window=window,
                                 inc=inc, flt=flt, field=field, desc=desc)


_OUT_WORDS = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"

_f("agents_90m", "distinct", ["MFS_CASHOUT"], "account_id", 90, inc=True, field="agent_id",
   desc="Number of different MFS agents (agent_id) among MFS cash-outs from the same account in the 90 minutes before this event, this event included if it is one.")
_f("bills_20m", "count", ["BILL_PAY"], "account_id", 20,
   desc="Number of earlier bill payments from the same account in the 20 minutes before this event.")
_f("card_30m", "count", ["CARD_TXN"], "card_id", 30,
   desc="Number of earlier card payments with the same card in the 30 minutes before this event.")
_f("card_cnt_5m", "count", ["CARD_TXN"], "card_id", 5,
   desc="Number of earlier card payments with the same card in the 5 minutes before this event.")
_f("card_count_10m", "count", ["CARD_TXN"], "card_id", 10,
   desc="Number of earlier card payments with the same card in the 10 minutes before this event.")
_f("card_max_120m", "max", ["CARD_TXN"], "card_id", 120, inc=True,
   desc="Largest amount among card payments with the same card in the 120 minutes before this event, THIS event included.")
_f("card_max_30m", "max", ["CARD_TXN"], "card_id", 30,
   desc="Largest amount among earlier card payments with the same card in the 30 minutes before this event (this event not included).")
_f("card_txn_15m", "count", ["CARD_TXN"], "card_id", 15,
   desc="Number of earlier card payments with the same card in the 15 minutes before this event.")
_f("cash_count_60m", "count", ["MFS_CASHOUT"], "customer.id", 60,
   desc="Number of earlier MFS cash-outs by the same CUSTOMER in the 60 minutes before this event.")
_f("cash_max_45m", "max", ["MFS_CASHOUT"], "account_id", 45,
   desc="Largest amount among earlier MFS cash-outs from the same account in the 45 minutes before this event.")
_f("cashouts_10m", "count", ["MFS_CASHOUT"], "account_id", 10,
   desc="Number of earlier MFS cash-outs from the same ACCOUNT in the 10 minutes before this event.")
_f("cp_senders_30m", "distinct", ["TRANSFER"], "counterparty.account_id", 30, inc=True, field="account_id",
   desc="Number of different sending accounts among transfers to the same payee in the 30 minutes before this event, THIS transfer included.")
_f("cust_amt_60m", "sum", ["TRANSFER", "LOGIN"], "customer.id", 60,
   desc="Sum of amounts over the earlier transfers or logins of the same customer in the 60 minutes before this event.")
_f("dev_big_60m", "count", ["TRANSFER", "MFS_CASHOUT"], "device_id", 60, flt=_amount_ge_10000,
   desc="Number of earlier transfers or MFS cash-outs from the same DEVICE with amount at least 10000 in the 60 minutes before this event.")
_f("dev_fail_30m", "count", ["LOGIN"], "device_id", 30, flt=_success_false,
   desc="Number of earlier FAILED logins on the same DEVICE in the 30 minutes before this event.")
_f("dev_people_60m", "distinct", ["LOGIN", "TRANSFER"], "device_id", 60, field="customer.id",
   desc="Number of different customers among earlier logins or transfers on the same device in the 60 minutes before this event.")
_f("devices_60m", "distinct", ["LOGIN"], "customer.id", 60, field="device_id",
   desc="Number of different devices among earlier logins of the same customer in the 60 minutes before this event.")
_f("failed_25m", "count", ["LOGIN"], "customer.id", 25, flt=_success_false,
   desc="Number of earlier failed logins of the same customer in the 25 minutes before this event.")
for _n in (20, 30, 45, 60):
    _f(f"failed_logins_{_n}m", "count", ["LOGIN"], "customer.id", _n, flt=_success_false,
       desc=f"Number of earlier failed logins of the same customer in the {_n} minutes before this event.")
_f("last_memo", "latest", ["TRANSFER"], "account_id", field="memo",
   desc="The memo of the latest earlier transfer from the same account. Missing if none or it has no memo.")
_f("last_out_memo", "latest", ["TRANSFER", "MFS_CASHOUT"], "account_id", field="memo",
   desc="The memo of the latest earlier transfer or MFS cash-out from the same account. Missing if none or it has no memo.")
_f("last_reset_method", "latest", ["PASSWORD_RESET"], "customer.id", field="method",
   desc="The method of the customer's latest earlier password reset.")
_f("mins_since_device_change", "mins", ["DEVICE_CHANGE"], "customer.id",
   desc="Whole minutes since the customer's latest earlier device change. Missing if none.")
_f("mins_since_fail", "mins", ["LOGIN"], "customer.id", flt=_success_false,
   desc="Whole minutes since the customer's latest earlier FAILED login. Missing if none.")
_f("mins_since_login", "mins", ["LOGIN"], "customer.id", flt=_success_true,
   desc="Whole minutes since the customer's latest earlier SUCCESSFUL login. Missing if none.")
_f("mins_since_out", "mins", OUT4, "account_id",
   desc=f"Whole minutes since the latest earlier one of the {_OUT_WORDS} from the same account. Missing if none.")
_f("mins_since_reset", "mins", ["PASSWORD_RESET"], "customer.id",
   desc="Whole minutes since the customer's latest earlier password reset. Missing if none.")
_f("mins_since_sim_swap", "mins", ["SIM_SWAP"], "customer.id",
   desc="Whole minutes since the customer's latest earlier SIM swap. Missing if none.")
_f("new_device", "latest", ["DEVICE_CHANGE"], "customer.id", field="new_device_id",
   desc="The new device id of the customer's latest earlier device change.")
_f("out_cnt_60m", "count", OUT4, "account_id", 60,
   desc=f"Number of earlier {_OUT_WORDS} from the same account in the 60 minutes before this event.")
for _n in (10, 15, 20, 25, 30):
    _f(f"out_count_{_n}m", "count", OUT4, "account_id", _n,
       desc=f"Number of earlier {_OUT_WORDS} from the same account in the {_n} minutes before this event.")
_f("out_new_sum_90m", "sum", ["TRANSFER"], "account_id", 90, flt=_first_seen_null,
   desc="Sum of amounts over earlier transfers from the same account to payees never paid before (first_seen missing or null) in the 90 minutes before this event.")
_f("out_sum_30m_inc", "sum", OUT4, "account_id", 30, inc=True,
   desc=f"Sum of amounts over {_OUT_WORDS} from the same account in the 30 minutes before this event, THIS event included.")
for _n in (15, 30, 60, 90):
    _f(f"out_sum_{_n}m", "sum", OUT4, "account_id", _n,
       desc=f"Sum of amounts over earlier {_OUT_WORDS} from the same account in the {_n} minutes before this event (this event not included).")
_f("payers_60m", "distinct", ["TRANSFER"], "counterparty.account_id", 60, field="account_id",
   desc="Number of different sending accounts among EARLIER transfers to the same payee in the 60 minutes before this event (this transfer NOT included).")
_f("senders_15m", "distinct", ["TRANSFER"], "counterparty.account_id", 15, inc=True, field="account_id",
   desc="Number of different sending accounts among transfers to the same payee in the 15 minutes before this event, THIS transfer included.")
_f("senders_to_cp_60m", "distinct", ["TRANSFER"], "counterparty.account_id", 60, inc=True, field="account_id",
   desc="Number of different sending accounts among transfers to the same payee in the 60 minutes before this event, THIS transfer included.")
_f("small_card_10m", "count", ["CARD_TXN"], "card_id", 10, flt=_amount_le_100,
   desc="Number of earlier card payments with the same card whose amount is at most 100 in the 10 minutes before this event.")
_f("tr_max_60m", "max", ["TRANSFER"], "account_id", 60,
   desc="Largest amount among earlier transfers from the same account in the 60 minutes before this event.")

# Facts a response may echo (PS §8.2): defined features and built-ins, never event.*.
ECHOABLE = frozenset(FEATURES) | frozenset(BUILTINS)
KNOWN_FACTS = ECHOABLE | EVENT_PATHS
