"""NW-49: append-only SQLite log of processed events, replayed at boot so a restart keeps every night.

Processing is deterministic given the compile cache (also on disk), so replaying the processed
events in order rebuilds balances, holds, history and the exact stored answer bytes.
Set NW_DB="" to disable.
"""
import json
import logging
import os
import sqlite3
from pathlib import Path

log = logging.getLogger("nightwatch.persist")
_db = None


def _conn():
    global _db
    path = os.environ.get("NW_DB", str(Path(__file__).resolve().parent.parent / "data" / "nightwatch.db"))
    if not path:
        return None
    if _db is None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        _db.execute("PRAGMA journal_mode=WAL")
        _db.execute("PRAGMA synchronous=NORMAL")
        _db.execute("CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, sid TEXT, seq INTEGER, ev TEXT)")
    return _db


def record(sid, seq, ev):
    """seq 0 marks session creation (ev is its SESSION_START); others are processed events."""
    try:
        db = _conn()
        if db is not None:
            db.execute("INSERT INTO log (sid, seq, ev) VALUES (?, ?, ?)",
                       (sid, seq, json.dumps(ev, ensure_ascii=False)))
    except Exception as e:  # persistence must never fail a request
        log.warning("persist failed: %s", type(e).__name__)


async def replay():
    from .session import Session, dumps, payload_key, sessions
    db = _conn()
    if db is None:
        return 0
    n = 0
    for sid, seq, raw in db.execute("SELECT sid, seq, ev FROM log ORDER BY id").fetchall():
        ev = json.loads(raw)
        if seq == 0:
            if sid not in sessions:
                sessions[sid] = Session(sid, ev["config"])
            continue
        s = sessions.get(sid)
        if s is None or seq in s.stored:
            continue
        s.next_seq = seq
        try:
            body = dumps(await s._process(ev, seq))
        except Exception:  # same fallback as Session._drain
            body = dumps({"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
        s.stored[seq] = (payload_key(ev), 200, body)
        s.next_seq = seq + 1
        n += 1
    log.info("replayed %d events into %d sessions", n, len(sessions))
    return n
