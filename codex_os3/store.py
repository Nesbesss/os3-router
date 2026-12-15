"""SQLite state shared by worker and supervisor processes (WAL mode).
Stores metadata only (sizes, timings, tokens, tool names); message bodies go to
captures/ and only when captures are enabled."""
import json, os, sqlite3, threading, time

from . import config

DB = os.path.join(config.HOME, "state.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY, ts REAL, done_ts REAL, task TEXT, source TEXT, model TEXT,
  stream INT, tools INT, msgs INT, bytes INT, imgs INT, mode TEXT, status TEXT, error TEXT,
  result TEXT, calls TEXT, in_tok INT, cached_tok INT, out_tok INT, reason_tok INT, role TEXT, first_ts REAL);
CREATE INDEX IF NOT EXISTS req_ts ON requests(ts);
CREATE INDEX IF NOT EXISTS req_task ON requests(task);
CREATE TABLE IF NOT EXISTS limits (
  ts REAL, p_pct REAL, p_reset REAL, p_window INT, s_pct REAL, s_reset REAL, s_window INT, backend TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts REAL, task TEXT, source TEXT, kind TEXT, level TEXT, msg TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS ev_ts ON events(ts);
-- the --append-system-prompt text a Claude Code session started with (the application's tools), passed unchanged on
-- every resume so the session keeps its cache; a session without a row started in the old format (tools in its prompt)
CREATE TABLE IF NOT EXISTS thread_sys (thread TEXT PRIMARY KEY, sys TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, thread TEXT, hashes TEXT, used REAL);
-- (its own table: an older version inserts into `sessions` by position, so that table must keep its four columns
-- while old and new workers overlap during an update, and after a rollback)
CREATE TABLE IF NOT EXISTS session_anchor (key TEXT PRIMARY KEY, anchor TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
-- what a session was started with, to tell it what changed when a conversation continues under a new key: hashes of
-- the system message, the first message and each tool, plus the system message's text (the session's own transcript
-- holds the same text; it is deleted with the session)
CREATE TABLE IF NOT EXISTS session_meta (key TEXT PRIMARY KEY, meta TEXT, sys TEXT);
-- why a session ended (failed call, idle sweep), so the next fresh start under that key can say why
CREATE TABLE IF NOT EXISTS session_gone (key TEXT PRIMARY KEY, why TEXT, ts REAL);
"""

_local = threading.local()
_lock = threading.Lock()


def db():
    c = getattr(_local, "c", None)
    if c is None:
        os.makedirs(config.HOME, exist_ok=True)
        c = sqlite3.connect(DB, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        for attempt in range(20):  # supervisor, watchdog and workers may all open it at once
            try:
                c.execute("PRAGMA journal_mode=WAL")
                c.executescript(SCHEMA)
                cols = {r[1] for r in c.execute("PRAGMA table_info(requests)")}
                if "role" not in cols:  # databases from 0.1.0
                    c.execute("ALTER TABLE requests ADD COLUMN role TEXT")
                if "backend" not in {r[1] for r in c.execute("PRAGMA table_info(limits)")}:  # before 0.2.0
                    c.execute("ALTER TABLE limits ADD COLUMN backend TEXT DEFAULT 'codex'")
                if "anchor" in {r[1] for r in c.execute("PRAGMA table_info(sessions)")}:
                    # a pre-release build of 0.6.0 added it: older versions insert into `sessions` by position
                    c.execute("ALTER TABLE sessions DROP COLUMN anchor")
                if "first_ts" not in cols:  # before 0.6.0: when the first words of a streamed answer went out
                    c.execute("ALTER TABLE requests ADD COLUMN first_ts REAL")

                break
            except sqlite3.OperationalError:
                time.sleep(0.2 * (attempt + 1))
        _local.c = c
    return c


def _w(sql, args=()):
    with _lock:
        return db().execute(sql, args)


def q(sql, args=()):
    return [dict(r) for r in db().execute(sql, args).fetchall()]


# -- requests -----------------------------------------------------------------

def request_start(task, source, model, stream, tools, msgs, nbytes, role=None):
    return _w("INSERT INTO requests(ts,task,source,model,stream,tools,msgs,bytes,status,role) "
              "VALUES(?,?,?,?,?,?,?,?,'running',?)",
              (time.time(), task, source, model, int(stream), tools, msgs, nbytes, role)).lastrowid


def request_end(rid, **f):
    f.setdefault("done_ts", time.time())
    if isinstance(f.get("calls"), (list, tuple)):
        f["calls"] = json.dumps(f["calls"])
    keys = [k for k in f if k in ("done_ts", "imgs", "mode", "status", "error", "result", "calls", "model",
                                  "in_tok", "cached_tok", "out_tok", "reason_tok", "first_ts")]
    _w(f"UPDATE requests SET {','.join(k + '=?' for k in keys)} WHERE id=?",
       [f[k] for k in keys] + [rid])


def add_tokens(rid, usage):
    """Accumulate codex usage (several codex runs can serve one request)."""
    if not usage:
        return
    _w("UPDATE requests SET in_tok=COALESCE(in_tok,0)+?, cached_tok=COALESCE(cached_tok,0)+?, "
       "out_tok=COALESCE(out_tok,0)+?, reason_tok=COALESCE(reason_tok,0)+? WHERE id=?",
       (usage.get("input_tokens", 0), usage.get("cached_input_tokens", 0),
        usage.get("output_tokens", 0), usage.get("reasoning_output_tokens", 0), rid))


def add_limits(rl, backend="codex"):
    """Store a subscription's limit windows by their real length: the short one (e.g. 5 hours) in p_*, the long one
    (a week) in s_*. Plans differ: Plus has both, Max only a weekly window (sent as its "primary"), Free may have
    others, so the order the backend sends them in means nothing."""
    if not rl:
        return
    wins = []
    for w, default in ((rl.get("primary"), 300), (rl.get("secondary"), 10080)):
        if w and w.get("used_percent") is not None:
            wins.append(dict(w, window_minutes=w.get("window_minutes") or default))
    wins.sort(key=lambda w: w["window_minutes"])
    short = [w for w in wins if w["window_minutes"] < 3 * 1440]
    long_ = [w for w in wins if w["window_minutes"] >= 3 * 1440]
    p = short[0] if short else {}
    s = long_[-1] if long_ else (short[-1] if len(short) > 1 else {})
    _w("INSERT INTO limits VALUES(?,?,?,?,?,?,?,?)",
       (time.time(), p.get("used_percent"), p.get("resets_at"), p.get("window_minutes"),
        s.get("used_percent"), s.get("resets_at"), s.get("window_minutes"), backend))


def win_label(minutes, default):
    """A limit window's name from its length: "5-hour", "daily", "weekly", "monthly"."""
    if not minutes:
        return default
    if minutes < 1440:
        return f"{round(minutes / 60)}-hour"
    return "daily" if minutes < 3 * 1440 else "weekly" if minutes < 20 * 1440 else "monthly"


def latest_limits():
    """{backend: newest limits row}"""
    return {r["backend"] or "codex": r for r in
            q("SELECT l.* FROM limits l JOIN (SELECT COALESCE(backend,'codex') b, MAX(ts) t FROM limits "
              "GROUP BY b) m ON COALESCE(l.backend,'codex')=m.b AND l.ts=m.t")}


def event(kind, msg, task=None, source="router", level="info", data=None):
    _w("INSERT INTO events(ts,task,source,kind,level,msg,data) VALUES(?,?,?,?,?,?,?)",
       (time.time(), task, source, kind, level, msg, json.dumps(data) if data is not None else None))
    from . import report  # opt-in problem reports (does nothing unless the user said yes)
    report.maybe_send(kind, f"[{source}] {msg}", level)


# -- sessions (survive worker reloads) ----------------------------------------

def session_get(key):
    r = q("SELECT s.*, a.anchor FROM sessions s LEFT JOIN session_anchor a ON a.key = s.key WHERE s.key=?", (key,))
    return r[0] if r else None


def session_put(key, thread, hashes, anchor=None):
    _w("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)", (key, thread, json.dumps(hashes), time.time()))
    if anchor:
        _w("INSERT OR REPLACE INTO session_anchor VALUES(?,?)", (key, json.dumps(anchor)))
    else:
        _w("DELETE FROM session_anchor WHERE key=?", (key,))


def session_drop(key, why=None):
    _w("DELETE FROM sessions WHERE key=?", (key,))
    _w("DELETE FROM session_anchor WHERE key=?", (key,))
    _w("DELETE FROM session_meta WHERE key=?", (key,))
    if why:
        _w("INSERT OR REPLACE INTO session_gone VALUES(?,?,?)", (key, why, time.time()))


def session_gone(key):
    r = q("SELECT why FROM session_gone WHERE key=?", (key,))
    return r[0]["why"] if r else None


def session_meta_put(key, meta, sys):
    _w("INSERT OR REPLACE INTO session_meta VALUES(?,?,?)", (key, json.dumps(meta), sys))


def thread_sys_put(thread, text):
    """What a new Claude Code session got in --append-system-prompt: kept, never replaced, while it lives."""
    _w("INSERT OR IGNORE INTO thread_sys VALUES(?,?,?)", (thread, text, time.time()))
    _w("DELETE FROM thread_sys WHERE ts < ? AND thread NOT IN (SELECT thread FROM sessions WHERE thread IS NOT NULL)",
       (time.time() - 86400,))


def thread_sys(thread):
    """-> the text the session started with; None for one started in the old format, which resumes as before."""
    r = q("SELECT sys FROM thread_sys WHERE thread=?", (thread,))
    return r[0]["sys"] if r else None


def sessions_anchored():
    """Every session with a stored last reply and what it was started with, most recently used first."""
    return q("SELECT s.key, s.thread, s.hashes, s.used, a.anchor, m.meta, m.sys FROM sessions s "
             "JOIN session_anchor a ON a.key = s.key LEFT JOIN session_meta m ON m.key = s.key ORDER BY s.used DESC")


def sessions_stale(ttl):
    return q("SELECT * FROM sessions WHERE used < ?", (time.time() - ttl,))


# -- kv + housekeeping --------------------------------------------------------

def kv_get(k, default=None):
    r = q("SELECT v FROM kv WHERE k=?", (k,))
    return json.loads(r[0]["v"]) if r else default


def kv_set(k, v):
    _w("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v)))


def prune(days):
    cut = time.time() - days * 86400
    for t in ("requests", "limits", "events"):
        _w(f"DELETE FROM {t} WHERE ts < ?", (cut,))
    _w("DELETE FROM session_anchor WHERE key NOT IN (SELECT key FROM sessions)")  # (an older version drops sessions only)
    _w("DELETE FROM session_meta WHERE key NOT IN (SELECT key FROM sessions)")
    _w("DELETE FROM session_gone WHERE ts < ?", (time.time() - 86400,))
