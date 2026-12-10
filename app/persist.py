"""SQLite event log with response bytes and ruleset changes for replay on restart."""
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
        db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS log (
                id INTEGER PRIMARY KEY, sid TEXT, seq INTEGER, ev TEXT,
                status INTEGER, body BLOB, ruleset TEXT
            )
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(log)")}
        for name, kind in (("status", "INTEGER"), ("body", "BLOB"), ("ruleset", "TEXT")):
            if name not in columns:
                db.execute(f"ALTER TABLE log ADD COLUMN {name} {kind}")
        _db = db
    return _db


def record(sid, seq, ev, status, body, ruleset):
    try:
        db = _conn()
        if db is not None:
            compiled = json.dumps(ruleset, ensure_ascii=False) if ruleset is not None else None
            db.execute("INSERT INTO log (sid, seq, ev, status, body, ruleset) VALUES (?, ?, ?, ?, ?, ?)",
                       (sid, seq, json.dumps(ev, ensure_ascii=False), status, body, compiled))
    except Exception as e:  # persistence must never fail a request
        log.warning("persist failed: %s", type(e).__name__)


async def replay():
    from .compiler import compile_ruleset
    from .session import ACK, Session, dumps, payload_key, rules_from_event, sessions
    db = _conn()
    if db is None:
        return 0
    n = 0
    rows = db.execute("SELECT id, sid, seq, ev, status, body, ruleset FROM log ORDER BY id").fetchall()
    for row_id, sid, seq, raw, status, body, saved_ruleset in rows:
        if seq == 0:
            # Old logs wrote a creation marker before committing the start event.
            continue
        ev = json.loads(raw)
        if sid not in sessions:
            if seq != 1 or ev["type"] != "SESSION_START":
                continue
            sessions[sid] = Session(sid, ev["config"])
        s = sessions[sid]
        if seq in s.stored:
            continue
        compiled = json.loads(saved_ruleset) if saved_ruleset is not None else None
        if status is None:
            # Legacy rows lack compile results and response bytes. Rebuild them from the cache.
            source = rules_from_event(ev)
            if source is not None:
                compiled = await compile_ruleset(source)
            status, body = s._process(ev, seq, compiled)
            if status == 422:  # the old service acknowledged failed compiles
                status, body = 200, dumps(ACK)
            if compiled is not None:
                saved_ruleset = json.dumps(compiled, ensure_ascii=False)
            db.execute("UPDATE log SET status = ?, body = ?, ruleset = ? WHERE id = ?",
                       (status, body, saved_ruleset, row_id))
        else:
            s._process(ev, seq, compiled)
        s.stored[seq] = (payload_key(ev), status, body)
        s.next_seq = seq + 1
        n += 1
    log.info("replayed %d events into %d sessions", n, len(sessions))
    return n
