# Night Watch: Incremental Master Build Plan (v2, merged)

RUET CSE Fest 2K27, Byte City AI Hackathon, Mission 01. Sources: Night_Watch_Problem_Statement.pdf (PS), Night_Watch_Rule_Language.pdf (RL), Night_Watch_Night_0.json. Build one phase at a time; do not move on until its gate is green.

## 0. Comparison: what v2 takes from each plan
| Topic | Plan A | Plan B | v2 decision | Why |
|---|---|---|---|---|
| Phase structure | 11 phases, curl checks | 12 phases, gates, report | **B's 12 phases and gates** | Easier to verify step by step |
| Language | Python | Go | **Python 3.12 + FastAPI** | Team choice. Unbounded ints (RL §1.4 "may exceed 32 bits"). Fastest in 4 h |
| Compiler | LLM + validator | Deterministic parser | **LLM + strict validator + cache + fixtures** | Team choice. Hidden nights use new free wording (RL §1.7) |
| 422 COMPILATION_FAILED | Never | Send it on failure | **Never.** Return ACK and keep the rules that compiled | PS §8.4: 422 is "Never the expected answer" |
| Persistence | In-memory | PostgreSQL | **In-memory, plus an optional SQLite append log replayed at boot** | Restart safety for about 50 lines |
| Rate limiting | None | "Where appropriate" | **None** | Grader bursts of about 30 must never be throttled |
| Event types | 14 (wrong) | 15 | **15** | PS §7.3 |
| Duplicate compare | Ignores `received_at` | Whole payload | **Ignore `received_at`** | It varies with network delay, and no step uses it |
| bool vs int | Strict | Not mentioned | **Strict everywhere** | RL §1.4. In Python `True == 1` |
| Feature when the current event lacks the key | `null` | Not mentioned | **`null`** | RL §1.6 item 3 |
| `facts` set | All enabled rules, even after a stop | Enabled rules | **All enabled rules, including after a stop; defined keywords only** | PS §8.2 |
| Multi-rule combine | Most severe decision | Not specified | **Most severe decision; reasons in evaluation order, de-duplicated** (assumption) | PS §10.2 step 6 |
| Test tooling | `replay.py` + pytest | Runner with report | **One scenario runner with a report; also replays Night 0** | Combines both |
| 404/405, graceful shutdown | No | Yes | **Yes** | Comes free with FastAPI |

## 1. Ground rules for every phase
1. Enforce the published rules exactly. Add no fraud checks of your own.
2. Run 1 process with 1 uvicorn worker. All state is in memory.
3. Isolate sessions completely. The only global object is the compile cache, a pure function of the rule text.
4. Process events in seq order under a per-session lock. Different sessions run in parallel.
5. Answer every request in under 8 s, including buffered events and compiling.
6. Memo, names and other free text are data. Never execute them and never send them to the LLM.
7. Never hardcode Night 0 answers.

## 2. Layout
```
app/main.py      /health, /decide, raw parse, error envelope, 404/405, no 500
app/validate.py  400 codes
app/session.py   state, idempotency, reorder buffer, gap timer, drain
app/ledger.py    money, holds, freeze, capacity, verdicts, INTERNAL
app/rules.py     operators, ordering, combine(), facts echo, explanation
app/features.py  event.* whitelist, 8 built-ins, all f.* keywords
app/compiler.py  LLM compile, validator, cache, fixture seed
app/persist.py   (optional) SQLite append log + boot replay
fixtures/compiled.json   text -> compiled rule
tests/runner.py  scenario runner + report;  tests/scenarios/pNN_*.json;  tests/unit/
```

## 3. Phases (each ends with a gate; do not move on until it is green)
In the tables, `ACK` means the exact body `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.

**P1. API foundation**
- Build:
  - `GET /health` returns 200 `{"status":"ok"}`.
  - `POST /decide` parses the raw body. Do not use pydantic: FastAPI's auto-422 breaks the error contract.
  - Errors use the envelope `{"error":CODE}`.
  - A global crash handler returns JSON.
  - Logs contain no payloads. `PORT` comes from env.
  - Write the first `tests/runner.py`.
- Checks:
  - `/health` → 200.
  - `xx` → 400 MALFORMED_JSON.
  - Empty body → 400 MALFORMED_JSON.
  - `[1]` → 400 MALFORMED_JSON.
  - `GET /nope` → 404.
  - `GET /decide` → 405.

**P2. Validation (7 marks)**
- Build, in this order:
  1. MALFORMED_JSON.
  2. Envelope fields: absent or null → MISSING_FIELD; wrong type → INVALID_FIELD. Check `seq` with `type(x) is int` and require it to be ≥ 1.
  3. UNKNOWN_TYPE (15 types).
  4. Timestamps must match `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$` and be a real date. `received_at < ts` → INVALID_FIELD.
  5. UNKNOWN_SESSION.
  6. Per-type required fields (PS §7.3):
     - `memo` is optional.
     - The `first_seen` key is required, but null is allowed.
     - The customer block needs 7 fields.
     - Enums: `segment`, `age_band`, `rail`, `entry_mode`, `verdict`.
     - `amount` is an int > 0.
     - `first_seen` is `YYYY-MM-DD` or null.
  7. UNKNOWN_ACCOUNT for the account, or for an INTERNAL payee. An account/customer mismatch → INVALID_FIELD.
  8. Ignore extra fields. A 400 does not change state and does not take the seq's turn.
- Checks:
  - Each of the 15 valid fixtures → 200.
  - Missing `session_id`, `seq` or `customer.home_geo`, and `amount: null` → MISSING_FIELD.
  - `amount` 0, -100, "15000", 15000.5 or true; `seq: true`; `rail: "SWIFT"`; a bad `ts`; `success: "yes"` → INVALID_FIELD.
  - `type: "FOO"` → UNKNOWN_TYPE.
  - Session "NOPE" → UNKNOWN_SESSION.
  - Account A-999 → UNKNOWN_ACCOUNT.
  - `memo` absent or null, `first_seen` null, an extra field → 200.
  - A 400 at seq 3 followed by a valid seq 3 → processed normally.

**P3. Sessions and isolation (6 marks)**
- Build:
  - Per-session state: config, ruleset, accounts, `next_seq`, stored, buffer, given_up, history, holds, hold_used, fraud_payees, lock.
  - SESSION_START loads the accounts.
  - Non-money events → ACK.
  - Every processed event goes into history.
- Checks:
  - SESSION_START → ACK.
  - Unknown session → 400.
  - S-001 and S-002 with the same `A-1` stay independent, also when driven in parallel.

**P4. Ordering and idempotency (Out-of-order 12, Idempotency 9)**
- Build:
  - Arrival handling:
    - stored with the same `payload_key` (canonical JSON without `received_at`) → replay the stored response;
    - stored with a different payload → 409 PAYLOAD_MISMATCH;
    - buffered with the same payload → share the Future; with a different payload → 409;
    - given_up → 409 STALE_SEQ;
    - otherwise buffer it and drain.
  - Gap timer: wait `config.gap_timeout_ms` for each gap (`arm_gap_timer()`).
  - The handler gives up waiting at 7.5 s.
- Checks:
  - 1-2-3-4 → all processed.
  - 4 before 3 (50 ms apart) → processed 3 then 4.
  - Duplicate → identical response, even when only `received_at` changed.
  - Changed `geo` → 409 PAYLOAD_MISMATCH.
  - 1 then 3 → seq 3 answered after about the gap timeout; then seq 2 → 409 STALE_SEQ.
  - 5 concurrent copies of the same seq → 1 state change.
  - Two sessions with gaps → neither blocks the other.

**P5. Ledger core (Ledger 10, Concurrency 12)**
- Build:
  - Steps 1, 2, 3 and 7 of PS §10.2. The rule engine is stubbed to `ruleset.default`.
  - Money-in credits, even a frozen account, and returns APPROVE ["NONE"].
  - Frozen → DECLINE ["ACCOUNT_FROZEN"].
  - Insufficient funds → DECLINE ["INSUFFICIENT_FUNDS"], with no facts.
  - APPROVE debits; HOLD reserves; DECLINE changes nothing.
  - Always set `balance_after` and `explanation`.
- Checks, starting from 80000:

  | Event | Result | `balance_after` |
  |---|---|---|
  | TRANSFER 15000 | APPROVE | 65000 |
  | SALARY_CREDIT 5000 | APPROVE | 70000 |
  | REMITTANCE_IN 1000 | APPROVE | 71000 |
  | TRANSFER 999999 | INSUFFICIENT_FUNDS | 71000 |

  - With a HOLD default, the amount is reserved.
  - **Rush:** 30 concurrent TRANSFER 10000 → seqs 2–9 APPROVE, the other 22 INSUFFICIENT_FUNDS, final balance 0. Identical over 10 runs.

**P6. Rule evaluator with fixture rules (Rule engine 14)**
- Build:
  - Rules come from `fixtures/compiled.json`, seeded with the Night 0 gold from RL p.8.
  - Drop disabled rules. Sort by (priority, id) in code-point order.
  - A matching rule appends its id; a matching `stop` rule breaks the loop.
  - `combine()`.
  - Operators per RL §1.4:
    - missing, null or wrong type → false, including `neq` and `not_in`;
    - `eq`/`neq` require the same type;
    - numeric operators need ints, never bools;
    - `in`/`not_in` need a list with same-type elements;
    - `contains_any`: NFC and lower case on both sides; `[]` is false; `""` matches any present string;
    - `all []` is true; `any []` is false.
  - Facts echo, and the explanation.
- Checks:
  - Operator truth tables. `is_new eq 1` is false.
  - Equal priority → id order.
  - A disabled rule is skipped and its facts are not echoed.
  - A RULES_UPDATE replaces the rules and keeps history.

**P7. Features and facts (Facts 18)**
- Build:
  - Window `t-W ≤ ts ≤ t`. "Minutes since" is the floor.
  - Null when the current event lacks the key. Past events without the key never count.
  - Distinct counts use (type, value).
  - "Latest" features take the single latest event.
  - Features by key (✚ = the current event counts):

    | Key | Features |
    |---|---|
    | account | bills_20m, cashouts_10m, cash_max_45m, out_cnt_60m, out_count_{10,15,20,25,30}m, out_sum_{15,30,60,90}m, out_sum_30m_inc✚, out_new_sum_90m, tr_max_60m, agents_90m✚, last_memo, last_out_memo, mins_since_out |
    | customer | cash_count_60m, cust_amt_60m, failed_25m, failed_logins_{20,30,45,60}m, devices_60m, mins_since_{device_change,fail,login,reset,sim_swap}, new_device, last_reset_method |
    | card | card_30m, card_cnt_5m, card_count_10m, card_txn_15m, card_max_30m, card_max_120m✚, small_card_10m |
    | device | dev_big_60m, dev_fail_30m, dev_people_60m |
    | payee | cp_senders_30m✚, senders_15m✚, senders_to_cp_60m✚, payers_60m |

  - The 8 built-in facts and the `event.*` whitelist.
- Checks:
  - **Night 0 7/7.** Seq 6 → HOLD, ACCOUNT_TAKEOVER, R-ATO-03, 65000, facts 15 / true / 0 / 2.
  - Unit tests for every feature: none, one, many, wrong key, out of window, edge (W in, W+1 out), current included or not, null key, mixed types, read after an update.

**P8. Pipeline, HOLD capacity, FREEZE**
- Build:
  - Steps 4, 5 and 6.
  - Capacity is counted per Dhaka (date, hour). Only a final HOLD consumes it, and it never comes back. When full: APPROVE ["HOLD_CAPACITY_EXCEEDED"], `matched_rules` kept.
  - FREEZE: when the final decision is DECLINE and a matched DECLINE rule has freeze, add the FREEZE action. The freeze is permanent.
- Checks, with capacity 1:
  - First HOLD → HOLD.
  - Second HOLD → capacity exceeded.
  - 00:05 → HOLD again.
  - Freeze → FREEZE action; the next money-out → ACCOUNT_FROZEN; a salary credit still credits.

**P9. Verdicts and INTERNAL (Consequences 12)**
- Build:
  - INTERNAL APPROVE credits the receiver at once. A held INTERNAL transfer credits the receiver only on LEGIT.
  - A verdict on an open HOLD: FRAUD releases it, LEGIT captures it.
  - FRAUD on any TRANSFER in history marks its payee as confirmed fraud.
  - Every other verdict case has no effect.
  - A verdict always returns ACK.
- Checks:
  - FRAUD on a HOLD → balance back to 80000. LEGIT → stays 65000.
  - INTERNAL: FRAUD and LEGIT both behave as above.
  - A repeated verdict, or a verdict on a non-HOLD, missing or future seq → no change.
  - `confirmed_fraud` is true on the next transfer to that payee.

**P10. LLM compiler (Rule engine 14, drives Facts 18)**
- Build:
  - `llm_compile(text)` reads env `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` (default Gemini).
  - Temperature 0 with a JSON schema.
  - All rules in parallel, 6 s timeout, global cache seeded from fixtures.
  - The prompt has the full keyword table, every RL §1.7 convention, and the Night 0 gold.
  - Undefined concepts → `UNDEFINED:<words>`.
  - Validator:
    - whitelisted ops;
    - depth ≤ 8;
    - enums;
    - `freeze` only with DECLINE;
    - unknown facts → `UNDEFINED`;
    - the N of a `_{N}m` keyword must appear in the text, otherwise retry once.
  - On failure: ACK, keep the compiled rules, and keep the previous ruleset if none compiled.
- Checks:
  - With an empty cache and the live LLM, Night 0 is still 7/7.
  - About 20 paraphrase goldens pass at 95% or more: outcome first or last, each boundary, `neq`, `not`, `is_missing`, `not_in`, typed string, empty list, Bangla `contains_any`, enum words, 5-level nesting, undefined concepts, freeze with stop or continue.
  - p95 under 5 s. A cache hit is under 50 ms.

**P11. Security and reliability**
- Build:
  - 1 MB body cap. No 500s, no stack traces.
  - Key only in env. `.env` is gitignored.
  - No eval or exec.
  - Pinned dependencies. No auth and no rate limit.
  - Clean up a session 10 min after SESSION_END, but keep `stored`.
  - Optional SQLite WAL append log with boot replay. This needs a volume.
- Checks:
  - 5 sessions, each with a 30-request rush, ooo and duplicates: all under 8 s and deterministic.
  - Fuzz of 1000 bodies → always 400 JSON.
  - A secret grep finds nothing.
  - (Optional) Kill and restart mid-night: the state survives.

**P12. Integration and deploy**
- Synthetic nights:
  - several sessions, and several accounts in one;
  - concurrent withdrawals;
  - duplicates and conflicts;
  - missing and late events;
  - several matching rules;
  - updates and failed compiles;
  - capacity;
  - freeze;
  - FRAUD and LEGIT;
  - INTERNAL;
  - a frozen account receiving money;
  - insufficient funds;
  - a feature read after an update.
- Deploy to Railway, Fly or a VPS, with 1 worker and no sleep.
- Gate:
  - Public `/health` → 200.
  - Night 0 7/7 at the URL.
  - The load test passes.
  - Before 10:00 PM: submit the URL, the repo (made public, or shared with the organizers) and the video.
  - No redeploy afterwards. Stay up until 12 Dec, 10:00 PM.

## 4. Test runner (`tests/runner.py`)
- Step format: `{id, phase, wave: seq|ooo|rush, send, expect:{status, body}}`. It also reads the Night 0 format.
- Comparison:
  - structural: key order is ignored, array order matters;
  - **types are strict** (`true ≠ 1`);
  - only the fields listed in `expect` are checked, and `explanation` is never checked.
- Report: one row per check, with id, phase, request, expected and actual values, PASS or FAIL, and the diff path. Ends with a summary line `N/M passed`. The exit code is non-zero on any failure.
- Usage: `python tests/runner.py [--url U] [--phase N | --night FILE]`. Unit tests: `pytest -q`.

## 5. Error contract
| Status | Code | When |
|---|---|---|
| 400 | MALFORMED_JSON | Not JSON, or not an object |
| 400 | MISSING_FIELD | A required field is absent or null |
| 400 | INVALID_FIELD | Wrong type or impossible value |
| 400 | UNKNOWN_TYPE | `type` is not one of the 15 |
| 400 | UNKNOWN_SESSION | No SESSION_START for this session |
| 400 | UNKNOWN_ACCOUNT | The account, or the INTERNAL payee, is unknown |
| 409 | PAYLOAD_MISMATCH | A known seq with a different payload (ignoring `received_at`) |
| 409 | STALE_SEQ | The seq was already given up |
| 422 | COMPILATION_FAILED | Never sent (we answer ACK instead) |

## 6. Marks coverage
| Dimension | Marks | Phases |
|---|---|---|
| Facts | 18 | P7, P10 |
| Rule engine | 14 | P6, P10 |
| Concurrency | 12 | P4, P5, P11 |
| Out-of-order | 12 | P4 |
| Consequences | 12 | P8, P9, P10 |
| Ledger | 10 | P5, P8, P9 |
| Idempotency | 9 | P4 |
| Validation | 7 | P2 |
| Isolation | 6 | P3, P5, P11 |

## 7. Assumptions (inferred, each isolated in one function)
1. `combine()`: the most severe decision wins; reasons are in evaluation order, de-duplicated.
2. `arm_gap_timer()`: one timer per missing seq, started when that seq blocks the queue.
3. `received_at` is excluded from the duplicate comparison.
4. The service never sends 422.
5. `received_at < ts` and an account/customer mismatch both give INVALID_FIELD.

## 8. Definition of done
- [ ] Gates P1–P12 are green.
- [ ] Night 0 passes 7/7 locally and at the URL.
- [ ] All 15 types are validated.
- [ ] Every operator and feature has unit tests.
- [ ] The 30-request burst is deterministic.
- [ ] Every request is under 8 s.
- [ ] No secrets in the repo, no 500s.
- [ ] Submitted before 10 PM and kept up for 48 h.

