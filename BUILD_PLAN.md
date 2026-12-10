# Night Watch: Incremental Master Build Plan (v3, audited)

RUET CSE Fest 2K27, Byte City AI Hackathon, Mission 01.

**Sources**
- `Night_Watch_Problem_Statement.pdf` (PS)
- `Night_Watch_Rule_Language.pdf` (RL)
- `Night_Watch_Night_0.json`

**How to use this plan.** Build one phase at a time. Do not move on until that phase's gate is green. Appendix A maps every clause of both PDFs to the phase that implements it. Tick it off during the build.

> **Missing document.** PS p.4 says: "Rules of conduct and the submission form are in the companion document **Night Watch Participant Guidelines**. Read both before you start."
>
> That PDF is **not** in this folder and has not been read. Get it and check it for restrictions before submitting. It may cover AI/API use, hosting, repo rules or the video.

---

## 0. Plan comparison (v2 merge) and v3 audit fixes

### v2 merge decisions

| Topic | v2/v3 decision | Why |
|---|---|---|
| Phases | B's 12 phases, each with a gate | Verify step by step |
| Language | Python 3.12 + FastAPI | Unbounded ints (RL §1.4: numbers "may exceed 32 bits") |
| Compiler | LLM + strict validator + cache + fixtures | Team choice. Hidden nights use new wording (RL §1.7) |
| 422 | Cache `COMPILATION_FAILED` and consume the seq if any enabled rule fails | RL §1.8 and PS §8.4 |
| Persistence | In memory. SQLite append log optional | Restart safety without Postgres |
| Rate limiting | None | The grader bursts about 30 requests (PS §12) |
| Duplicate compare | Ignore `received_at` | PS §7.2: it varies, and no step uses it |
| bool vs int | Strict everywhere | RL §1.4, and Python treats `True == 1` |

### v3 audit fixes (what changed after the line-by-line check)

1. **Gap timer could break 8 s.** With one 1.5 s wait per missing seq, 5 consecutive lost seqs take 7.5 s.
   - Fix: on expiry, give up **every** missing seq below the lowest buffered seq.
   - After 6.5 s from arrival, skip remaining gaps through that request’s seq and finish any unfinished earlier compilation with 422.
   - (P4)
2. **The handler timeout could return before ledger processing.** The scheduler drains through the response cutoff and resolves each request from its stored result. (P4)
3. **Concurrent SESSION_START race.** Session creation checks and inserts within one event loop turn. (P3)
4. **LLM rate limits.** Several nights start at once, and free tiers allow few requests per minute. The compiler uses an async client and shares in-flight compiles for the same text. Uncached texts compile in parallel within the ruleset budget, with retries and hedges inside that budget. (P10)
5. **The compiler lacked these guards (P10):**
   - a near-twin keyword list;
   - value grounding (every number and quoted string in the output must appear in the text);
   - the RL Street Tip ("enforce the text exactly, even when it looks like a mistake");
   - the Night 0 lesson that "a transfer to a payee they have never paid before" is **one** keyword (`counterparty.is_new`), not `event.type eq TRANSFER` plus `is_new`.
6. **The `event.*` whitelist was not listed.** It is now explicit, with 36 paths. (§4)
7. **"Latest" features differ.** Two kinds behave differently:
   - `mins_since_fail` and `mins_since_login`: **filter first** (by `success`), then take the latest event.
   - `last_memo`, `last_out_memo`, `last_reset_method`, `new_device`: take the **latest event first**; if it lacks the field, the result is null.
   - (P7)
8. **Missing-key cases are now explicit (P7):**
   - MFS_CASHOUT, CARD_TXN and BILL_PAY have no `device_id`, so the `f.dev_*` features are null on them.
   - CARD_TXN and BILL_PAY have no `geo`, so `txn.geo_is_home` is missing on them.
   - `memo: ""` counts as present.
9. **Response details (P5/P6):**
   - Money-in also gets `balance_after` and `explanation`.
   - When the engine is reached with no enabled rules, `facts` is `{}`.
   - A non-money event never gets `balance_after`.
10. **A verdict acts only on a stored *final* HOLD.** A HOLD that capacity turned into APPROVE has no effect. (P9)
11. **Validation additions (P2):**
    - a non-string `type` gives INVALID_FIELD;
    - a non-string `memo` gives INVALID_FIELD;
    - non-negative ints in the customer block and config;
    - an INTERNAL transfer to its own account gives INVALID_FIELD (assumption);
    - the request `Content-Type` is ignored.
12. **An unstored seq below `next_seq`** gets 409 STALE_SEQ. (P4)
13. **400 and 409 answers are never stored.** A resend is validated again. (P4)
14. **The compile cache is written to disk,** so the same text compiles the same way after a restart. (P10/P11)
15. **The PS §4 deadline:** no redeploys **and no commits** after 10:00 PM. (P12)
16. **Uptime:** set the host restart policy to "always". Health answers within 90 s. (P12)

---

## 1. Ground rules (apply in every phase)

1. Enforce the published rules **exactly**. Add no fraud checks, risk scores or thresholds of your own (RL Street Tip; PS §11.1: "Declining everything scores 0").
2. **Be deterministic.** The same night must always give the same responses (PS §2). Cache compiles, use temperature 0, and use no randomness and no wall clock in decisions. Only `ts` drives time-based logic; `received_at` and the server clock never do.
3. Run one process and one uvicorn worker. All night state lives in memory.
4. **Isolate sessions.** Nothing carries over between `session_id`s (PS §2, §6). The only global object is the compile cache, a pure function of the text.
5. Prepare rule translations asynchronously and apply each session's events in seq order without yielding during a state change. Different sessions can compile concurrently.
6. Every `/decide` call is answered in under 8 s, including held-back events and compiling (PS §12).
7. Memo, names, merchant and biller text are untrusted **data** (PS §7.4). Never execute them, never send them to the LLM, never log them.
8. Never hardcode Night 0 answers (PS §14).

---

## 2. Layout

```
app/main.py       /health, /decide, raw parse, error envelope, 404/405, never 500
app/validate.py   400 codes
app/session.py    state, creation lock, idempotency, reorder buffer, gap timer, drain
app/ledger.py     money in/out, holds, freeze, capacity, verdicts, INTERNAL
app/rules.py      operators, ordering, combine(), facts echo, explanation
app/features.py   event.* whitelist, 8 built-ins, every f.* keyword
app/compiler.py   LLM compile (one call per ruleset), validator, cache (+ disk), fixtures
app/persist.py    (optional) SQLite append log + boot replay
fixtures/compiled.json   rule text -> compiled rule (Night 0 gold + test texts)
tests/runner.py          scenario runner + report; reads Night 0 format
tests/scenarios/pNN_*.json, tests/unit/test_*.py, tests/fixtures/night_0.json
requirements.txt (pinned), .env.example, .gitignore, Dockerfile, README.md
```

Run: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`

Shorthand used in the phases:
- `ACK` is the exact body `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
- `ERR(c)` is `{"error":"c"}`.

---

## 3. Phases

### P1. API foundation
**Build**
- `GET /health` returns 200 `{"status":"ok"}`.
- `POST /decide` reads raw bytes and runs `json.loads`. Do not use a pydantic body: FastAPI's automatic 422 would break the error contract.
- Ignore the request `Content-Type`.
- Every response is `application/json`.
- A global exception handler means no 500, no HTML and no stack trace.
- Logs carry the session id, seq, type, status and latency only. No payloads.
- Write the first version of `tests/runner.py` (§5).

**Gate**

| Test | Expect |
|---|---|
| `GET /health` | 200 `{"status":"ok"}` |
| body `xx` | 400 `ERR(MALFORMED_JSON)` |
| empty body | 400 `ERR(MALFORMED_JSON)` |
| `[1]`, `"x"`, `5`, `null` | 400 `ERR(MALFORMED_JSON)` |
| `GET /nope` | 404 |
| `GET /decide` | 405 |

### P2. Validation of all 15 types (Validation, 7 marks)
**Build** (`validate.py`). Checks run at arrival, before any buffering. Each test event has exactly one problem (PS §8.4).

1. The body is not a JSON object: `MALFORMED_JSON`.
2. Envelope: `session_id` (str), `seq` (int ≥ 1), `type` (str), `ts`, `received_at`.
   - Absent or `null`: `MISSING_FIELD`.
   - Wrong JSON type: `INVALID_FIELD`. Check ints with `type(x) is int`, so bools and floats fail.
3. `type` not one of the 15: `UNKNOWN_TYPE`. The 15 types are ANALYST_VERDICT, BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, RULES_UPDATE, SALARY_CREDIT, SESSION_END, SESSION_START, SIM_SWAP, TRANSFER.
4. Timestamps must match `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$` and parse as a real date-time. Otherwise `INVALID_FIELD`. `received_at < ts` is also `INVALID_FIELD` ("never earlier than ts", PS §7.2).
5. Any type except SESSION_START whose session was never started: `UNKNOWN_SESSION`.
6. SESSION_START must occupy seq 1 exclusively. A violation gives `INVALID_FIELD`.
7. Check the type fields (PS §7.3–7.7). An absent or null field gives `MISSING_FIELD`. A wrong type or an impossible value gives `INVALID_FIELD`.

| Type | Required fields |
|---|---|
| SESSION_START | `config`: night_start, night_end (timestamps), hold_capacity_per_hour (int ≥ 0), gap_timeout_ms (int ≥ 0), accounts (list of {account_id str, customer_id str, balance int ≥ 0}), rules (object). Do not deep-validate the ruleset (RL §1.1: "always well-formed") |
| SESSION_END | – |
| RULES_UPDATE | `rules` (object) |
| LOGIN | customer, device_id, geo, success (bool) |
| SIM_SWAP | customer |
| DEVICE_CHANGE | customer, old_device_id, new_device_id |
| PASSWORD_RESET | customer, device_id, method (any string) |
| BENEFICIARY_ADD | customer, beneficiary {account_id, bank, name} |
| TRANSFER | customer, account_id, amount, rail, device_id, geo, counterparty {account_id, bank, name, first_seen}, memo? |
| MFS_CASHOUT | customer, account_id, amount, agent_id, geo, memo? |
| CARD_TXN | customer, account_id, amount, card_id, merchant {id, category, country}, entry_mode |
| BILL_PAY | customer, account_id, amount, biller_category |
| SALARY_CREDIT | customer, account_id, amount, source |
| REMITTANCE_IN | customer, account_id, amount, source_country |
| ANALYST_VERDICT | ref_seq (int ≥ 1), verdict |

Value rules for these fields:

| Field | Rule |
|---|---|
| Customer block | id (str), segment ∈ {STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL}, age_band ∈ {18-25, 26-35, 36-45, 46-59, 60+}, account_age_days, last_active_days, avg_monthly_out (each an int ≥ 0; `avg_monthly_out` may be 0), home_geo (str) |
| `amount` | int > 0 |
| `rail` | ∈ {NPSB, BEFTN, RTGS, INTERNAL} |
| `entry_mode` | ∈ {ONLINE, POS} |
| `verdict` | ∈ {FRAUD, LEGIT} |
| `memo` | Optional. Absent or `null` is OK; otherwise it must be a string |
| `counterparty.first_seen` | The **key is required**. The value is `null` or a real `YYYY-MM-DD` date |

7. Account checks:
   - A money event whose `account_id` is not in `config.accounts`: `UNKNOWN_ACCOUNT`.
   - An INTERNAL transfer whose `counterparty.account_id` is not in `config.accounts`: `UNKNOWN_ACCOUNT`.
   - `account_id` that belongs to a different customer than `customer.id`: `INVALID_FIELD` (PS §7.4, "always the account of the event's customer").
   - An INTERNAL transfer to its own account: `INVALID_FIELD`, because PS §7.4 says "another A- account" (assumption A6).
8. Unknown extra fields are ignored at every level.
9. A 400 is **not stored, changes no state, and does not take the seq's turn**.

**Gate** (`tests/scenarios/p02_validation.json`)
- One valid fixture per type, 15 in all, returns 200.
- `MISSING_FIELD`: each envelope field missing in turn; `customer` null; `customer.home_geo` missing; `amount: null`; the `first_seen` key absent.
- `INVALID_FIELD`:
  - `amount` 0, -100, "15000", 15000.5 and true;
  - `seq` true, 0 and "1";
  - `type` 5;
  - `rail` "SWIFT";
  - `ts` "2026-12-10 22:30:00", "…+05:00" and "2026-02-30T…";
  - `success` "yes";
  - `first_seen` "10-12-2026";
  - `memo` 5;
  - `received_at` earlier than `ts`.
- `UNKNOWN_TYPE` for "FOO". `UNKNOWN_SESSION` for "NOPE". `UNKNOWN_ACCOUNT` for A-999, and for an INTERNAL transfer to A-999.
- Accepted (200): `memo` absent, `memo` null, `first_seen` null, an extra unknown field.
- An invalid seq 3, then a valid seq 3: the valid one is processed normally.
- The next valid event's `balance_after` proves the 400 changed nothing.

### P3. Sessions and isolation (Isolation, 6 marks)
**Build** (`session.py`)
- `sessions: dict[str, Session]`, checked and updated in one event loop turn when a night is created.
- `Session` holds:
  - `config` and the live compiled `ruleset`;
  - `accounts {id: {customer_id, available, frozen}}`;
  - `next_seq`;
  - `stored {seq: (payload_key, status, body_bytes)}`;
  - `buffer` with a shared response future, cutoff timer and optional compilation task per seq
  - `history: list`;
  - `holds {seq: {account, amount, open, internal_to}}`;
  - `hold_used {(date, hour): n}`;
  - `fraud_payees: set`.
- SESSION_START (seq 1):
  - creates the session and loads the accounts and their opening balances;
  - stores the ruleset (compiled from P10 on; fixtures until then);
  - sets `next_seq = 2`;
  - answers ACK on success and 422 on compilation failure.
- SESSION_END and the 6 customer non-money types (LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD, ANALYST_VERDICT) answer ACK. RULES_UPDATE answers ACK on success.
- Every processed valid event is appended to `history`, whatever its decision.

**Gate**
- SESSION_START gives ACK.
- LOGIN on an unknown session gives `UNKNOWN_SESSION`.
- Two concurrent identical SESSION_STARTs create one session and both get ACK.
- S-001 and S-002 both use `A-1`, at 50000 and 100000. Driven in parallel, they never mix. Balances are proven in P5.

### P4. Ordering, idempotency, gap handling (Out-of-order 12, Idempotency 9)
**Build**

`payload_key` is canonical JSON (`sort_keys`, `ensure_ascii=False`) of the whole event **minus `received_at`**.

Arrival of a **valid** event with seq `s`:

| State of `s` | Action |
|---|---|
| In `stored` | Same key: return the stored status and body **byte for byte**, even if the rules have changed since. Different key: 409 `PAYLOAD_MISMATCH` |
| In `buffer` | Same key: await the same Future. Different key: 409 `PAYLOAD_MISMATCH` |
| `s < next_seq` and unstored | 409 `STALE_SEQ` |
| Otherwise | Buffer the event and start any compilation, then call `_drain()` |

`_drain()` processes each ready event at `next_seq`, stores its result, advances the sequence and resolves the shared future in one event loop turn.

`_arm_gap()`:
- Start the timer when `buffer` is not empty and `next_seq` is missing.
- After `config.gap_timeout_ms` (never hardcode 1500), give up **every** missing seq from `next_seq` up to the lowest buffered seq, then drain.
- A new gap later gets a fresh timer.

At 6.5 s from arrival, drain through the request's seq. Skip any still-missing sequences and finalize unfinished compiles through that seq with 422. This leaves time to process the remaining events and deliver the stored results before 8 s.

400 and 409 answers are never stored. A resend of one is validated and checked again.

**Gate**

| Test | Expect |
|---|---|
| 1, 2, 3, 4 sent in order | All processed |
| Night 0 ooo wave: seq 4, then seq 3 50 ms later, concurrently | Both answered. Log shows 3 processed before 4 |
| Duplicate of seq 2 | Byte-identical status and body |
| Seq 2 with only `received_at` changed | Identical stored response, not a 409 |
| Seq 2 with a different `geo` | 409 PAYLOAD_MISMATCH |
| A different payload for a seq that is buffered and still waiting | 409 PAYLOAD_MISMATCH |
| 1, then 3, with 2 never sent | Seq 3 answered after about `gap_timeout_ms` |
| Then send seq 2 | 409 STALE_SEQ |
| 1, then 7, with 2–6 lost | Seq 7 answered after about one gap timeout, well under 8 s |
| 5 concurrent copies of one seq, sent before its turn | One state change; all 5 answers identical |
| Two sessions with gaps at the same time | Neither blocks the other |

### P5. Ledger core (Ledger 10, Concurrency 12)
**Build** (`ledger.py`). PS §10.2 steps 1, 2, 3 and 7. The rule engine is stubbed to `ruleset.default` until P6.

- Money-in is SALARY_CREDIT and REMITTANCE_IN. Money-out is TRANSFER, MFS_CASHOUT, CARD_TXN and BILL_PAY (PS §10.1).

| Step | Condition | Response |
|---|---|---|
| 1 | Money-in | Credit, **even into a frozen account**. `APPROVE ["NONE"]`, `[]`, `[]`, `balance_after`, `explanation`. No rules, no facts |
| 2 | `account_id` is frozen | `DECLINE ["ACCOUNT_FROZEN"]`, `matched_rules []`, `actions []`, `balance_after`, no facts |
| 3 | available **<** amount (equal passes) | `DECLINE ["INSUFFICIENT_FUNDS"]`, same shape as step 2 |
| 7 | Apply | APPROVE debits. HOLD reserves: available drops and an open hold is recorded. DECLINE changes nothing. `balance_after` is the account's available balance after the effect. `explanation` is always set |

- Available balance is the opening balance, minus approved debits, minus open reserved holds, plus credits (PS §10.1).

**Gate.** Start from 80000:

| Event | Result | `balance_after` |
|---|---|---|
| TRANSFER 15000 | APPROVE | 65000 |
| SALARY_CREDIT 5000 | APPROVE ["NONE"] | 70000 |
| REMITTANCE_IN 1000 | APPROVE | 71000 |
| TRANSFER 999999 | INSUFFICIENT_FUNDS, no facts | 71000 |
| TRANSFER for exactly the available amount | APPROVE | 0 |

- With a default of HOLD, the amount is reserved. With a default of DECLINE, nothing changes.
- **Rush:** 30 concurrent TRANSFER 10000 at 80000, seqs 2–31.
  - Seqs 2–9 are APPROVE. The other 22 are INSUFFICIENT_FUNDS. Final balance is 0.
  - The result is identical over 10 runs.
- S-001 and S-002 balances stay independent.

### P6. Rule evaluator, with fixture-compiled rules (Rule engine, 14 marks)
**Build** (`rules.py`)

Rule source and order:
- Compiled rules come from `fixtures/compiled.json`, seeded with the 3 Night 0 texts and the RL p.8 gold.
- The live ruleset comes from the latest successful ruleset change before the event in seq order. A failed start supplies the default policy (RL §1.8).
- Skip rules with `enabled:false` completely; their facts are skipped too.
- Sort by `(priority, id)`: lower priority first, ties broken by id in code-point order (RL §1.2).

Evaluation:
- A rule whose `when` is true appends its id to `matched_rules`.
- If it has `stop:true` and matches, stop evaluating. A stop rule that does not match has no effect.

`combine()` (assumption A1):
- Final decision: the most severe matched decision, DECLINE > HOLD > APPROVE.
- `reason_codes`: matched rules' reasons in evaluation order, de-duplicated, with `NONE` dropped when another code exists.
- No rule matched: `default.decision` and `[default.reason]`.

Operators (RL §1.3–1.4). Every leaf is strictly `true` or `false` and never raises.

| Op | True when | Otherwise false, including when… |
|---|---|---|
| (all ops except `is_missing`) | – | The fact is missing, `null`, or of a type the operator or value does not accept. **This includes `neq` and `not_in`** |
| `eq` / `neq` | `type(f) is type(v)` and `f == v` / `f != v` | The types differ, for example `true` vs `1` |
| `gt` `gte` `lt` `lte` | Both are int (not bool) and the comparison holds | Either is not an int |
| `in` / `not_in` | `v` is a list, and some / no element has the same type and equals `f` | `v` is not a list. `[]`: `in` false, `not_in` true |
| `contains_any` | `f` is a str, and some str element `e` satisfies `NFC(e).lower() in NFC(f).lower()` | `f` is not a str. `[]` is false. `""` matches any present string |
| `is_missing` | The fact is missing or null | Its value is ignored |
| `all` / `any` / `not` | `all []` is true; `any []` is false; `not` inverts the child | – |

`facts` (PS §8.2):
- **Include** every defined `f.*` and built-in keyword read by any enabled rule of the live ruleset, **including rules after a stop**. A missing value is `null`.
- **Exclude** `event.*` and undefined names (`UNDEFINED:*`).
- When the engine is reached but no rule is enabled, send `facts: {}`.
- When the engine is not reached (steps 1–3), omit `facts`.

`explanation`: `"<DECISION> by <ids> (<reasons>); facts: k=v, …."`. It is not scored, but it must be faithful.

**Gate** (`pytest tests/unit/test_rules.py`)
- A truth table of operator × {match, no match, missing, null, wrong type}. `is_new eq 1` is false when `is_new` is true.
- `neq` and `not_in` on a missing fact are false; `not(neq …)` on a missing fact is true.
- A value above 2^53 compares correctly.
- Equal priorities run in id order: `R-A` before `R-B`.
- A disabled rule is skipped and its facts are not echoed.
- A non-matching stop rule is ignored.
- A successful RULES_UPDATE replaces the whole ruleset. History survives it.

### P7. Features and built-in facts (Facts, 18 marks)
**Build** (`features.py`). Features are computed only for events that reach the engine (RL §1.6 item 6).

History and windows:
- History is every valid, non-duplicate, processed event of this night, in seq order, whatever its decision. Lost, invalid and duplicate events are not in it. History survives RULES_UPDATE.
- "In the W minutes before this event" means `t-W ≤ ts_prev ≤ t`, both ends included, using `ts` only.
- "Minutes since" is `floor((t - t_prev) seconds / 60)`.

Key matching:
- A past event counts only if it has the **same value at the key** as the current event.
- If the current event has **no value at the key**, the feature is **null**, not 0.
- A past event with no value at the key never counts.
- Distinct counts compare `(type(v), v)`.

When nothing qualifies:
- Counts and sums are `0`.
- `max`, `last*`, `mins_since*` and `new_device` are `null`.
- Sums skip events that have no `amount`.

Feature list (✚ means the current event also counts if it qualifies):

| Key | Feature | Events counted / filter |
|---|---|---|
| account_id | `f.bills_20m` | BILL_PAY count |
| | `f.cashouts_10m` | MFS_CASHOUT count |
| | `f.cash_max_45m` | MFS_CASHOUT max amount |
| | `f.out_cnt_60m`, `f.out_count_{10,15,20,25,30}m` | Count of TRANSFER, MFS_CASHOUT, CARD_TXN and BILL_PAY |
| | `f.out_sum_{15,30,60,90}m` | Sum over those 4 types |
| | `f.out_sum_30m_inc` ✚ | Sum over those 4 types |
| | `f.out_new_sum_90m` | TRANSFER sum where `counterparty.first_seen` is missing or null |
| | `f.tr_max_60m` | TRANSFER max amount |
| | `f.agents_90m` ✚ | MFS_CASHOUT distinct `agent_id` |
| | `f.last_memo` | Memo of the **latest** TRANSFER. Null if there is none or it has no memo; `""` counts as present |
| | `f.last_out_memo` | Memo of the latest TRANSFER or MFS_CASHOUT (same rule) |
| | `f.mins_since_out` | Minutes since the latest of the 4 money-out types |
| customer.id | `f.cash_count_60m` | MFS_CASHOUT count |
| | `f.cust_amt_60m` | Sum over TRANSFER and LOGIN. LOGIN has no amount, so it is skipped |
| | `f.failed_25m`, `f.failed_logins_{20,30,45,60}m` | Count of LOGIN with `success == false` |
| | `f.devices_60m` | LOGIN distinct `device_id` |
| | `f.mins_since_fail` / `f.mins_since_login` | Latest LOGIN **filtered by** `success` false / true |
| | `f.mins_since_device_change`, `_reset`, `_sim_swap` | Latest DEVICE_CHANGE, PASSWORD_RESET or SIM_SWAP |
| | `f.new_device` | `new_device_id` of the latest DEVICE_CHANGE |
| | `f.last_reset_method` | `method` of the latest PASSWORD_RESET |
| card_id | `f.card_30m`, `f.card_cnt_5m`, `f.card_count_10m`, `f.card_txn_15m` | CARD_TXN count |
| | `f.card_max_30m` | CARD_TXN max amount |
| | `f.card_max_120m` ✚ | CARD_TXN max amount |
| | `f.small_card_10m` | CARD_TXN count with amount ≤ 100 |
| device_id | `f.dev_big_60m` | TRANSFER or MFS_CASHOUT with amount ≥ 10000. In practice TRANSFER only: MFS_CASHOUT has no device_id |
| | `f.dev_fail_30m` | LOGIN with `success == false` |
| | `f.dev_people_60m` | LOGIN or TRANSFER, distinct `customer.id` |
| counterparty.account_id | `f.cp_senders_30m` ✚, `f.senders_15m` ✚, `f.senders_to_cp_60m` ✚ | TRANSFER distinct `account_id` |
| | `f.payers_60m` | TRANSFER distinct `account_id` (current event does **not** count) |

Any other name is **missing**, for example `f.out_count_12m` or `f.failed_logins_15m`.

Built-in facts (RL §1.5):

| Fact | Applies to | Value |
|---|---|---|
| `account.balance` | Money-out | Available balance just before this event |
| `txn.hour` | Money-out | Hour of `ts` in Dhaka, 0–23 |
| `txn.geo_is_home` | Money-out events that carry `geo` (TRANSFER, MFS_CASHOUT); missing on CARD_TXN and BILL_PAY | `geo == customer.home_geo`, exact |
| `txn.amount_pct_of_monthly_avg` | Money-out | `amount*100 // max(1, avg_monthly_out)` |
| `counterparty.is_new` | TRANSFER only | `first_seen is None` |
| `counterparty.first_seen_days` | TRANSFER only | `(ts Dhaka date − first_seen).days`; missing if `first_seen` is null |
| `counterparty.confirmed_fraud` | TRANSFER only | Payee is in `fraud_payees`; always true or false |
| `counterparty.mins_since_beneficiary_add` | TRANSFER only | Minutes since the latest BENEFICIARY_ADD of the same `customer.id` with `beneficiary.account_id == counterparty.account_id`; missing if none |

**Gate**
- **Night 0 passes 7/7.** Run `python tests/runner.py --night tests/fixtures/night_0.json`. Seq 6 must be:
  - `HOLD`, `["ACCOUNT_TAKEOVER"]`, `["R-ATO-03"]`, `[]`, `65000`;
  - facts `{"f.mins_since_sim_swap":15,"counterparty.is_new":true,"f.out_count_10m":0,"f.failed_logins_45m":2}`.
- `pytest tests/unit/test_features.py` covers every feature. For each one it tests:
  - none, one and many matching events;
  - wrong account, customer, card, device or payee;
  - an event just outside the window, and one exactly at `t-W` (counts);
  - current event counted or not;
  - the current event with no key value gives null;
  - mixed-type distinct values;
  - a read after a RULES_UPDATE;
  - `last_memo` when the latest transfer has no memo but an older one does: null.

### P8. Full pipeline, HOLD capacity, FREEZE (Ledger, Consequences)
**Build.** Wire PS §10.2 steps 4, 5 and 6 in order. "The first step that produces a response ends the pipeline, except that steps 5–7 always follow step 4."

Step 5, HOLD capacity:
- When the decision is HOLD and `hold_used[(date, hour of ts)] >= hold_capacity_per_hour`, the decision becomes APPROVE and `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`.
- `matched_rules` does **not** change.
- Only a **final** HOLD consumes capacity. Capacity never comes back, even when a hold is resolved.
- Capacity 0 means every HOLD becomes APPROVE.

Step 6, FREEZE:
- When the final decision is DECLINE and **any matched DECLINE rule** has `freeze:true`, set `actions = [{"type":"FREEZE","account_id":<account_id>}]` and freeze the account for the rest of the night.
- A DECLINE that comes from the default freezes nothing.

**Gate** (capacity = 1)

| Test | Expect |
|---|---|
| First HOLD at 23:xx | HOLD; available goes down |
| Second HOLD at 23:xx | APPROVE `["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` kept, amount debited |
| Another HOLD at 23:xx | Still exceeded (the converted one used no capacity, but the hour is full) |
| HOLD at 00:05 the next day | HOLD (new hour) |
| DECLINE rule with freeze | `actions:[FREEZE]` |
| Next TRANSFER | `DECLINE ["ACCOUNT_FROZEN"]` |
| SALARY_CREDIT to the frozen account | APPROVE; balance goes up |
| DECLINE from the default | `actions: []` |

### P9. Analyst verdicts and INTERNAL transfers (Consequences 12, Ledger)
**Build**

INTERNAL transfers:
- An APPROVE (including one converted by capacity) debits the sender and credits the receiving `A-` account **immediately**, even if the receiver is frozen.
- A HOLD credits the receiver only on a later LEGIT.

ANALYST_VERDICT always answers ACK (it is a non-money event). Its effects:
- The stored **final** decision of `ref_seq` was HOLD and the hold is still open:
  - FRAUD releases the hold: available goes up by the amount.
  - LEGIT captures the hold: available is unchanged; on INTERNAL, the receiver is credited.
  - Either way the hold is closed.
- FRAUD on a TRANSFER in history, **whatever its decision**, adds `counterparty.account_id` to `fraud_payees`. A repeated verdict changes nothing more.
- Every other case changes nothing: not a HOLD, already resolved, never processed, given up, `ref_seq` in the future, or not a money event.

**Gate**

| Scenario | Expect |
|---|---|
| HOLD 15000 (available 65000), then FRAUD | Next event sees 80000 |
| HOLD, then LEGIT | Stays at 65000 |
| A second verdict on the same seq | No change |
| Verdict on an APPROVE, a DECLINE, a capacity-converted APPROVE, a missing, given-up or future seq, or a LOGIN | No change |
| INTERNAL A-1 to A-2 APPROVE | A-2 credited at once |
| INTERNAL HOLD, then FRAUD | A-1 released; A-2 unchanged |
| INTERNAL HOLD, then LEGIT | A-2 credited |
| FRAUD on an approved transfer to X-771 | Next transfer to X-771 has `counterparty.confirmed_fraud: true` |

### P10. LLM rule compiler (Rule engine 14; drives Facts 18)
**Build** (`compiler.py`). Compiling happens only on SESSION_START and RULES_UPDATE, never per transaction.

Calling the model:
- An async OpenAI-compatible client uses temperature 0 and requests a JSON response. Settings come from `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`.
- Start translations for uncached texts in parallel as soon as the event enters the queue. Apply the result when the event reaches its seq.
- Concurrent compiles of the same text share one in-flight task.
- The ruleset has a 5 s compilation budget and is also subject to the queue cutoff. Allow up to three calls per text, including hedges and retries.

Cache:
- Global, keyed by the exact text.
- Seeded from `fixtures/compiled.json`. Disk entries pass the current validator before use.
- Every new entry is written back to disk, so results stay the same after a restart.

The prompt must contain:
1. The compiled-rule grammar (RL §1.1) and the operator semantics (RL §1.4).
2. The **full keyword table**: event types, the `event.*` whitelist (§4), the 8 built-in facts, and every feature with its key, window and whether the current event counts.
3. **Near-twin keywords.** Pick by the exact meaning said:
   - `f.failed_25m` vs `f.failed_logins_{20,30,45,60}m` (customer) vs `f.dev_fail_30m` (device);
   - `f.out_cnt_60m` (60) vs `f.out_count_{10..30}m`;
   - `f.out_sum_30m` vs `f.out_sum_30m_inc` (includes the current event);
   - `f.senders_to_cp_60m` (includes current) vs `f.payers_60m` (excludes current);
   - `f.cp_senders_30m` vs `f.senders_15m`;
   - `f.card_max_30m` (excludes) vs `f.card_max_120m` (includes);
   - `f.card_30m`, `f.card_cnt_5m`, `f.card_count_10m`, `f.card_txn_15m`, `f.small_card_10m`;
   - `f.cash_count_60m` (customer) vs `f.cashouts_10m` (account);
   - `f.last_memo` (transfers) vs `f.last_out_memo` (transfers and cash-outs);
   - `f.mins_since_fail` vs `f.mins_since_login`.
4. Every RL §1.7 convention:
   - names said by meaning; outgoing payments always said with their four kinds;
   - numbers in digits, optionally followed by "Taka" or "minutes";
   - quoted values kept exactly, including Bangla;
   - plain-word enums, e.g. "sent by RTGS" → `"RTGS"`, "elderly customers" → `"ELDERLY"`, "aged 60 or more" → `"60+"`;
   - `true` / `false` / `null`; "the number 1" and "the string "7000"" set the value's type;
   - "X or more" / "at least X" → `gte`; "X or less" / "no more than X" → `lte`; "more than" → `gt`; "less than" → `lt`;
   - "is not equal to" / "is something other than" → `neq`; "it is not the case that …" → `not` over the whole group; "is missing or null" → `is_missing` with value `null`;
   - "is one of" → `in`; "is none of" → `not_in`, even with one element;
   - "contains any of these, ignoring case" → `contains_any`;
   - empty list or group said with its result: "one of an empty list of values, which is never true" → `in []`; "all of an empty list of conditions, which is always true" → `all []`;
   - grouping: "both … and …", "either … or …", "all of these", "any one of these", spoken lists;
   - outcome words, including "hold it (for the analysts)";
   - reason phrases, with "no fraud reason" → NONE;
   - "freeze the account" → `freeze: true`, otherwise false;
   - "don't check any further rules" → `stop: true`; "keep checking the rest" → `stop: false`.
5. **The phrase-to-meaning rule.** A phrase that states one keyword's whole meaning is **one** leaf. Example: "a transfer to a payee they have never paid before" is `counterparty.is_new eq true` alone (Night 0 gold).
6. **The Street Tip.** Translate the text literally, even when the reason code or the memo suggests otherwise. Add nothing.
7. **Undefined concepts.** Something the table does not define becomes the fact `UNDEFINED:<words>`, which is always missing. Examples: a risk score, or a window the table lacks.
8. **Examples.** The 3 Night 0 texts with the RL p.8 gold JSON.

Validator, run on every result:
- Structure:
  - only the ops above;
  - every leaf has `fact`, `op` and `value`;
  - depth is at most 8;
  - `then.decision` ∈ {APPROVE, HOLD, DECLINE};
  - `then.reason` ∈ {the 5 fraud families, NONE};
  - `freeze` is forced false unless the decision is DECLINE;
  - `stop` is a bool.
- Types:
  - `gt`, `gte`, `lt`, `lte` values are ints;
  - `in`, `not_in` and `contains_any` values are lists;
  - a float that is a whole number is turned into an int; anything else is rejected.
- Facts: any fact outside the table and the whitelist is rewritten to `UNDEFINED:`.
- Grounding requires a whole signed number, an exact quoted string, or a phrase naming the enum value for the field. A `_<N>m` window requires its number in the text.

Failure policy:
- Answer ACK when every enabled rule compiles.
- If any enabled rule fails, record 422 `COMPILATION_FAILED` at that seq and replay it for duplicates.
- A failed RULES_UPDATE keeps the previous ruleset. A failed SESSION_START uses its configured default with no active rules.

**Gate**
- With the fixtures cache emptied and the live LLM, Night 0 still passes 7/7.
- `.venv/bin/python -m pytest -q -m live` checks the paraphrases against expected JSON. Cover:
  - outcome first vs last; one sentence vs two;
  - every boundary phrase; `neq`; `not` over a group; `is_missing`;
  - `is none of these: "BD"`; the number vs the string; `in []`; `all []`;
  - Bangla `contains_any`; plain-word enums for rail, segment and age band; 5-level nesting;
  - every near-twin pair; an undefined risk score; `f.out_count_12m` wording;
  - freeze with stop; hold with continue; approve with no fraud reason; a rule whose reason looks "wrong".
- Compile latency p95 under 5 s. A repeat of the same ruleset is a cache hit under 50 ms.
- Five concurrent SESSION_STARTs with new texts get no 429 errors.

### P11. Security and reliability
**Build**
- Request handling:
  - 1 MB body cap, over the limit → 400 MALFORMED_JSON;
  - never a 500;
  - no stack traces in responses.
- Code safety:
  - no `eval`, no `exec` and no template rendering of request text;
  - LLM output is plain data that passes the validator.
- Secrets:
  - read only from env;
  - `.env` gitignored;
  - `.env.example` holds placeholders;
  - never logged;
  - an API spend cap is set at the provider.
- Pinned dependencies (`pip freeze`) and a minimal image.
- **No auth and no rate limit**, because the grader must always get through (PS §5).
- Ten minutes after SESSION_END, free working state once the buffer is empty. Keep stored responses for late duplicates.
- `persist.py` appends each processed event, response bytes and any applied compiled ruleset to SQLite in WAL mode. Boot replay reconstructs state from those records. Use a persistent volume to preserve it across restarts.

**Gate**
- Load test: 5 sessions at once, each with a 30-request rush, an ooo wave and duplicates.
  - Every answer arrives in under 8 s.
  - Results are identical over 10 runs.
  - No state leaks between sessions.
- Fuzz with 1000 random bodies: always a 400 JSON answer, never a 500.
- `git grep -nE 'AIza|sk-|LLM_API_KEY=.+'` finds nothing.
- (Optional) Kill the process mid-night and restart it. Balances, holds, freezes, duplicates and `next_seq` all survive.

### P12. Integration, deploy, submit
**Build** synthetic nights in `tests/scenarios/` covering:
- several sessions at once, and several accounts in one session;
- concurrent withdrawals;
- duplicates and conflicting duplicates;
- missing events and late copies;
- several matching rules;
- rule updates, and an update whose compile fails;
- capacity exceeded;
- freeze;
- FRAUD and LEGIT verdicts;
- INTERNAL transfers;
- a frozen account receiving money;
- insufficient funds;
- a feature read after an update.

**Deploy**
- Host: Railway, Fly or a VPS, with HTTPS.
- One worker; no sleep or scale-to-zero; restart policy "always".
- Env vars set.

**Gate**
- The public `/health` returns 200 within 90 s of a cold start.
- Night 0 passes 7/7 against the URL.
- The load test passes against the URL.
- Before **10:00 PM**:
  - submit the base URL, the GitHub repo and the explanation video;
  - make the repo **public, or add the organizers' GitHub account**;
  - read the Participant Guidelines first.
- After 10:00 PM: **no redeploys and no commits**.
- Keep the service up until **12 Dec, 10:00 PM**.

---

## 4. `event.*` whitelist (RL §2, Event fields)

These 36 paths are the only valid `event.*` facts:
- event and account: `event.type`, `event.amount`, `event.account_id`;
- customer: `event.customer.id`, `event.customer.segment`, `event.customer.age_band`, `event.customer.account_age_days`, `event.customer.last_active_days`, `event.customer.avg_monthly_out`, `event.customer.home_geo`;
- transfer basics: `event.geo`, `event.device_id`, `event.rail`, `event.memo`;
- counterparty: `event.counterparty.account_id`, `event.counterparty.bank`, `event.counterparty.name`, `event.counterparty.first_seen`;
- cash-out and card: `event.agent_id`, `event.card_id`, `event.merchant.id`, `event.merchant.category`, `event.merchant.country`, `event.entry_mode`;
- bills and income: `event.biller_category`, `event.source`, `event.source_country`;
- login and device: `event.success`, `event.old_device_id`, `event.new_device_id`, `event.method`;
- beneficiary: `event.beneficiary.account_id`, `event.beneficiary.bank`, `event.beneficiary.name`;
- verdict: `event.ref_seq`, `event.verdict`.

Lookup rules:
- An absent path, or a `null` value, is missing.
- `""` is present.
- Arrays cannot be addressed.
- Any other `event.*` path is missing.

## 5. Test runner (`tests/runner.py`)
- **Step format:** `{id, phase, wave: seq|ooo|rush, block?, send, expect: {status, body}}`. It also reads the Night 0 file directly:
  - `seq` deliveries are sent one at a time;
  - each `ooo` block is sent concurrently in file order, with a 50 ms stagger;
  - `rush` is sent all at once.
- **Comparison:** structural.
  - Key order is ignored; array order matters.
  - **Types are strict**: `true ≠ 1`, compared recursively with `type(a) is type(b)`.
  - Only the fields in `expect` are checked. `explanation` is never compared.
- **Report:** one row per check, with id, phase, request summary, expected and actual status and body, PASS or FAIL, and the diff path. It ends with `N/M passed`. The exit code is non-zero on any failure.
- **Usage:** `python tests/runner.py [--url U] [--phase N | --night FILE]`. Unit tests: `pytest -q`.

## 6. Error contract (PS §8.4)

| Status | Code | When |
|---|---|---|
| 400 | MALFORMED_JSON | Not JSON, not an object, or over 1 MB |
| 400 | MISSING_FIELD | A required field is absent or null (`memo` is optional; a `first_seen` value of null is allowed) |
| 400 | INVALID_FIELD | Wrong type or impossible value |
| 400 | UNKNOWN_TYPE | `type` is not one of the 15 |
| 400 | UNKNOWN_SESSION | No SESSION_START for this `session_id` |
| 400 | UNKNOWN_ACCOUNT | `account_id`, or an INTERNAL payee, is not in `config.accounts` |
| 409 | PAYLOAD_MISMATCH | A known seq with a different payload (`received_at` ignored) |
| 409 | STALE_SEQ | The night already moved past this seq without it |
| 422 | COMPILATION_FAILED | An enabled rule in SESSION_START or RULES_UPDATE failed to compile |

Neither 400s nor 409s are stored, and neither takes the seq's turn.

## 7. Marks coverage

| Dimension | Marks | Phases |
|---|---|---|
| Facts & features | 18 | P7, P10 |
| Rule engine | 14 | P6, P10 |
| Concurrency | 12 | P4, P5, P11 |
| Out-of-order | 12 | P4 |
| Consequences (Taka) | 12 | P8, P9, P10. Exact rules, nothing extra |
| Ledger | 10 | P5, P8, P9 |
| Idempotency | 9 | P4 |
| Validation | 7 | P2 |
| Isolation | 6 | P3, P5, P11 |

## 8. Assumptions and risks
Night 0 cannot confirm any of these. Each one is isolated in one function.

| # | Assumption | Where | Risk |
|---|---|---|---|
| A1 | Several matching rules: the most severe decision wins; reasons in evaluation order, de-duplicated, `NONE` dropped | `rules.combine()` | **High.** Affects decisions and reasons whenever 2 or more non-stop rules match |
| A2 | On a gap timeout, give up every missing seq below the lowest buffered seq. At 6.5 s, drain through the waiting request | `Session._arm_gap()`, `Session._drain()` | Low. Late copies come ≥ 4 s after give-up |
| A3 | `received_at` is excluded from the duplicate comparison | `session.payload_key()` | Low |
| A5 | `received_at < ts`, or an account/customer mismatch, gives INVALID_FIELD | `validate` | Low. Valid events never trip it |
| A6 | An INTERNAL transfer to its own account gives INVALID_FIELD | `validate` | Low |
| A7 | A non-string `type` gives INVALID_FIELD, not UNKNOWN_TYPE | `validate` | Low |
| R1 | LLM translation errors | `compiler` | Medium. Mitigated by validator, grounding, near-twins, goldens and cache |
| R2 | A restart loses in-memory nights | host | Medium. Use "always" restart, optional persistence, no redeploys |

## 9. Definition of done
- [ ] Gates P1–P12 are green.
- [ ] Every box in Appendix A is ticked.
- [ ] Night 0 passes 7/7, locally and at the public URL.
- [ ] 15 types validated; every operator and every feature has unit tests.
- [ ] The 30-request rush is deterministic; every request finishes under 8 s.
- [ ] No secrets in the repo; no 500s; no auth and no rate limit.
- [ ] Submitted before 10:00 PM; no commits or redeploys after; up for 48 h.

---

## Appendix A: spec traceability (every clause → phase)

### Problem Statement
- [ ] PS p.4 – Read the Participant Guidelines (not in folder) → P12
- [ ] §2.1 – Put the event in its right place in the night's order → P4
- [ ] §2.2 – Keep balances, holds, freezes and history per night → P3, P5, P8, P9
- [ ] §2.3 – Compile the live English ruleset; it can be replaced mid-night → P6, P10
- [ ] §2.4 – Return the one correct response synchronously → all
- [ ] §2 – State per `session_id`; nothing carries over; no callbacks or polling → P3
- [ ] §2 – Same night gives the same responses (determinism) → ground rule 2, P10 cache
- [ ] §3 – A new rule must see everything that already happened tonight → P7 (history survives updates)
- [ ] §5 – `GET /health` → `{"status":"ok"}` 200, within 90 s → P1, P12
- [ ] §5.1 – 200 with a valid body, 400/409 error bodies, and 422 only on SESSION_START or RULES_UPDATE → P1, P2, P4
- [ ] §5.1 – Any other status, or a non-JSON body, fails → P1 (never 500)
- [ ] §5.1 – No response within 8 s means a timeout and no money effect → P4 deadline
- [ ] §6 – seq 1 is SESSION_START, seq N is SESSION_END; SESSION_START is sent alone → P3
- [ ] §6 – Several nights run at the same time → P3, P11
- [ ] §6 – Events arrive out of order → P4
- [ ] §6 – Duplicate: repeat the first answer even if the rules have changed → P4
- [ ] §6.1 – A missed attacker comes back → exact rules (P6–P10)
- [ ] §6.2 – Gap timeout from `config`; stagger ≤ 100 ms; late copy ≥ 4 s; rush about 30 → P4, P5
- [ ] §7.2 – Envelope fields; `ts` strictly increasing; `received_at` unordered and unused → P2, P4
- [ ] §7.2 – Timestamp format `YYYY-MM-DDTHH:MM:SS+06:00`; unknown fields ignored → P2
- [ ] §7.3 – 15 types with their fields; `memo` optional or null → P2
- [ ] §7.4 – Field types and enums; `account_id` belongs to the customer; INTERNAL payee is another `A-` → P2
- [ ] §7.4 – Memo is data only, never instructions → ground rule 7, P11
- [ ] §7.5 – Customer block; profile constant; one account per customer → P2
- [ ] §7.6 – Counterparty, beneficiary and merchant blocks; `first_seen` key required → P2
- [ ] §7.7 – Config fields → P2, P3
- [ ] §8.1/8.2 – Decision enum per class; `reason_codes`; `matched_rules` in order; `actions`; `balance_after` on money events; `facts`; `explanation` on money events → P5, P6
- [ ] §8.2 – `facts` cover enabled rules, null when missing, no `event.*`, no disabled rules, no unread names; may be omitted when the engine is not reached → P6
- [ ] §8.2 – Non-money answer is the exact ACK; enums exact case → P3
- [ ] §8.3 – Fraud families and system codes; system codes never come from rules → P6, P10 validator
- [ ] §8.4 – 9 error codes; one problem per invalid event; a 400 is not stored and does not take the turn; a 422 does take the turn → P2, P4, P10
- [ ] §9 – Ruleset JSON fields: version, default, id, priority, enabled; the rest is in `text` → P6, P10
- [ ] §10.1 – Money-in types; money-out types; available-balance definition; APPROVE debits, HOLD reserves, DECLINE nothing; credit into a frozen account; INTERNAL credit timing → P5, P9
- [ ] §10.2 – Steps 1–7 in order; steps 5–7 always follow step 4; steps 2/3 shape; non-money skips the pipeline → P5, P8
- [ ] §10.3 – Capacity per Dhaka hour; only a final HOLD counts; never restored → P8
- [ ] §10.4 – Verdict cases; FRAUD on a TRANSFER marks the payee whatever the decision; repeats change nothing → P9
- [ ] §10.5 – Freeze declines later money-out at step 2; permanent → P8
- [ ] §11 – Graded field by field against your own night; rules graded by effect → runner (§5)
- [ ] §11.1 – Taka: apply the rules exactly; do not decline everything → ground rule 1
- [ ] §12 – 90 s health; 8 s per request; 48 h uptime; about 30 bursts → P4, P11, P12
- [ ] §13 – Submit base URL, GitHub repo (public or shared) and video → P12
- [ ] §4 – No redeploys or commits after 10:00 PM → P12
- [ ] §14 – Night 0 is practice; do not copy its answers → ground rule 8

### Rule Language
- [ ] §1 – Ruleset in force is the one from SESSION_START or the latest RULES_UPDATE before the event → P6
- [ ] §1 – Link phrases to keywords, rebuild the exact rule, run it exactly → P10
- [ ] §1.1 – Compiled grammar `{id, when, then{decision, reason, freeze}, stop}`; `all`/`any`/`not`; no feature declarations → P6, P10
- [ ] §1.1 – Rulesets are well-formed, at most 5 nesting levels, and may mention undefined things → P10 (`UNDEFINED:`)
- [ ] §1.2 – Lower priority first; ties by id code point; `enabled:false` skipped completely; freeze only on DECLINE, default false; stop always said → P6, P10
- [ ] §1.3 – `all []` true, `any []` false, `not`; never a third value or an error → P6
- [ ] §1.4 – Operator table; missing, null or wrong type is false, including `neq`/`not_in`; bool is not a number; mixed types in `in`; `contains_any` NFC + lower case, `""` matches; whole numbers above 32 bits → P6
- [ ] §1.5.1 – `event.<path>`; absent or null is missing; `""` present; no array index → §4 whitelist, P7
- [ ] §1.5.2 – 8 built-in facts with their applicability → P7
- [ ] §1.5.3 / §1.6 – Feature definitions; history; key match; current event with no key → missing; window both ends; floor minutes; undefined → missing; only events that reach the engine → P7
- [ ] §1.6 Street Tip – The text decides; add nothing → P10 prompt
- [ ] §1.7 – All conventions (names, numbers, open text, enums, types, boundaries, not/missing, lists, grouping, nothing extra, outcome words; "stop/block/reject/flag/allow" never used) → P10 prompt + goldens
- [ ] §1.7 example – Night 0 R-1 and R-2 texts → their gold JSON → fixtures, P7 gate
- [ ] §1.8 – Success returns ACK. Failure returns a cached 422. A failed start uses its configured default with no active rules. A failed update keeps the previous ruleset. Compiling counts toward 8 s → P10
- [ ] §2 – Every keyword (event types, event fields, built-ins, all features, outcome words) → §4 whitelist, P7, P10
