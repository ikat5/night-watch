# Night Watch: Tickets

Build in ticket order. A ticket is **done** only when every "Done when" check passes against the running server or in pytest. The last ticket of each phase is that phase's gate. Full spec reasoning: `BUILD_PLAN.md` (v3). Spec refs: PS = Problem Statement, RL = Rule Language.

Conventions:
- `ACK` means the exact body `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
- `ERR(c)` means the body `{"error":"c"}`.
- `ACK` and `ERR(…)` are used in every ticket below.

---

## Phase 0: Setup

### NW-01 · Project scaffold
- **Phase:** P0 · **Depends:** – · **Spec:** PS §5, §12
- **Build:**
  - Create `app/__init__.py`, `tests/`, and `requirements.txt` pinning `fastapi`, `uvicorn`, `httpx`, `pytest`, `google-genai`.
  - Add `.env.example` with `LLM_PROVIDER`, `LLM_MODEL` and `LLM_API_KEY` set to placeholders, plus `PORT`.
  - Add a `Dockerfile` (python:3.12-slim) that runs `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`.
  - Add `pytest.ini` with a `live` marker.
- **Done when:**
  - `pip install -r requirements.txt` succeeds.
  - `pytest -q` runs (0 tests is fine).
  - `.env` is gitignored.

---

## Phase 1: API foundation

### NW-02 · GET /health
- **Phase:** P1 · **Depends:** NW-01 · **Spec:** PS §5, §12
- **Build:** `GET /health` returns 200 `{"status":"ok"}`. It touches no state.
- **Done when:** `curl -i localhost:8000/health` returns 200 with that exact body.

### NW-03 · POST /decide raw parsing and error envelope
- **Phase:** P1 · **Depends:** NW-02 · **Spec:** PS §5.1, §8.4
- **Build:**
  - Read the raw body and run `json.loads`. Do not use a pydantic model.
  - A non-object body, or a body that fails to parse, gets 400 `ERR(MALFORMED_JSON)`.
  - A body over 1 MB gets 400 `ERR(MALFORMED_JSON)`.
  - Ignore `Content-Type`.
  - A global exception handler turns any crash into a JSON 400, never a 500 or HTML.
  - Every response is `application/json`.
  - Logs carry `session_id`, `seq`, `type`, status and latency only. No payloads.
- **Done when:**
  - `xx`, an empty body, `[1]`, `"x"`, `5` and `null` each get 400 `ERR(MALFORMED_JSON)`.
  - `GET /nope` gets 404; `GET /decide` gets 405.
  - A forced exception returns JSON, not a 500.

### NW-04 · Scenario test runner v1
- **Phase:** P1 · **Depends:** NW-03 · **Spec:** PS §11
- **Build:**
  - `tests/runner.py` loads `tests/scenarios/*.json`. Each step has the shape `{id, phase, wave: seq|ooo|rush, block?, send, expect:{status, body}}`.
  - Comparison is structural:
    - key order is ignored; array order matters;
    - **types are strict**: `true ≠ 1`, checked recursively with `type(a) is type(b)`.
  - Only the fields listed in `expect` are checked. `explanation` is never checked.
  - Report one row per check (id, phase, expected, actual, PASS or FAIL, diff path), then `N/M passed`. Exit with a non-zero code on any failure.
  - Flags: `--url`, `--phase N`.
- **Done when:** `tests/scenarios/p01_foundation.json` holds the NW-02 and NW-03 checks, and `python tests/runner.py --phase 1` passes all of them.

### NW-05 · Night-file replay mode
- **Phase:** P1 · **Depends:** NW-04 · **Spec:** PS §14
- **Build:**
  - `--night FILE` reads the Night 0 format directly.
  - `seq` deliveries are sent one at a time and awaited.
  - Each `ooo` block is sent concurrently in file order, 50 ms apart.
  - `rush` deliveries are sent all at once.
  - The expected `status` and `body` come from the file.
- **Done when:** `python tests/runner.py --night tests/fixtures/night_0.json` runs and reports 7 rows. They are expected to fail until P7.
- **Gate P1:** NW-02…NW-05 are all green.

---

## Phase 2: Validation (7 marks)

### NW-06 · Envelope validation
- **Phase:** P2 · **Depends:** NW-03 · **Spec:** PS §7.2, §8.4
- **Build:**
  - Required fields:

    | Field | Type rule |
    |---|---|
    | `session_id` | str |
    | `seq` | int ≥ 1, checked with `type(x) is int` |
    | `type` | str |
    | `ts` | timestamp |
    | `received_at` | timestamp |

  - Absent or null gets `MISSING_FIELD`.
  - Wrong type, or `seq < 1`, gets `INVALID_FIELD`. A non-string `type` gets `INVALID_FIELD`.
  - Timestamps must match `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$` and be a real date-time. Otherwise `INVALID_FIELD`.
  - `received_at < ts` gets `INVALID_FIELD`.
- **Done when:**
  - Each missing envelope field gets `MISSING_FIELD`.
  - `seq` values true, 0, "1" and 1.5 get `INVALID_FIELD`.
  - `ts` values "2026-12-10 22:30:00", "…+05:00" and "2026-02-30T10:00:00+06:00" get `INVALID_FIELD`.
  - A `received_at` 1 s before `ts` gets `INVALID_FIELD`.

### NW-07 · UNKNOWN_TYPE and UNKNOWN_SESSION
- **Phase:** P2 · **Depends:** NW-06 · **Spec:** PS §7.3, §8.4
- **Build:**
  - The 15 valid types are:
    - session: SESSION_START, SESSION_END, RULES_UPDATE;
    - customer activity: LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD;
    - money out: TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY;
    - money in: SALARY_CREDIT, REMITTANCE_IN;
    - analyst: ANALYST_VERDICT.
  - Any other type gets `UNKNOWN_TYPE`.
  - Any type except SESSION_START, on a session that was never started, gets `UNKNOWN_SESSION`.
  - Reserve seq 1 for SESSION_START. A SESSION_START at any other seq gets `INVALID_FIELD`.
- **Done when:** `type:"FOO"` gets `UNKNOWN_TYPE`, and a LOGIN on session "NOPE" gets `UNKNOWN_SESSION`.

### NW-08 · Customer block validation
- **Phase:** P2 · **Depends:** NW-07 · **Spec:** PS §7.5
- **Build:**
  - Fields of `customer`:

    | Field | Rule |
    |---|---|
    | `id` | str |
    | `segment` | STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL |
    | `age_band` | 18-25, 26-35, 36-45, 46-59 or 60+ |
    | `account_age_days` | int ≥ 0 |
    | `last_active_days` | int ≥ 0 |
    | `avg_monthly_out` | int ≥ 0 (0 is allowed) |
    | `home_geo` | str |

  - A missing or null `customer` gets `MISSING_FIELD`. A non-object `customer` gets `INVALID_FIELD`.
- **Done when:**
  - Each field missing gets `MISSING_FIELD`.
  - `segment:"VIP"`, `age_band:"70+"`, `account_age_days:-1` and `avg_monthly_out:"0"` each get `INVALID_FIELD`.

### NW-09 · Per-type field validation (15 types)
- **Phase:** P2 · **Depends:** NW-08 · **Spec:** PS §7.3, §7.4, §7.6, §7.7
- **Build:**
  - Every customer event type also requires `customer`.
  - Required fields by type:

    | Type | Required fields |
    |---|---|
    | SESSION_START | `config`: `night_start`, `night_end` (timestamps), `hold_capacity_per_hour` (int ≥ 0), `gap_timeout_ms` (int ≥ 0), `accounts` (list of `{account_id: str, customer_id: str, balance: int ≥ 0}`), `rules` (an object; do not deep-validate it) |
    | RULES_UPDATE | `rules` (object) |
    | SESSION_END | none |
    | LOGIN | `device_id`, `geo`, `success` (bool) |
    | DEVICE_CHANGE | `old_device_id`, `new_device_id` |
    | PASSWORD_RESET | `device_id`, `method` (str) |
    | BENEFICIARY_ADD | `beneficiary{account_id, bank, name}` |
    | TRANSFER | `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty{account_id, bank, name, first_seen}` |
    | MFS_CASHOUT | `account_id`, `amount`, `agent_id`, `geo` |
    | CARD_TXN | `account_id`, `amount`, `card_id`, `merchant{id, category, country}`, `entry_mode` |
    | BILL_PAY | `account_id`, `amount`, `biller_category` |
    | SALARY_CREDIT | `account_id`, `amount`, `source` |
    | REMITTANCE_IN | `account_id`, `amount`, `source_country` |
    | ANALYST_VERDICT | `ref_seq` (int ≥ 1), `verdict` |

  - Value rules:
    - `amount` is an int > 0.
    - `rail` is NPSB, BEFTN, RTGS or INTERNAL. `entry_mode` is ONLINE or POS. `verdict` is FRAUD or LEGIT.
    - `memo` may be absent or null; otherwise it must be a str.
    - The `first_seen` **key** is required. Its value is null or a real `YYYY-MM-DD` date.
  - Ignore unknown fields at every level.
- **Done when:**
  - `amount` values 0, -100, "15000", 15000.5 and true get `INVALID_FIELD`.
  - `rail:"SWIFT"`, `success:"yes"`, `first_seen:"10-12-2026"` and `memo:5` get `INVALID_FIELD`.
  - A TRANSFER without the `first_seen` key gets `MISSING_FIELD`.
  - `memo` absent or null, `first_seen` null, and an extra unknown field are all accepted.

### NW-10 · Account validation
- **Phase:** P2 · **Depends:** NW-09 · **Spec:** PS §7.4, §8.4
- **Build:**
  - `account_id` not in `config.accounts` gets `UNKNOWN_ACCOUNT`.
  - An INTERNAL transfer whose `counterparty.account_id` is not in `config.accounts` gets `UNKNOWN_ACCOUNT`.
  - An `account_id` that belongs to a different `customer.id` gets `INVALID_FIELD`.
  - An INTERNAL transfer to its own account gets `INVALID_FIELD` (assumption A6).
- **Done when:**
  - A TRANSFER from A-999 gets `UNKNOWN_ACCOUNT`.
  - An INTERNAL transfer to A-999 gets `UNKNOWN_ACCOUNT`.
  - The mismatch and self-transfer cases get `INVALID_FIELD`.

### NW-11 · Validation fixtures and the no-state-change rule
- **Phase:** P2 · **Depends:** NW-10 · **Spec:** PS §8.4
- **Build:**
  - `tests/fixtures/valid/<type>.json`: one valid event for each of the 15 types.
  - `tests/scenarios/p02_validation.json`: every case from NW-06…NW-10.
  - A 400 is never stored, changes no state, and does not take the seq's turn.
- **Done when:**
  - All 15 valid fixtures get 200.
  - An invalid seq 3, then a valid seq 3: the valid one is processed normally.
- **Gate P2:** `python tests/runner.py --phase 2` passes everything.

---

## Phase 3: Sessions and isolation (6 marks)

### NW-12 · Session model and SESSION_START
- **Phase:** P3 · **Depends:** NW-11 · **Spec:** PS §2, §6, §7.7, RL §1.8
- **Build:**
  - Check and insert into the global `sessions` dict in a single event loop turn.
  - `Session` holds:
    - `config` and `ruleset`;
    - `accounts`, as `{id: {customer_id, available, frozen}}`;
    - `next_seq`, `stored`, `buffer`, `history`
    - `holds`, `hold_used`, `fraud_payees`.
  - SESSION_START loads opening balances, installs the ruleset and advances to seq 2. On compilation failure it uses the configured default and answers 422. On success it answers ACK.
- **Done when:**
  - SESSION_START gets `ACK`.
  - Two identical SESSION_STARTs sent at the same moment create exactly one session, and both get `ACK`.

### NW-13 · Non-money events and history
- **Phase:** P3 · **Depends:** NW-12 · **Spec:** PS §8.2, RL §1.6
- **Build:**
  - SESSION_END, LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD and ANALYST_VERDICT answer `ACK`. RULES_UPDATE answers `ACK` when compilation succeeds.
  - Their answers never carry `balance_after` or `facts`.
  - Every processed valid event is appended to `history`.
- **Done when:** Night 0 seqs 1–5 and 7 get `ACK`, byte for byte.

### NW-14 · Isolation tests
- **Phase:** P3 · **Depends:** NW-13 · **Spec:** PS §2, §6
- **Build:** `tests/scenarios/p03_sessions.json` creates S-001 and S-002, both with account `A-1` and different balances, and drives them in parallel.
- **Done when:** the two sessions never share history or accounts. Balances are checked in NW-22.
- **Gate P3:** `--phase 3` passes everything.

---

## Phase 4: Ordering and idempotency (Out-of-order 12, Idempotency 9)

### NW-15 · Stored replay and PAYLOAD_MISMATCH
- **Phase:** P4 · **Depends:** NW-14 · **Spec:** PS §6, §8.4
- **Build:**
  - `payload_key(event)` is canonical JSON (`sort_keys`, `ensure_ascii=False`) of the event **without `received_at`**.
  - Each answer is stored as `(payload_key, status, body_bytes)`.
  - When a seq is already stored:
    - same key → return the stored bytes, even if the rules have changed since;
    - different key → 409 `ERR(PAYLOAD_MISMATCH)`.
  - 400 and 409 answers are never stored.
- **Done when:**
  - A duplicate of seq 2 gets byte-identical output.
  - Seq 2 with only `received_at` changed gets the same stored output.
  - Seq 2 with a different `geo` gets 409 `PAYLOAD_MISMATCH`.

### NW-16 · Reorder buffer and drain
- **Phase:** P4 · **Depends:** NW-15 · **Spec:** PS §2.1, §6
- **Build:**
  - Put each new event in `buffer` with a shared response future and a cutoff timer. Start any compilation.
  - When the next sequence is ready, process the event, store its answer, advance `next_seq` and resolve the future in one event loop turn.
  - The HTTP handler awaits its Future.
- **Done when:** for seqs 1, 2, 4, 3, with seq 3 sent 50 ms after seq 4 and both concurrent, the processing log shows 3 before 4 and both get answers.

### NW-17 · Gap timer and STALE_SEQ
- **Phase:** P4 · **Depends:** NW-16 · **Spec:** PS §6.2, §8.4
- **Build:**
  - When `buffer` has an event and `next_seq` is missing, wait `config.gap_timeout_ms`.
  - When the timer expires, give up **every** missing seq below the lowest buffered seq, then drain.
  - An unstored seq below `next_seq` gets 409 `ERR(STALE_SEQ)`.
- **Done when:**
  - Seq 1, then seq 3: seq 3 is answered after about `gap_timeout_ms`. A late seq 2 then gets 409 `STALE_SEQ`.
  - Seq 1, then seq 7, with 2–6 lost: seq 7 is answered after about one timeout.

### NW-18 · 8-second guarantee
- **Phase:** P4 · **Depends:** NW-17 · **Spec:** PS §5.1, §12
- **Build:**
  - At 6.5 s from arrival, skip missing slots through the request's seq. Finish any pending compilation through that seq with 422 and drain the queue.
  - Resolve concurrent duplicate requests from the same stored result.
- **Done when:** repeated gaps and bursts of slow compiles still resolve within 8 s. Retries return identical answers and each money effect occurs once.

### NW-19 · Concurrent duplicates and buffered conflicts
- **Phase:** P4 · **Depends:** NW-18 · **Spec:** PS §6
- **Build:**
  - A seq that is already in `buffer`:
    - same key → await the same Future;
    - different key → 409 `PAYLOAD_MISMATCH`.
  - Write `tests/scenarios/p04_ordering.json`.
- **Done when:**
  - Five concurrent copies of one seq cause one state change and get 5 identical answers.
  - Two sessions with gaps at the same time do not block each other.
- **Gate P4:** `--phase 4` passes everything.

---

## Phase 5: Ledger core (Ledger 10, Concurrency 12)

### NW-20 · Account ledger primitives
- **Phase:** P5 · **Depends:** NW-19 · **Spec:** PS §10.1
- **Build:**
  - Operations on `available`: `credit`, `debit`, `reserve(seq)`, `release(seq)`, `capture(seq)`.
  - Each open hold records `{account, amount, open, internal_to}`.
  - Use Python ints everywhere.
- **Done when:** unit tests confirm available = opening − debits − open holds + credits.

### NW-21 · Pipeline steps 1, 2, 3, 7 and response builder
- **Phase:** P5 · **Depends:** NW-20 · **Spec:** PS §8.1, §8.2, §10.1, §10.2
- **Build:**
  - Money-in is SALARY_CREDIT and REMITTANCE_IN. Money-out is TRANSFER, MFS_CASHOUT, CARD_TXN and BILL_PAY.
  - Pipeline steps:

    | Step | When | Result |
    |---|---|---|
    | 1 | Money-in | Credit the account, even if frozen. Answer `APPROVE ["NONE"] [] []` with `balance_after` and `explanation`. No rules, no facts |
    | 2 | Account is frozen | `DECLINE ["ACCOUNT_FROZEN"]`, `matched_rules []`, `actions []`, `balance_after`, no facts |
    | 3 | `available < amount` (equal passes) | `DECLINE ["INSUFFICIENT_FUNDS"]`, same shape as step 2 |
    | 4 | Rule engine | Stubbed: returns `ruleset.default` |
    | 7 | Apply the money effect | APPROVE debits, HOLD reserves, DECLINE changes nothing. `balance_after` is the available balance afterwards. `explanation` is always set |

- **Done when:** starting from 80000:

  | Event | Result | `balance_after` |
  |---|---|---|
  | TRANSFER 15000 | APPROVE | 65000 |
  | SALARY_CREDIT 5000 | APPROVE | 70000 |
  | REMITTANCE_IN 1000 | APPROVE | 71000 |
  | TRANSFER 999999 | INSUFFICIENT_FUNDS, no facts | 71000 |
  | TRANSFER of exactly the available amount | APPROVE | 0 |

  With a HOLD default, the amount is reserved.

### NW-22 · Rush determinism and isolated balances
- **Phase:** P5 · **Depends:** NW-21 · **Spec:** PS §3, §6.2, §12
- **Build:** `tests/scenarios/p05_ledger.json` sends a rush of 30 concurrent TRANSFER 10000 events (seqs 2–31) against a balance of 80000.
- **Done when:**
  - Seqs 2–9 get APPROVE; the other 22 get INSUFFICIENT_FUNDS; the final balance is 0.
  - The result is identical over 10 runs.
  - The S-001 and S-002 balances stay independent.
- **Gate P5:** `--phase 5` passes everything.

---

## Phase 6: Rule evaluator (Rule engine 14)

### NW-23 · Operators and condition tree
- **Phase:** P6 · **Depends:** NW-22 · **Spec:** RL §1.3, §1.4
- **Build:**
  - **For every operator except `is_missing`, a missing fact, a null fact or a fact of the wrong type gives false. This includes `neq` and `not_in`.**
  - Operator rules:

    | Operator | True when |
    |---|---|
    | `eq` / `neq` | `type(f) is type(v)` and the values are equal / not equal |
    | `gt`, `gte`, `lt`, `lte` | Both sides are int (not bool) and the comparison holds |
    | `in` / `not_in` | `v` is a list, and some / no element of the same type equals `f`. With `[]`: `in` is false, `not_in` is true |
    | `contains_any` | `f` is a str and some str element `e` satisfies `NFC(e).lower() in NFC(f).lower()`. `[]` is false. `""` matches any present string |
    | `is_missing` | The fact is missing or null |

  - Condition tree: `all []` is true; `any []` is false; `not` inverts its child. Nothing ever raises.
- **Done when:** `tests/unit/test_operators.py` holds a truth table of each operator × {match, no match, missing, null, wrong type}, and also checks:
  - `is_new eq 1` is false when `is_new` is true;
  - `not(neq …)` on a missing fact is true;
  - values above 2^53 compare correctly.

### NW-24 · Rule ordering, stop and combine()
- **Phase:** P6 · **Depends:** NW-23 · **Spec:** RL §1.2, PS §8.2, §10.2
- **Build:**
  - Skip `enabled:false` rules entirely.
  - Sort by `(priority, id)`, with ids in code-point order.
  - A rule that matches appends its id. A `stop` rule that matches ends evaluation.
  - `combine()` (assumption A1):
    - decision: the most severe of DECLINE > HOLD > APPROVE;
    - reasons: in evaluation order, de-duplicated, with `NONE` dropped when another code is present;
    - no match: `default.decision` and `[default.reason]`.
  - Return the decision, reasons, `matched_rules` and the freeze candidates.
- **Done when:**
  - With equal priority, R-A runs before R-B.
  - A non-matching stop rule is ignored.
  - A disabled rule never matches.
  - When nothing matches, a HOLD or DECLINE default is used.

### NW-25 · facts echo and explanation
- **Phase:** P6 · **Depends:** NW-24 · **Spec:** PS §8.2
- **Build:**
  - `facts` lists every **defined** `f.*` and built-in keyword read by any enabled rule of the live ruleset, including rules after a stop. Missing values are `null`.
  - Never echo `event.*` or `UNDEFINED:*`.
  - Engine reached but no rule enabled → `{}`. Engine not reached → omit `facts`.
  - Explanation format: `"<DEC> by <ids> (<reasons>); facts: k=v, …."`
- **Done when:**
  - A rule after a stop still contributes its facts.
  - A disabled rule's facts are absent.
  - `event.amount` is never echoed.

### NW-26 · Compiled-rule fixtures and the live ruleset per seq
- **Phase:** P6 · **Depends:** NW-25 · **Spec:** RL §1, §1.7 example
- **Build:**
  - `fixtures/compiled.json` maps rule text to compiled rule. Seed it with the R-1 and R-2 texts of Night 0, using the RL p.8 gold.
  - SESSION_START and RULES_UPDATE compile through this lookup. The LLM replaces it in P10.
  - RULES_UPDATE replaces the whole ruleset. History is kept.
  - The live ruleset for an event is the latest one before it in seq order.
- **Done when:** after Night 0 seq 5, the session's ruleset holds the 2 compiled R-2 rules.
- **Gate P6:** all unit tests are green and `--phase 6` passes everything.

---

## Phase 7: Features and facts (Facts 18)

### NW-27 · History query helpers
- **Phase:** P7 · **Depends:** NW-26 · **Spec:** RL §1.6
- **Build:**
  - `window(hist, t, W)` returns the events with `t-W ≤ ts ≤ t`.
  - `same_key(cur, past, path)`: if the current event has no value at the key, the feature is **null**. A past event with no value at the key never counts.
  - `minutes_since(t, t0)` is `floor(seconds / 60)`.
  - `distinct` compares `(type(v), v)`.
  - Sums skip events that have no `amount`.
  - `ts` is parsed as an aware datetime in +06:00.
- **Done when:** unit tests show an event exactly at `t-W` counts, an event 1 s before it does not, and a null key gives null.

### NW-28 · event.* whitelist resolver
- **Phase:** P7 · **Depends:** NW-27 · **Spec:** RL §1.5.1, §2
- **Build:**
  - Only these 36 paths resolve; any other path is missing:
    - basics: `type`, `amount`, `account_id`, `geo`, `device_id`, `rail`, `memo`, `agent_id`, `card_id`, `entry_mode`, `biller_category`, `source`, `source_country`, `success`, `old_device_id`, `new_device_id`, `method`, `ref_seq`, `verdict`;
    - `customer.{id, segment, age_band, account_age_days, last_active_days, avg_monthly_out, home_geo}`;
    - `counterparty.{account_id, bank, name, first_seen}`;
    - `merchant.{id, category, country}`;
    - `beneficiary.{account_id, bank, name}`.
  - An absent path, or a null value, is missing. `""` is present.
- **Done when:**
  - `event.memo` is missing when absent and present when `""`.
  - `event.session_id` and `event.counterparty` are missing.

### NW-29 · Built-in facts
- **Phase:** P7 · **Depends:** NW-28 · **Spec:** RL §1.5.2
- **Build:**

  | Fact | Value | Applies to |
  |---|---|---|
  | `account.balance` | Available balance before the event | Money-out |
  | `txn.hour` | Hour of `ts`, 0–23 | Money-out |
  | `txn.geo_is_home` | `geo == customer.home_geo` | Money-out events that have `geo`. Missing on CARD_TXN and BILL_PAY |
  | `txn.amount_pct_of_monthly_avg` | `amount*100 // max(1, avg_monthly_out)` | Money-out |
  | `counterparty.is_new` | `first_seen is None` | TRANSFER only |
  | `counterparty.first_seen_days` | `(ts date − first_seen).days`; missing if `first_seen` is null | TRANSFER only |
  | `counterparty.confirmed_fraud` | Payee is in `fraud_payees` (always a bool) | TRANSFER only |
  | `counterparty.mins_since_beneficiary_add` | Minutes since the latest BENEFICIARY_ADD of the same customer whose `beneficiary.account_id == counterparty.account_id`; missing if none | TRANSFER only |

- **Done when:** a unit test covers every fact, including each "missing" case.

### NW-30 · Account-key features
- **Phase:** P7 · **Depends:** NW-27 · **Spec:** RL §2 Features
- **Build:** ✚ means the current event also counts.

  | Feature | Counts / returns | Empty |
  |---|---|---|
  | `f.bills_20m` | Count of BILL_PAY | 0 |
  | `f.cashouts_10m` | Count of MFS_CASHOUT | 0 |
  | `f.cash_max_45m` | Max MFS_CASHOUT amount | null |
  | `f.out_cnt_60m`, `f.out_count_{10,15,20,25,30}m` | Count of TRANSFER, MFS_CASHOUT, CARD_TXN and BILL_PAY | 0 |
  | `f.out_sum_{15,30,60,90}m` | Sum of the same 4 types | 0 |
  | `f.out_sum_30m_inc` ✚ | Sum of the same 4 types | 0 |
  | `f.out_new_sum_90m` | Sum of TRANSFERs whose `counterparty.first_seen` is missing or null | 0 |
  | `f.tr_max_60m` | Max TRANSFER amount | null |
  | `f.agents_90m` ✚ | Distinct `agent_id` over MFS_CASHOUT | 0 |
  | `f.last_memo` | Memo of the **latest** TRANSFER; null if there is none or it has no memo | null |
  | `f.last_out_memo` | Memo of the latest TRANSFER or MFS_CASHOUT, same rule | null |
  | `f.mins_since_out` | Minutes since the latest of the 4 money-out types | null |

- **Done when:**
  - Each feature has tests for: none, one, many, wrong account, window edge, current counted or not.
  - `last_memo` is null when the latest transfer has no memo, even if an older one does.
  - `last_memo` is `""` when the latest memo is empty.

### NW-31 · Customer-key features
- **Phase:** P7 · **Depends:** NW-27 · **Spec:** RL §2 Features
- **Build:**

  | Feature | Counts / returns | Empty |
  |---|---|---|
  | `f.cash_count_60m` | Count of MFS_CASHOUT | 0 |
  | `f.cust_amt_60m` | Sum over TRANSFER and LOGIN. LOGIN has no amount, so it is skipped | 0 |
  | `f.failed_25m`, `f.failed_logins_{20,30,45,60}m` | Count of LOGIN with `success == false` | 0 |
  | `f.devices_60m` | Distinct `device_id` over LOGIN | 0 |
  | `f.mins_since_fail` | Minutes since the latest LOGIN with `success` **false**. Filter first, then take the latest | null |
  | `f.mins_since_login` | Same, with `success` **true** | null |
  | `f.mins_since_device_change`, `_reset`, `_sim_swap` | Minutes since the latest DEVICE_CHANGE, PASSWORD_RESET or SIM_SWAP | null |
  | `f.new_device` | `new_device_id` of the latest DEVICE_CHANGE | null |
  | `f.last_reset_method` | `method` of the latest PASSWORD_RESET | null |

- **Done when:** all tests pass. On Night 0 seq 6, `f.failed_logins_45m` = 2 and `f.mins_since_sim_swap` = 15.

### NW-32 · Card-key features
- **Phase:** P7 · **Depends:** NW-27 · **Spec:** RL §2 Features
- **Build:**

  | Feature | Counts / returns | Empty |
  |---|---|---|
  | `f.card_30m`, `f.card_cnt_5m`, `f.card_count_10m`, `f.card_txn_15m` | Count of CARD_TXN | 0 |
  | `f.card_max_30m` | Max CARD_TXN amount | null |
  | `f.card_max_120m` ✚ | Max CARD_TXN amount | null |
  | `f.small_card_10m` | Count of CARD_TXN with amount ≤ 100 | 0 |

  - On a non-card event, every card feature is **null**.
- **Done when:** all tests pass, including null on a TRANSFER.

### NW-33 · Device-key features
- **Phase:** P7 · **Depends:** NW-27 · **Spec:** RL §2 Features
- **Build:**

  | Feature | Counts / returns | Empty |
  |---|---|---|
  | `f.dev_big_60m` | Count of TRANSFER or MFS_CASHOUT with amount ≥ 10000. MFS_CASHOUT has no `device_id`, so it never counts | 0 |
  | `f.dev_fail_30m` | Count of LOGIN with `success == false` | 0 |
  | `f.dev_people_60m` | Distinct `customer.id` over LOGIN and TRANSFER | 0 |

  - On an event without `device_id` (MFS_CASHOUT, CARD_TXN, BILL_PAY), each feature is **null**.
- **Done when:** all tests pass, including null on a CARD_TXN.

### NW-34 · Payee-key features
- **Phase:** P7 · **Depends:** NW-27 · **Spec:** RL §2 Features
- **Build:**

  | Feature | Counts | Current event counts? |
  |---|---|---|
  | `f.cp_senders_30m` | Distinct sender `account_id` over TRANSFERs to the same `counterparty.account_id` | Yes |
  | `f.senders_15m` | Same, 15-minute window | Yes |
  | `f.senders_to_cp_60m` | Same, 60-minute window | Yes |
  | `f.payers_60m` | Same, 60-minute window | **No** |

  - On a non-transfer event, all four are null.
- **Done when:** all tests pass, and `senders_to_cp_60m − payers_60m` is 1 when the current sender is new to that payee.

### NW-35 · Night 0 gate and feature suite
- **Phase:** P7 · **Depends:** NW-28…NW-34 · **Spec:** PS §14
- **Build:**
  - Wire the features and built-in facts into rule evaluation.
  - Undefined names (for example `f.out_count_12m`) are missing.
- **Done when:**
  - `python tests/runner.py --night tests/fixtures/night_0.json` passes **7/7**.
  - Seq 6 answers `HOLD ["ACCOUNT_TAKEOVER"] ["R-ATO-03"] [] 65000` with facts `{"f.mins_since_sim_swap":15,"counterparty.is_new":true,"f.out_count_10m":0,"f.failed_logins_45m":2}`.
  - Every feature still reads correctly after a RULES_UPDATE.
- **Gate P7:** Night 0 passes 7/7 and every feature test is green.

---

## Phase 8: HOLD capacity and FREEZE

### NW-36 · HOLD capacity (step 5)
- **Phase:** P8 · **Depends:** NW-35 · **Spec:** PS §10.2 step 5, §10.3
- **Build:**
  - Track `hold_used[(date, hour of ts)]`.
  - When the decision is HOLD and `hold_used >= hold_capacity_per_hour`, the answer becomes `APPROVE ["HOLD_CAPACITY_EXCEEDED"]` and the amount is debited. `matched_rules` stays unchanged.
  - Only a final HOLD increments the counter. It never goes down.
  - With capacity 0, every HOLD becomes APPROVE.
- **Done when:** with capacity 1:
  - the first HOLD at 23:xx stays HOLD;
  - the second gets `HOLD_CAPACITY_EXCEEDED` and keeps its `matched_rules`;
  - the third is still exceeded;
  - a HOLD at 00:05 stays HOLD.

### NW-37 · FREEZE (step 6)
- **Phase:** P8 · **Depends:** NW-36 · **Spec:** PS §10.2 step 6, §10.5
- **Build:**
  - When the final decision is DECLINE and **any matched DECLINE rule** has `freeze:true`, set `actions=[{"type":"FREEZE","account_id":…}]` and freeze the account for the rest of the night.
  - A DECLINE that comes from the default freezes nothing.
- **Done when:**
  - The freeze rule produces the FREEZE action.
  - The next TRANSFER gets `DECLINE ["ACCOUNT_FROZEN"]`.
  - A SALARY_CREDIT to the frozen account still credits it.
  - A DECLINE from the default has `actions:[]`.
- **Gate P8:** `tests/scenarios/p08_pipeline.json` passes everything.

---

## Phase 9: Verdicts and INTERNAL (Consequences 12)

### NW-38 · INTERNAL transfer credit
- **Phase:** P9 · **Depends:** NW-37 · **Spec:** PS §10.1
- **Build:**
  - APPROVE, including an APPROVE converted by capacity, credits the receiving `A-` account **immediately**, even if that account is frozen.
  - HOLD records `internal_to` on the hold.
  - DECLINE does nothing.
- **Done when:**
  - INTERNAL A-1 → A-2 approved: A-2's next event shows the credit.
  - INTERNAL held: A-2 is not credited.

### NW-39 · ANALYST_VERDICT money effects
- **Phase:** P9 · **Depends:** NW-38 · **Spec:** PS §10.4
- **Build:**
  - The verdict always answers `ACK`.
  - If the stored **final** decision of `ref_seq` was HOLD and the hold is still open:
    - FRAUD releases the hold.
    - LEGIT captures it, and credits the receiver if it was INTERNAL.
    - Either way the hold is closed.
  - Every other case changes nothing: not a HOLD, already resolved, never processed, given up, a future seq, or not a money event.
- **Done when:**
  - HOLD 15000, then FRAUD: the next event sees 80000.
  - HOLD, then LEGIT: the balance stays 65000.
  - A repeated verdict changes nothing.
  - A verdict on APPROVE, DECLINE, a capacity-converted APPROVE, a missing, given-up or future seq, or a LOGIN changes nothing.
  - INTERNAL held, then LEGIT: A-2 is credited. Then FRAUD instead: A-2 is unchanged.

### NW-40 · Confirmed-fraud payee propagation
- **Phase:** P9 · **Depends:** NW-39 · **Spec:** PS §10.4, RL §1.5.2
- **Build:**
  - A FRAUD verdict on a TRANSFER in history adds its `counterparty.account_id` to `fraud_payees`, **whatever the transfer's decision was**.
  - A repeated verdict changes nothing more.
- **Done when:**
  - FRAUD on an approved transfer to X-771: the next transfer to X-771 has `counterparty.confirmed_fraud:true`.
  - Transfers to other payees still have `false`.
- **Gate P9:** `tests/scenarios/p09_verdicts.json` passes everything.

---

## Phase 10: LLM rule compiler (Rule engine 14; drives Facts 18)

### NW-41 · Keyword table and prompt builder
- **Phase:** P10 · **Depends:** NW-40 · **Spec:** RL §1.1–1.7, §2
- **Build:**
  - `app/keywords.py` is the single source of truth for event types, the 36 `event.*` paths, the 8 built-in facts, every feature (key, window, whether the current event counts) and the outcome words.
  - The prompt contains:
    1. The grammar and operator semantics.
    2. The full keyword table.
    3. The **near-twin** list:
       - `failed_25m` / `failed_logins_{N}m` / `dev_fail_30m`;
       - `out_cnt_60m` / `out_count_{N}m`;
       - `out_sum_30m` / `out_sum_30m_inc`;
       - `senders_to_cp_60m` (current counts) / `payers_60m` (it does not);
       - `cp_senders_30m` / `senders_15m`;
       - `card_max_30m` / `card_max_120m`;
       - `card_30m` / `card_cnt_5m` / `card_count_10m` / `card_txn_15m` / `small_card_10m`;
       - `cash_count_60m` (customer) / `cashouts_10m` (account);
       - `last_memo` / `last_out_memo`;
       - `mins_since_fail` / `mins_since_login`.
    4. Every §1.7 convention:
       - boundary words;
       - `neq`, `not`, and `is_missing` (value `null`);
       - `in` and `not_in`, including one-element lists;
       - `contains_any`;
       - empty lists and groups, said with their result;
       - typed values ("the number 1", "the string "7000"");
       - plain-word enums ("sent by RTGS", "elderly", "aged 60 or more" → `60+`);
       - quoted strings exactly as written, including Bangla;
       - grouping words;
       - outcome, reason, freeze and stop words.
    5. The phrase-to-meaning rule: "a transfer to a payee they have never paid before" compiles to only `counterparty.is_new eq true`.
    6. The Street Tip: translate literally and add nothing.
    7. Undefined concepts compile to `UNDEFINED:<words>`.
    8. The Night 0 texts with their gold output as examples.
- **Done when:** the prompt is built only from `keywords.py`, and a snapshot test confirms every keyword appears in it.

### NW-42 · LLM client
- **Phase:** P10 · **Depends:** NW-41 · **Spec:** RL §1.8, PS §12
- **Build:**
  - Use an async OpenAI-compatible client, temperature 0 and JSON responses.
  - Compile uncached texts in parallel as soon as the event arrives.
  - Concurrent requests for the same text share one in-flight task.
  - Budget 5 s per ruleset, with up to three calls per text including hedges and retries. The request cutoff may end that budget early.
  - Provider, model and key come from env vars.
- **Done when:**
  - A live call compiles the Night 0 R-2 texts to the gold output.
  - 5 concurrent SESSION_STARTs with new texts get no 429 failures.

### NW-43 · Compiled-rule validator
- **Phase:** P10 · **Depends:** NW-42 · **Spec:** RL §1.1–1.4, §1.7
- **Build:**
  - Structure:
    - only the 10 operators plus `all`, `any` and `not`;
    - every leaf has `fact`, `op` and `value`;
    - depth at most 8;
    - `then.decision` and `then.reason` are valid enums (`reason` is one of the 5 families or NONE);
    - `freeze` is forced false unless the decision is DECLINE;
    - `stop` is a bool.
  - Types:
    - values for `gt`, `gte`, `lt`, `lte` are ints;
    - values for `in`, `not_in`, `contains_any` are lists;
    - a whole-number float becomes an int; any other float is rejected.
  - Facts: any fact not in `keywords.py` becomes `UNDEFINED:`.
  - Require whole signed numbers in the text, exact quoted values or phrases naming enums for the field. The window N of a `_<N>m` feature must also appear as a whole number.
- **Done when:** unit tests show every class of bad output being rejected or repaired.

### NW-44 · Compile cache and failure policy
- **Phase:** P10 · **Depends:** NW-43 · **Spec:** RL §1.8, PS §2, §8.4
- **Build:**
  - Cache validated translations by exact rule text and seed the cache from `fixtures/compiled.json`.
  - Return `ACK` when every enabled rule compiles.
  - If any enabled rule fails to compile, consume the event's seq and store the 422 `COMPILATION_FAILED` response for duplicates.
  - A failed RULES_UPDATE keeps the previous ruleset. A failed SESSION_START uses its configured default with no active rules.
- **Done when:**
  - A repeated ruleset is a cache hit in under 50 ms.
  - With the LLM forced down:
    - SESSION_START gets 422, and later money events use the default.
    - RULES_UPDATE gets 422, and the old rules stay live.

### NW-45 · Compiler goldens
- **Phase:** P10 · **Depends:** NW-44 · **Spec:** RL §1.7
- **Build:** `tests/test_live_compile.py` runs the live paraphrase tests against their expected JSON. Together they cover:
  - outcome first vs last;
  - one sentence vs two;
  - every boundary phrase;
  - `neq`, and `not` over a group;
  - `is_missing`;
  - `is none of these: "BD"`;
  - the number vs the string;
  - `in []` and `all []`;
  - Bangla `contains_any`;
  - rail, segment and age-band enums;
  - 5-level nesting;
  - every near-twin pair;
  - an undefined risk score, and `f.out_count_12m` wording;
  - freeze with stop, hold with continue, and approve with no fraud reason;
  - a rule whose reason looks wrong.
- **Done when:**
  - At least 95% of the goldens pass.
  - With an empty cache and the live LLM, Night 0 still passes 7/7.
  - Compile p95 is under 5 s.
- **Gate P10:** everything above holds.

---

## Phase 11: Security and reliability

### NW-46 · Hardening sweep
- **Phase:** P11 · **Depends:** NW-45 · **Spec:** PS §5.1, §7.4
- **Build:**
  - Fuzz with 1000 random bodies.
  - Confirm there is no `eval`, `exec` or templating of request text.
  - Secrets live only in env, are never logged, and have a provider spend cap.
  - Pin dependencies with `pip freeze`.
  - **No auth and no rate limit.**
- **Done when:**
  - Every fuzz body gets 400 with a JSON body, never 500.
  - `git grep -nE 'AIza|sk-|LLM_API_KEY=.+'` finds nothing.

### NW-47 · Session cleanup
- **Phase:** P11 · **Depends:** NW-46 · **Spec:** PS §6
- **Build:**
  - 10 min after SESSION_END, free the session's buffer and timers.
  - Keep `stored` and the accounts, so late duplicates still replay.
- **Done when:** a duplicate sent after cleanup still returns the stored bytes.

### NW-48 · Load test
- **Phase:** P11 · **Depends:** NW-47 · **Spec:** PS §6, §12
- **Build:** `tests/load.py` runs 5 concurrent sessions, each with a 30-request rush, an out-of-order wave and duplicates.
- **Done when:**
  - Every answer arrives in under 8 s.
  - The results are identical over 10 runs.
  - No session leaks into another.

### NW-49 · (Optional) SQLite persistence
- **Phase:** P11 · **Depends:** NW-48 · **Spec:** PS §5.1, §12
- **Build:**
  - Append each processed event, its response bytes and any applied compiled ruleset to SQLite in WAL mode.
  - At boot, replay the recorded outcomes to rebuild the state.
  - This needs a persistent volume.
- **Done when:** after a kill and restart mid-night, balances, holds, freezes, duplicates and `next_seq` are all intact.
- **Gate P11:** NW-46…NW-48 are green. NW-49 only if time allows.

---

## Phase 12: Integration, deploy and submit

### NW-50 · Synthetic integration nights
- **Phase:** P12 · **Depends:** NW-48 · **Spec:** all
- **Build:** `tests/scenarios/p12_*.json`, covering:
  - several sessions at once, and several accounts in one session;
  - concurrent withdrawals;
  - duplicates and conflicting duplicates;
  - missing events and late copies;
  - several rules matching;
  - rule updates, and a failed compile;
  - capacity exceeded;
  - freeze;
  - FRAUD and LEGIT verdicts;
  - INTERNAL transfers;
  - a frozen account receiving money;
  - insufficient funds;
  - a feature read after a rule update.
- **Done when:** `--phase 12` passes everything locally.

### NW-51 · Deploy
- **Phase:** P12 · **Depends:** NW-50 · **Spec:** PS §5, §12
- **Build:**
  - Deploy to Railway, Fly or a VPS, with HTTPS and one worker.
  - No sleep and no scale-to-zero. Restart policy "always".
  - Set the env vars.
- **Done when:** the public `/health` gets 200 within 90 s of a cold start.

### NW-52 · Public verification
- **Phase:** P12 · **Depends:** NW-51 · **Spec:** PS §11, §12
- **Build:** run Night 0, the p12 scenarios and the load test against the public URL.
- **Done when:**
  - Night 0 passes 7/7.
  - All scenarios pass.
  - Every request finishes in under 8 s.

### NW-53 · Submission
- **Phase:** P12 · **Depends:** NW-52 · **Spec:** PS §4, §13, PS p.4
- **Build:**
  - Read the **Participant Guidelines** PDF and check each rule in it.
  - Make the repo public, or add the organizers' GitHub account.
  - Record the explanation video.
  - Submit the form with the base URL, the repo and the video **before 10:00 PM**.
- **Done when:**
  - The form is submitted.
  - From 10:00 PM: **no commits and no redeploys**.
  - The service stays up until 12 Dec, 10:00 PM.

---

## Ticket → marks map
| Dimension | Marks | Tickets |
|---|---|---|
| Facts & features | 18 | NW-27…NW-35, NW-41…NW-45 |
| Rule engine | 14 | NW-23…NW-26, NW-41…NW-45 |
| Concurrency | 12 | NW-16, NW-19, NW-22, NW-48 |
| Out-of-order | 12 | NW-16…NW-18 |
| Consequences | 12 | NW-36…NW-40, NW-45 |
| Ledger | 10 | NW-20…NW-22, NW-36…NW-39 |
| Idempotency | 9 | NW-15, NW-19, NW-47 |
| Validation | 7 | NW-06…NW-11 |
| Isolation | 6 | NW-12, NW-14, NW-22, NW-48 |
