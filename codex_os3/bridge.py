"""Connect via browser: the Agents page reaches the user's real OS3 through a small script running in his own
signed-in https://os3.rabbit.tech tab (the "bridge"), because OS3 answers /api/os3/* only with that browser's
sign-in cookie. The router never sees, stores or asks for the cookie or the sign-in token:

  * the bridge reads OS3 in the tab (the same routes the web app calls) and pushes the answers here;
  * it pulls the requests the page queued (changes only while "Allow changes" is on) and does them in the tab;
  * it is paired with a one-time code shown on the Agents page, and gets a session that lives only in memory.

The bridge talks to the router page with window.postMessage (the page relays to these routes), or, as a fallback,
with fetch straight from the OS3 tab; then only the exact origin https://os3.rabbit.tech is allowed (no wildcard).

Routes (after /api/):
  GET  agents/bridge          the page: state and pairing code                      (router page only)
  POST agents/bridge/code     the page: a new pairing code, forget the paired tab   (router page only)
  POST agents/bridge/pair     {code, origin}  -> {session, interval_ms}
  POST agents/bridge/sync     {session, rabbits?, connections?, results?, signed_out?} -> {writes, interval_ms}
  POST agents/bridge/bye      {session}       the OS3 tab is closing
"""
import hashlib, hmac, re, secrets, threading, time

from . import config
from .agents import BackendError

OS3_ORIGIN = "https://os3.rabbit.tech"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I/L
CODE_TTL_S = 600
MAX_TRIES = 5            # wrong codes before the code is replaced
STALE_S = 20.0           # no sync for this long: the OS3 tab is closed (or the computer slept); Safari can
                         # hold back a background tab for over 10 s, a closed tab says bye at once
INTERVAL_MS = 2500
WRITE_WAIT_S = 20.0      # how long a change waits for the tab to do it
READ_WAIT_S = 12.0
PUBLIC = ("agents/bridge/pair", "agents/bridge/sync", "agents/bridge/bye")   # what the OS3 tab may call itself
ID = r"[A-Za-z0-9_-]{1,64}"
# Everything the bridge may be asked to do, and nothing else (the bridge script holds the same list).
ALLOWED = (("GET", re.compile(r"/api/os3/rabbits")), ("GET", re.compile(r"/api/model-connections")),
           ("POST", re.compile(rf"/api/model-connections/{ID}/models")), ("POST", re.compile(r"/api/os3/rabbits")),
           ("PATCH", re.compile(rf"/api/os3/rabbits/{ID}")), ("DELETE", re.compile(rf"/api/os3/rabbits/{ID}")),
           ("POST", re.compile(rf"/api/os3/rabbits/{ID}/restore")))
SECRET_KEYS = {"accesstoken", "access_token", "idtoken", "id_token", "refreshtoken", "refresh_token", "token",
               "authorization", "cookie", "cookies", "set-cookie", "apikey", "api_key", "secret", "password"}
NOT_CONNECTED = "connect the OS3 tab first: Connect via browser on this page"
TAB_CLOSED = "the OS3 tab is not answering (closed, or the computer slept): open it and run the bridge again"
SIGNED_OUT = "OS3 says you are signed out in that tab: sign in at os3.rabbit.tech there, the bridge picks it up"

_cv = threading.Condition()
_s = {}


def _reset():
    _s.clear()
    _s.update(code=None, code_ts=0.0, tries=0, session=None, paired_at=None, last_sync=0.0, closed=False,
              signed_out=False, transport=None, rabbits=None, connections=None, fetched=0.0,
              queue=[], results={}, seq=0)


_reset()


def os3_origin(cfg=None):
    """The origin the bridge must run on: https://os3.rabbit.tech, or (tests and previews only) a fake OS3 on this
    computer named by agents_bridge_origin."""
    o = str((cfg if cfg is not None else config.load()).get("agents_bridge_origin") or OS3_ORIGIN).rstrip("/")
    if o == OS3_ORIGIN or re.fullmatch(r"http://(localhost|127\.0\.0\.1):\d{1,5}", o):
        return o
    return OS3_ORIGIN


def _hash(v):
    return hashlib.sha256(str(v).encode()).hexdigest()


def _norm_code(c):
    return re.sub(r"[^A-Z0-9]", "", str(c or "").upper())


def _new_code():
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    _s.update(code=raw[:4] + "-" + raw[4:], code_ts=time.time(), tries=0)
    return _s["code"]


def _code():
    if not _s["code"] or time.time() - _s["code_ts"] > CODE_TTL_S:
        _new_code()
    return _s["code"]


def _strip(obj, depth=0):
    """A copy without anything that looks like a credential: the bridge never sends one, and this makes sure
    nothing of the kind is kept, shown or exported even if an OS3 answer carried one."""
    if depth > 12:
        return None
    if isinstance(obj, dict):
        return {k: _strip(v, depth + 1) for k, v in obj.items()
                if not (isinstance(k, str) and k.lower() in SECRET_KEYS)}
    if isinstance(obj, list):
        return [_strip(v, depth + 1) for v in obj[:2000]]
    return obj


# -- state -----------------------------------------------------------------------

def state():
    if not _s["session"]:
        return "not_connected"
    if _s["closed"] or time.time() - _s["last_sync"] > STALE_S:
        return "tab_closed"
    if _s["signed_out"]:
        return "signed_out"
    return "connected"


def public_status(cfg=None):
    """What every router page may see: no code, no session."""
    origin = os3_origin(cfg)
    with _cv:
        return {"state": state(), "paired": bool(_s["session"]), "transport": _s["transport"],
                "last_seen": _s["last_sync"] or None, "fetched": _s["fetched"] or None,
                "os3_origin": origin, "interval_ms": INTERVAL_MS}


def page_status(cfg=None):
    """For the router page itself: the status plus the pairing code (pairing another tab replaces the current one)."""
    out = public_status(cfg)
    with _cv:
        out["code"] = _code()
        out["code_expires"] = _s["code_ts"] + CODE_TTL_S
    return out


def paired():
    return bool(_s["session"])


def fetched():
    return _s["fetched"]


# -- origins ---------------------------------------------------------------------

def via(path, origin, cfg, host=None):
    """Who calls a bridge route: "page" (the router's own page, or a program on this computer that sends no Origin),
    "os3" (the OS3 tab itself: exact origin, public routes only), or None = refuse."""
    if origin is None:
        return "page"
    if origin == os3_origin(cfg):
        return "os3" if path in PUBLIC else None
    m = re.fullmatch(r"http://(localhost|127\.0\.0\.1|\[::1\]):(\d{1,5})", origin)
    if m and int(m.group(2)) == int(cfg.get("port") or 0):
        return "page"
    m = re.fullmatch(r"http://(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})", origin)  # opened by its LAN address
    if m and cfg.get("allow_from") and host and origin == "http://" + host.strip() \
            and int(m.group(2)) == int(cfg.get("port") or 0) and config.allowed_addr(cfg, m.group(1)):
        return "page"
    return None


def cors_headers(who, cfg=None):
    return [("Access-Control-Allow-Origin", os3_origin(cfg)), ("Vary", "Origin")] if who == "os3" else [("Vary", "Origin")]


def preflight(path, origin, method, private_network=False, cfg=None):
    """Headers for an OPTIONS preflight, or None to refuse it. Only the public bridge routes, only POST, only from
    exactly https://os3.rabbit.tech: never a wildcard, never credentials."""
    allow = os3_origin(cfg)
    if path not in PUBLIC or origin != allow or (method or "").upper() != "POST":
        return None
    h = [("Access-Control-Allow-Origin", allow), ("Vary", "Origin"), ("Access-Control-Allow-Methods", "POST"),
         ("Access-Control-Allow-Headers", "Content-Type, X-Codex-OS3"), ("Access-Control-Max-Age", "600")]
    if private_network:  # Chrome's Private Network Access: a public https page asking a server on this computer
        h.append(("Access-Control-Allow-Private-Network", "true"))
    return h


# -- the bridge's routes ---------------------------------------------------------

def _session_ok(data):
    s = data.get("session")
    return isinstance(s, str) and _s["session"] is not None and hmac.compare_digest(_hash(s), _s["session"])


def pair(data, cfg=None):
    who = data.get("_via")
    if who not in ("page", "os3"):
        raise BackendError(403, "BAD_ORIGIN", "not allowed from here")
    if who == "page" and data.get("origin") != os3_origin(cfg):  # the page relays the origin it checked
        raise BackendError(403, "BAD_ORIGIN", f"the bridge must run in a {os3_origin(cfg)} tab")
    with _cv:
        cur = _code()
        if not hmac.compare_digest(_norm_code(data.get("code")), _norm_code(cur)):
            _s["tries"] += 1
            if _s["tries"] >= MAX_TRIES:
                _new_code()
                raise BackendError(403, "CODE_REPLACED", "too many wrong codes: the Agents page shows a new one")
            raise BackendError(403, "BAD_CODE", "that pairing code is wrong or old: copy the bridge again from "
                                                "the Agents page")
        session = secrets.token_urlsafe(24)
        _reset()
        _new_code()  # one-time: the used code is gone
        _s.update(session=_hash(session), paired_at=time.time(), last_sync=time.time(),
                  transport="postMessage" if who == "page" else "fetch")
        _cv.notify_all()
    from . import agents
    config.save({"agents_source": "bridge", "agents_allow_writes": False})  # a newly paired tab starts read-only
    agents.invalidate()
    return {"ok": True, "session": session, "interval_ms": INTERVAL_MS}


def _answer(x):
    if not isinstance(x, dict):
        return None
    st = x.get("status")
    if not isinstance(st, int) or isinstance(st, bool):
        return None
    return st, _strip(x.get("body"))


def sync(data):
    with _cv:
        if not _session_ok(data):
            raise BackendError(401, "NOT_PAIRED", "this bridge is not paired (the router restarted, or another tab "
                                                  "was paired): copy the bridge again from the Agents page")
        now = time.time()
        _s.update(last_sync=now, closed=False)
        signed_out = bool(data.get("signed_out"))
        for key in ("rabbits", "connections"):
            a = _answer(data.get(key))
            if a is None:
                continue
            st, body = a
            if 200 <= st < 300 and isinstance(body, dict):
                if key == "rabbits" and body != _s["rabbits"]:
                    _s["fetched"] = now
                _s[key] = body
            elif st in (0, 401) or 300 <= st < 400:
                signed_out = True
        _s["signed_out"] = signed_out
        for r in (data.get("results") or [])[:50]:
            a = _answer(r)
            rid = r.get("id") if isinstance(r, dict) else None
            if a is not None and isinstance(rid, str) and any(q["id"] == rid and q["sent"] for q in _s["queue"]):
                _s["results"][rid] = a
                _s["queue"] = [q for q in _s["queue"] if q["id"] != rid]
        out = []
        for q in _s["queue"]:
            if not q["sent"]:
                q["sent"] = now  # handed over once: a change is never sent twice
                out.append({"id": q["id"], "method": q["method"], "path": q["path"], "body": q["body"]})
        _cv.notify_all()
        st = state()
    return {"ok": True, "writes": out, "interval_ms": INTERVAL_MS, "state": st}


def bye(data):
    with _cv:
        if _session_ok(data):
            _s["closed"] = True
            _s["queue"] = [q for q in _s["queue"] if q["sent"]]
            _cv.notify_all()
    return {"ok": True}


def new_code():
    """Forget the paired tab (its session stops working) and show a fresh code."""
    with _cv:
        _reset()
        _new_code()
        _cv.notify_all()
    return page_status()


def drop_writes():
    """Allow changes was turned off: changes not yet handed to the tab are dropped."""
    with _cv:
        _s["queue"] = [q for q in _s["queue"] if q["sent"] or not is_write(q["method"], q["path"])]
        _cv.notify_all()


def is_write(method, path):
    return not (method == "GET" or (method == "POST" and path.endswith("/models")))


def allowed(method, path):
    return any(m == method and p.fullmatch(path) for m, p in ALLOWED)


def request(cfg, method, path, body=None):
    """(status, body) of an OS3 request done by the tab: reads come from what it pushed; the rest is queued for it
    and waited for. Raises BackendError when it can't be done."""
    if not allowed(method, path):
        raise BackendError(400, "NOT_ALLOWED", "the bridge does not do that request")
    with _cv:
        if not _s["session"]:
            raise BackendError(412, "NOT_CONNECTED", NOT_CONNECTED)
        st = state()
        if method == "GET":
            key = "rabbits" if path == "/api/os3/rabbits" else "connections"
            if st == "signed_out":
                raise BackendError(401, "SIGNED_OUT", SIGNED_OUT, signin=True)
            if _s[key] is None:
                if st == "tab_closed":
                    raise BackendError(503, "TAB_CLOSED", TAB_CLOSED)
                raise BackendError(503, "WAITING", "waiting for the first answer from the OS3 tab (a few seconds)")
            return 200, _s[key]
        if st == "tab_closed":
            raise BackendError(503, "TAB_CLOSED", TAB_CLOSED)
        if st == "signed_out":
            raise BackendError(401, "SIGNED_OUT", SIGNED_OUT, signin=True)
        write = is_write(method, path)
        if write and not cfg.get("_writes"):
            raise BackendError(403, "READ_ONLY", "read-only: turn on Allow changes on this page first")
        _s["seq"] += 1
        rid = "w%d-%s" % (_s["seq"], secrets.token_hex(4))
        _s["queue"].append({"id": rid, "method": method, "path": path, "body": body, "sent": 0.0})
        session = _s["session"]
        deadline = time.time() + (WRITE_WAIT_S if write else READ_WAIT_S)
        while rid not in _s["results"]:
            left = deadline - time.time()
            q = next((x for x in _s["queue"] if x["id"] == rid), None)
            if left <= 0 or _s["session"] != session or q is None:
                _s["queue"] = [x for x in _s["queue"] if x["id"] != rid]
                if q is not None and q["sent"]:
                    raise BackendError(504, "OUTCOME_UNKNOWN", "the OS3 tab took the request but did not answer in "
                                                               "time: check the list before trying again")
                raise BackendError(503, "TAB_CLOSED", TAB_CLOSED)
            _cv.wait(min(left, 1.0))
        return _s["results"].pop(rid)


def handle(method, path, data, cfg):
    """(status, body) for the agents/bridge routes. Raises BackendError."""
    if method == "POST" and path in PUBLIC:
        if path == "agents/bridge/pair":
            return 200, pair(data, cfg)
        return 200, {"agents/bridge/sync": sync, "agents/bridge/bye": bye}[path](data)
    if data.get("_via") != "page":
        raise BackendError(403, "BAD_ORIGIN", "not allowed from here")
    if method == "GET" and path == "agents/bridge":
        return 200, page_status(cfg)
    if method == "POST" and path == "agents/bridge/code":
        return 200, new_code()
    return 404, {"error": f"unknown endpoint {method} /api/{path}"}
