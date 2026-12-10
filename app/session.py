"""Per-night state, ordering, idempotency and gap handling (PS §6, §8.4)."""
import asyncio
import json
import logging
from dataclasses import dataclass

from . import compiler, ledger, persist
from .keywords import MONEY_IN, MONEY_OUT
from .validate import parse_ts, validate

log = logging.getLogger("nightwatch.session")
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
FORCE_AFTER_S = 6.5  # leave time to drain the queue and send the response before 8 s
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


def rules_from_event(ev):
    if ev["type"] == "SESSION_START":
        return ev["config"]["rules"]
    if ev["type"] == "RULES_UPDATE":
        return ev["rules"]
    return None


@dataclass
class Pending:
    key: str
    event: dict
    response: asyncio.Future
    cutoff: asyncio.TimerHandle
    compilation: asyncio.Task | None


class Session:
    def __init__(self, sid, config):
        self.sid = sid
        self.accounts = {a["account_id"]: ledger.Account(a["customer_id"], a["balance"])
                         for a in config["accounts"]}
        self.hold_capacity = config["hold_capacity_per_hour"]
        self.gap_timeout = config["gap_timeout_ms"] / 1000
        self.ruleset = compiler.empty_ruleset(config["rules"])
        self.next_seq = 1
        self.stored = {}      # seq -> (payload_key, status, body bytes)
        self.buffer = {}      # seq -> Pending
        self.history = []     # (event, ts) in seq order
        self.by_seq = {}      # seq -> processed event
        self.holds = {}       # seq -> Hold (final HOLDs only)
        self.hold_used = {}   # (date, hour) -> holds used
        self.fraud_payees = set()
        self._gap_timer = None

    # --- arrival ---------------------------------------------------------------------------
    async def submit(self, seq, key, ev, arrived_at):
        hit = self.stored.get(seq)
        if hit is not None:
            return (hit[1], hit[2]) if hit[0] == key else err(409, "PAYLOAD_MISMATCH")
        pending = self.buffer.get(seq)
        if pending is not None:
            if pending.key != key:
                return err(409, "PAYLOAD_MISMATCH")
            return await asyncio.shield(pending.response)
        if seq < self.next_seq:
            return err(409, "STALE_SEQ")
        loop = asyncio.get_running_loop()
        response = loop.create_future()
        cutoff = loop.call_at(arrived_at + FORCE_AFTER_S, self._drain, seq)
        raw = rules_from_event(ev)
        compilation = None
        if raw is not None:
            compilation = loop.create_task(compiler.compile_ruleset(raw))
            compilation.add_done_callback(self._compilation_done)
        self.buffer[seq] = Pending(key, ev, response, cutoff, compilation)
        self._drain()
        return await asyncio.shield(response)

    # --- ordering --------------------------------------------------------------------------
    def _compilation_done(self, task):
        if not task.cancelled() and task.exception() is not None:
            log.error("ruleset compilation failed", exc_info=task.exception())
        self._drain()

    def _drain(self, force_through=0):
        """Commit ready events in order. At a cutoff, skip gaps and fail unfinished compiles."""
        while self.buffer:
            if self.next_seq not in self.buffer:
                first = min(self.buffer)
                if first > force_through:
                    self._arm_gap()
                    return
                self.next_seq = first
            self._cancel_gap()
            seq = self.next_seq
            pending = self.buffer[seq]
            task = pending.compilation
            compiled = None
            if task is not None:
                if not task.done():
                    if seq > force_through:
                        return
                    task.cancel()
                elif not task.cancelled() and task.exception() is None:
                    compiled = task.result()

            status, body = self._process(pending.event, seq, compiled)
            self.stored[seq] = (pending.key, status, body)
            persist.record(self.sid, seq, pending.event, status, body, compiled)
            del self.buffer[seq]
            self.next_seq = seq + 1
            pending.cutoff.cancel()
            pending.response.set_result((status, body))

    def _arm_gap(self):
        if self._gap_timer is None:
            loop = asyncio.get_running_loop()
            self._gap_timer = loop.call_later(self.gap_timeout, self._skip_gap)

    def _cancel_gap(self):
        if self._gap_timer is not None:
            self._gap_timer.cancel()
            self._gap_timer = None

    def _skip_gap(self):
        self._gap_timer = None
        self.next_seq = min(self.buffer)
        self._drain()

    # --- processing (called in seq order only) ------------------------------------------------
    def _process(self, ev, seq, compiled):
        t = parse_ts(ev["ts"])
        typ = ev["type"]
        try:
            if typ in ("SESSION_START", "RULES_UPDATE"):
                if compiled is None:
                    if typ == "SESSION_START":
                        self.ruleset = compiler.empty_ruleset(ev["config"]["rules"])
                    log.warning("session %s: %s failed to compile at seq=%s", self.sid, typ, seq)
                    return err(422, "COMPILATION_FAILED")
                self.ruleset = compiled
            elif typ in MONEY_IN or typ in MONEY_OUT:
                return 200, dumps(ledger.money_event(self, ev, seq, t))
            elif typ == "ANALYST_VERDICT":
                ledger.verdict(self, ev)
            elif typ == "SESSION_END":
                asyncio.get_running_loop().call_later(CLEANUP_AFTER_S, self._free)
        except Exception:  # keep the queue moving on unexpected processing errors
            log.exception("processing failed seq=%s", seq)
        finally:
            self.history.append((ev, t))
            self.by_seq[seq] = ev
        return 200, dumps(ACK)

    def _free(self):
        """Drop working state; `stored` and accounts stay so late duplicates still replay."""
        if self.buffer:
            asyncio.get_running_loop().call_later(CLEANUP_AFTER_S, self._free)
            return
        self.history, self.by_seq, self.holds = [], {}, {}


async def handle(ev, arrived_at=None):
    """Return (status, body bytes) for one parsed request body."""
    if arrived_at is None:
        arrived_at = asyncio.get_running_loop().time()
    code = validate(ev, sessions)
    if code:
        return err(400, code)
    sid = ev["session_id"]
    if sid not in sessions:  # only SESSION_START passes validation without a session
        # no await between the check and the insert, so concurrent starts create one session
        sessions[sid] = Session(sid, ev["config"])
    return await sessions[sid].submit(ev["seq"], payload_key(ev), ev, arrived_at)
