"""Per-night state, ordering, idempotency and gap handling (PS §6, §8.4)."""
import asyncio
import json
import logging

from . import compiler, ledger, persist
from .keywords import MONEY_IN, MONEY_OUT
from .validate import parse_ts, validate

log = logging.getLogger("nightwatch.session")
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
FORCE_AFTER_S = 6.5   # a waiting request forces give-up of missing seqs so it answers in < 8 s
ANSWER_LIMIT_S = 7.6
LATE_FILL_ROUNDS = 3  # extra compile budgets for rules that failed
CLEANUP_AFTER_S = 600  # NW-47: free per-night working state 10 min after SESSION_END

sessions = {}


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def err(status, code):
    return status, dumps({"error": code})


def payload_key(ev):
    """Duplicate identity: the whole event except received_at (assumption A3)."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Session:
    def __init__(self, sid, config):
        self.sid = sid
        self.accounts = {a["account_id"]: ledger.Account(a["customer_id"], a["balance"])
                         for a in config["accounts"]}
        self.hold_capacity = config["hold_capacity_per_hour"]
        self.gap_timeout = config["gap_timeout_ms"] / 1000
        self.ruleset = {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
        self.next_seq = 1
        self.stored = {}      # seq -> (payload_key, status, body bytes)
        self.buffer = {}      # seq -> (payload_key, event, future)
        self.given_up = []    # [lo, hi) seq ranges given up; ranges, so a huge seq costs O(1)
        self.history = []     # (event, ts) in seq order
        self.by_seq = {}      # seq -> processed event
        self.holds = {}       # seq -> Hold (final HOLDs only)
        self.hold_used = {}   # (date, hour) -> holds used
        self.fraud_payees = set()
        self._drain_task = None
        self._gap_task = None
        self._fill_task = None

    # --- arrival ---------------------------------------------------------------------------
    async def submit(self, seq, key, ev):
        hit = self.stored.get(seq)
        if hit is not None:
            return (hit[1], hit[2]) if hit[0] == key else err(409, "PAYLOAD_MISMATCH")
        pending = self.buffer.get(seq)
        if pending is not None:
            if pending[0] != key:
                return err(409, "PAYLOAD_MISMATCH")
            return await self._await(pending[2], seq)
        if seq < self.next_seq or any(lo <= seq < hi for lo, hi in self.given_up):
            return err(409, "STALE_SEQ")
        fut = asyncio.get_running_loop().create_future()
        self.buffer[seq] = (key, ev, fut)
        self._kick()
        return await self._await(fut, seq)

    async def _await(self, fut, seq):
        try:
            return await asyncio.wait_for(asyncio.shield(fut), FORCE_AFTER_S)
        except asyncio.TimeoutError:
            self._give_up_below(seq)
            return await asyncio.wait_for(asyncio.shield(fut), ANSWER_LIMIT_S - FORCE_AFTER_S)

    # --- ordering --------------------------------------------------------------------------
    def _kick(self):
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = asyncio.ensure_future(self._drain())

    async def _drain(self):
        while True:
            for lo, hi in sorted(self.given_up):  # sorted, so chained ranges are all skipped
                if lo <= self.next_seq < hi:
                    self.next_seq = hi
            self.given_up = [r for r in self.given_up if r[1] > self.next_seq]
            item = self.buffer.get(self.next_seq)
            if item is None:
                break
            self._cancel_gap()
            seq = self.next_seq
            key, ev, fut = item
            try:
                status, body = 200, dumps(await self._process(ev, seq))
            except Exception:  # never leave a request unanswered
                log.exception("processing failed seq=%s", seq)
                status, body = 200, dumps(ACK)
            self.stored[seq] = (key, status, body)
            persist.record(self.sid, seq, ev)
            del self.buffer[seq]
            self.next_seq = seq + 1
            if not fut.done():
                fut.set_result((status, body))
        if self.buffer:
            self._arm_gap()

    def _arm_gap(self):
        """Assumption A2: wait gap_timeout once, then give up every missing seq below the lowest buffered."""
        if self._gap_task is None or self._gap_task.done():
            self._gap_task = asyncio.ensure_future(self._gap_wait(self.next_seq))

    def _cancel_gap(self):
        if self._gap_task is not None and not self._gap_task.done():
            self._gap_task.cancel()
        self._gap_task = None

    async def _gap_wait(self, blocked_seq):
        await asyncio.sleep(self.gap_timeout)
        self._gap_task = None
        if not self.buffer or self.next_seq in self.buffer:
            return
        if self.next_seq == blocked_seq:
            self._give_up_below(min(self.buffer))
        else:  # the queue moved and blocked on a new gap: wait for that one too
            self._arm_gap()

    def _give_up_below(self, seq):
        lo = self.next_seq  # seqs below next_seq are already stored or stale
        for b in sorted(x for x in self.buffer if lo <= x < seq) + [seq]:
            if lo < b:
                self.given_up.append((lo, b))
            lo = b + 1
        self._kick()

    # --- processing (called in seq order only) ------------------------------------------------
    async def _process(self, ev, seq):
        t = parse_ts(ev["ts"])
        typ = ev["type"]
        try:
            if typ == "SESSION_START":
                self.ruleset, failed = await compiler.compile_ruleset(ev["config"]["rules"])
                if failed:
                    log.warning("session %s: %d rule(s) failed to compile", self.sid, failed)
                    self._late_fill(ev["config"]["rules"], len(self.ruleset["rules"]))
                return ACK
            if typ == "RULES_UPDATE":
                new, failed = await compiler.compile_ruleset(ev["rules"])
                if failed and not new["rules"]:
                    log.warning("session %s: update failed to compile, keeping previous rules", self.sid)
                else:
                    self.ruleset = new
                if failed:
                    self._late_fill(ev["rules"], len(new["rules"]) if self.ruleset is new else 0)
                return ACK
            if typ in MONEY_IN or typ in MONEY_OUT:
                return ledger.money_event(self, ev, seq, t)
            if typ == "ANALYST_VERDICT":
                ledger.verdict(self, ev)
            if typ == "SESSION_END":
                asyncio.get_running_loop().call_later(CLEANUP_AFTER_S, self._free)
            return ACK
        finally:
            self.history.append((ev, t))
            self.by_seq[seq] = ev


    def _late_fill(self, raw, have):
        """Keep compiling rules that missed the budget; once they compile, swap the fuller ruleset in,
        unless a newer RULES_UPDATE replaced it meanwhile. Events in between used the partial rules."""
        target = self.ruleset
        if self._fill_task is not None:
            self._fill_task.cancel()  # a newer ruleset supersedes the old fill

        async def fill():
            nonlocal target, have
            for _ in range(LATE_FILL_ROUNDS):
                new, failed = await compiler.compile_ruleset(raw)
                if self.ruleset is not target:
                    return
                if len(new["rules"]) > have:
                    self.ruleset = target = new
                    have = len(new["rules"])
                    log.info("session %s: late compile added rules", self.sid)
                if not failed:
                    return
        self._fill_task = asyncio.ensure_future(fill())

    def _free(self):
        """Drop working state; `stored` and accounts stay so late duplicates still replay."""
        self._cancel_gap()
        if self._fill_task is not None:
            self._fill_task.cancel()
        self.buffer, self.history, self.by_seq, self.holds = {}, [], {}, {}


async def handle(ev):
    """Return (status, body bytes) for one parsed request body."""
    code = validate(ev, sessions)
    if code:
        return err(400, code)
    sid = ev["session_id"]
    if sid not in sessions:  # only SESSION_START passes validation without a session
        # no await between the check and the insert, so concurrent starts create one session
        sessions[sid] = Session(sid, ev["config"])
        persist.record(sid, 0, ev)
    return await sessions[sid].submit(ev["seq"], payload_key(ev), ev)
