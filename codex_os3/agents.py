"""Agent manager: the user's OS3 agents (rabbits) through the routes the OS3 desktop app itself uses.

The desktop app (0.1.30) is the OS3 web app in a window; its settings talk to the OS3 server with the user's
sign-in token:
  GET    /api/os3/rabbits                      the list: {rabbitsMode, rabbits, defaultRabbit, rabbitHoles}
  POST   /api/os3/rabbits                      create
  PATCH  /api/os3/rabbits/<id>                 change (the whole editable form plus `version`; 409 RABBIT_CHANGED
                                               when someone changed it first); `default` is the main rabbit
  DELETE /api/os3/rabbits/<id>                 delete;  POST /api/os3/rabbits/<id>/restore  undo it
  GET    /api/model-connections                the model keys an agent can run on
  POST   /api/model-connections/<id>/models    the models of one key
The server pushes `rabbits.changed` on the app's socket; here the page polls the router, which asks the server at
most every POLL_S seconds and answers "unchanged" by a revision hash.

Sign-in: the web app reads its token from GET <origin>/api/auth/token ({"accessToken": "..."}, same-origin cookie
session) and then sends only `Authorization: Bearer <token>`; no CSRF header. The user pastes that token into the
page (agents/connect); it is kept only in config.json (mode 600) and never sent back, logged or put in an error.
Against the real OS3 the page starts read-only: writes are refused until the user turns on "Allow changes".
"""
import base64, hashlib, json, re, threading, time, urllib.error, urllib.parse, urllib.request

from . import config, images

POLL_S = 2.0
TIMEOUT_S = 15
NAME_MAX = 40          # longer names are cut by the app's own form
TEXT_MAX = 20000
ROLES = ("conversation", "agent")   # the two model rows of the app's per-rabbit "models" block
# the fields the app's editor sends back on every change (SettingsRabbitsRabbitEditor)
FORM = ("name", "color", "mascot", "prompt", "description", "skills")
FORM_OPTIONAL = ("personality", "models", "apps", "appsOff")
EDITABLE = {"name", "prompt", "description", "models", "color"}
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
TOKEN_PATH = "/api/auth/token"   # where a signed-in browser gets the token: {"accessToken": "..."}
TOKEN_RE = re.compile(r"[\x21-\x7e]{8,8192}")   # printable, no spaces: nothing that could split a header
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
WRITES = ("agents/create", "agents/update", "agents/delete", "agents/restore")
SIGNIN_REFUSED = "OS3 refused the sign-in token: it is wrong or expired. Paste a new one."
READ_ONLY = "read-only: your real OS3 agents can't be changed until you turn on Allow changes on this page"


class BackendError(Exception):
    def __init__(self, status, code, message, signin=False):
        super().__init__(message)
        self.status, self.code, self.message, self.signin = status, code, message, signin


def base_url(cfg):
    return (cfg.get("agents_url") or "https://os3.rabbit.tech").rstrip("/")


def configured(cfg):
    if cfg.get("_source") == "bridge":
        from . import bridge
        return bridge.paired()
    return bool(cfg.get("agents_token"))


def _scrub(text, *tokens):
    text = str(text)
    for t in tokens:
        if isinstance(t, str) and t:
            text = text.replace(t, "[token]")
    return text


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of following them: following would send the sign-in token to the address named."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _error(status, err, reason, token):
    """The BackendError for an OS3 error answer (err: its JSON body, or anything else)."""
    if status == 0 or 300 <= status < 400:
        return BackendError(401, "REDIRECTED", "OS3 sent the request on to another page (usually its sign-in page) "
                                               "instead of answering: the sign-in is wrong or expired", signin=True)
    if not isinstance(err, dict):
        err = {}
    msg = err.get("error") if isinstance(err.get("error"), str) else None
    err = err.get("error") if isinstance(err.get("error"), dict) else err
    code = str(err.get("code") or "HTTP_%d" % status)
    if status == 401:
        return BackendError(401, code, SIGNIN_REFUSED, signin=True)
    return BackendError(status, code, _scrub(str(err.get("message") or msg or reason or
                                                "OS3 refused the request")[:300], token))


def _call(cfg, method, path, body=None):
    if cfg.get("_source") == "bridge":  # done in the user's own signed-in OS3 tab (bridge.py)
        from . import bridge
        status, out = bridge.request(cfg, method, path, body)
        if not 200 <= status < 300:
            raise _error(status, out, None, "")
        return out if isinstance(out, dict) else {}
    token = cfg.get("agents_token") or ""
    if not token:
        raise BackendError(412, "NOT_CONNECTED", "the router has no OS3 sign-in to manage agents with")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base_url(cfg) + path, data=data, method=method, headers=headers)
    try:
        with _opener.open(req, timeout=TIMEOUT_S) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        err = {}
        if not 300 <= e.code < 400:
            try:
                err = json.loads(e.read() or b"{}")
            except ValueError:
                err = {}
        raise _error(e.code, err, e.reason, token)
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise BackendError(502, "UNREACHABLE", f"could not reach OS3: {type(reason).__name__}")
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        raise BackendError(502, "BAD_RESPONSE", "OS3 answered with something that is not JSON")


def _rpath(agent_id):
    if not ID_RE.fullmatch(str(agent_id or "")):
        raise BackendError(400, "INVALID_REQUEST", "bad agent id")
    return "/api/os3/rabbits/" + urllib.parse.quote(agent_id, safe="")


# -- the list, shared by every open page ----------------------------------------

_lock = threading.Lock()
_cache = {"ts": 0.0, "key": None, "view": None, "rev": None}


def _view(raw):
    rabbits = [r for r in (raw.get("rabbits") or []) if isinstance(r, dict)]
    return {"rabbitsMode": bool(raw.get("rabbitsMode", True)),
            "defaultRabbit": dict(raw.get("defaultRabbit") or {}, id="default"),
            "rabbits": rabbits,
            "teams": [h for h in (raw.get("rabbitHoles") or []) if isinstance(h, dict)]}


def snapshot(cfg, fresh=False):
    """{rev, fetched, view}: at most one OS3 read per POLL_S for all pages together."""
    if cfg.get("_source") == "bridge":  # the tab pushes every 2.5 s: its last answer is the list
        from . import bridge
        view = _view(_call(cfg, "GET", "/api/os3/rabbits"))
        rev = hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()[:16]
        return {"rev": rev, "fetched": bridge.fetched(), "view": view}
    key = (base_url(cfg), hashlib.sha256((cfg.get("agents_token") or "").encode()).hexdigest())
    with _lock:
        if not fresh and _cache["key"] == key and _cache["view"] is not None and time.time() - _cache["ts"] < POLL_S:
            return {"rev": _cache["rev"], "fetched": _cache["ts"], "view": _cache["view"]}
    view = _view(_call(cfg, "GET", "/api/os3/rabbits"))
    rev = hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()[:16]
    with _lock:
        _cache.update(ts=time.time(), key=key, view=view, rev=rev)
    return {"rev": rev, "fetched": _cache["ts"], "view": view}


def invalidate():
    with _lock:
        _cache["ts"] = 0.0


def _find(view, agent_id):
    if agent_id == "default":
        return view["defaultRabbit"]
    return next((r for r in view["rabbits"] if r.get("id") == agent_id), None)


# -- checks on what the page sends ---------------------------------------------

def clean_models(value):
    """None (= same as the main rabbit) or {role: {connectionId, model[, effort]}} for the app's two roles."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise BackendError(400, "INVALID_REQUEST", "models must be an object or null")
    out = {}
    for role, m in value.items():
        if role not in ROLES:
            raise BackendError(400, "INVALID_REQUEST", f"unknown model role {role!r}")
        if m is None:
            continue
        if not isinstance(m, dict) or not isinstance(m.get("connectionId"), str) or not m["connectionId"] \
                or not isinstance(m.get("model"), str) or not m["model"].strip():
            raise BackendError(400, "INVALID_REQUEST", f"{role}: pick a key and a model")
        e = {"connectionId": m["connectionId"][:128], "model": m["model"].strip()[:200]}
        if isinstance(m.get("effort"), str) and m["effort"]:
            e["effort"] = m["effort"][:32]
        out[role] = e
    return out or None


def _clean_changes(data):
    ch = {k: v for k, v in (data or {}).items() if k in EDITABLE}
    if "name" in ch:
        ch["name"] = str(ch["name"] or "").strip()
        if not 1 <= len(ch["name"]) <= NAME_MAX:
            raise BackendError(400, "INVALID_REQUEST", f"a name is 1 to {NAME_MAX} characters")
    for k in ("prompt", "description"):
        if k in ch:
            ch[k] = str(ch[k] or "")
            if len(ch[k]) > TEXT_MAX:
                raise BackendError(400, "INVALID_REQUEST", f"{k} is too long")
    if "color" in ch:
        ch["color"] = str(ch["color"] or "default")[:32]
    if "models" in ch:
        ch["models"] = clean_models(ch["models"])
    return ch


# -- actions --------------------------------------------------------------------

def create(cfg, data):
    ch = _clean_changes(data)
    if "name" not in ch:
        raise BackendError(400, "INVALID_REQUEST", "a new agent needs a name")
    body = {"name": ch["name"], "color": ch.get("color", "default"), "mascot": None,
            "prompt": ch.get("prompt", ""), "skills": None, "description": ch.get("description", "")}
    if ch.get("models"):
        body["models"] = ch["models"]
    out = _call(cfg, "POST", "/api/os3/rabbits", body)
    invalidate()
    return out


def update(cfg, agent_id, data, version=None):
    """Change some fields. Like the app, send the agent's whole form with the change on top and the version it
    was read at, so a change made elsewhere in the meantime is refused (409 RABBIT_CHANGED) instead of lost."""
    ch = _clean_changes(data)
    if not ch:
        raise BackendError(400, "INVALID_REQUEST", "nothing to change")
    path = _rpath(agent_id)
    cur = _find(snapshot(cfg, fresh=True)["view"], agent_id)
    if cur is None:
        raise BackendError(404, "NOT_FOUND", "no such agent (it may have been deleted)")
    if agent_id == "default":  # the main rabbit: name and colour only, as in the app
        if set(ch) - {"name", "color"}:
            raise BackendError(400, "INVALID_REQUEST", "the main rabbit's instructions and models are set in OS3 itself")
        body = {"name": cur.get("name"), "color": cur.get("color"), "mascot": cur.get("mascot")}
        body.update(ch)
    else:
        body = {k: cur.get(k) for k in FORM}
        body.update({k: cur[k] for k in FORM_OPTIONAL if k in cur})
        body.update(ch)
        if "models" in body and body["models"] is None and not cur.get("models"):
            body.pop("models")
        v = version if version is not None else cur.get("version")
        if v is not None:
            body["version"] = v
    out = _call(cfg, "PATCH", path, body)
    invalidate()
    return out


def delete(cfg, agent_id, confirm):
    """Delete only when `confirm` is the agent's current name: the page asks the user to type it."""
    if agent_id == "default":
        raise BackendError(400, "INVALID_REQUEST", "the main rabbit cannot be deleted")
    path = _rpath(agent_id)
    cur = _find(snapshot(cfg, fresh=True)["view"], agent_id)
    if cur is None:
        raise BackendError(404, "NOT_FOUND", "no such agent (it may have been deleted)")
    if not isinstance(confirm, str) or confirm.strip() != (cur.get("name") or ""):
        raise BackendError(400, "CONFIRM_MISMATCH", "type the agent's name to confirm the delete")
    _call(cfg, "DELETE", path)
    invalidate()
    return {"ok": True, "id": agent_id, "name": cur.get("name")}


def restore(cfg, agent_id):
    if agent_id == "default":
        raise BackendError(400, "INVALID_REQUEST", "the main rabbit is never deleted")
    out = _call(cfg, "POST", _rpath(agent_id) + "/restore", {})
    invalidate()
    return out


def connections(cfg):
    raw = _call(cfg, "GET", "/api/model-connections")
    out = []
    for c in raw.get("connections") or []:
        if isinstance(c, dict) and c.get("id"):
            out.append({"id": c["id"], "name": c.get("name") or c["id"], "provider": c.get("provider"),
                        "model": c.get("model")})
    return {"connections": out}


def connection_models(cfg, connection_id):
    if not ID_RE.fullmatch(str(connection_id or "")):
        raise BackendError(400, "INVALID_REQUEST", "bad key id")
    raw = _call(cfg, "POST", "/api/model-connections/" + urllib.parse.quote(connection_id, safe="") + "/models", {})
    models = []
    for m in raw.get("models") or []:
        mid = m.get("id") if isinstance(m, dict) else m
        if isinstance(mid, str) and mid and mid != images.MODEL:  # (makes images only: no agent can run on it)
            models.append({"id": mid, "name": (m.get("name") if isinstance(m, dict) else None) or mid,
                           "efforts": (m.get("efforts") if isinstance(m, dict) else None) or []})
    return {"models": models}


# -- the connection: the user's real OS3, or the demo server of a preview ---------------

def demo_available(cfg):
    return bool(cfg.get("agents_demo_url"))


def source(cfg):
    """demo (the preview's fake OS3), bridge (the user's own OS3 tab, bridge.py) or os3 (a pasted sign-in token)."""
    if cfg.get("agents_source") == "bridge":
        return "bridge"
    return "demo" if cfg.get("agents_source") == "demo" and demo_available(cfg) else "os3"


def effective(cfg):
    """cfg with agents_url/agents_token of the server the page shows, and whether it may change agents there."""
    if source(cfg) == "bridge":
        return dict(cfg, agents_url="https://os3.rabbit.tech", agents_token="", _source="bridge",
                    _writes=bool(cfg.get("agents_allow_writes")))
    if source(cfg) == "demo":
        return dict(cfg, agents_url=cfg["agents_demo_url"], agents_token=cfg.get("agents_demo_token") or "",
                    _source="demo", _writes=True)
    return dict(cfg, _source="os3", _writes=bool(cfg.get("agents_allow_writes")))


def clean_base(url):
    """The OS3 web app's origin: https://host[:port]; plain http only for this computer (a local test server)."""
    bad = BackendError(400, "BAD_URL", "the OS3 address should look like https://os3.rabbit.tech")
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
        host = u.hostname or ""
        u.port  # noqa: B018  (raises on a bad port)
    except ValueError:
        raise bad
    if u.scheme not in ("https", "http") or not host or u.username or u.password:
        raise bad
    if u.scheme == "http" and host not in LOOPBACK:
        raise BackendError(400, "BAD_URL", "use https:// for OS3 (plain http only works for a server on this computer)")
    if u.path not in ("", "/") or u.query or u.fragment:
        raise BackendError(400, "BAD_URL", "give only the address, like https://os3.rabbit.tech, without a path")
    return f"{u.scheme}://{u.netloc}"


def clean_token(raw):
    """The pasted token. The whole JSON answer of /api/auth/token and a leading "Bearer " are accepted too."""
    t = str(raw or "").strip()
    if t.startswith("{"):
        try:
            obj = json.loads(t)
        except ValueError:
            raise BackendError(400, "BAD_TOKEN", "that looks like JSON but could not be read: copy only the accessToken value")
        v = (obj.get("accessToken") or obj.get("token")) if isinstance(obj, dict) else None
        if not isinstance(v, str):
            raise BackendError(400, "BAD_TOKEN", "that JSON has no accessToken in it: are you signed in to OS3 in that browser?")
        t = v.strip()
    if t[:7].lower() == "bearer ":
        t = t[7:].strip()
    t = t.strip("\"'").strip()
    if not t:
        raise BackendError(400, "BAD_TOKEN", "paste the sign-in token first")
    if not TOKEN_RE.fullmatch(t):
        raise BackendError(400, "BAD_TOKEN", "that does not look like a sign-in token (too short, or it has spaces or "
                                              "odd characters): copy just the token value")
    return t


def token_expiry(token):
    """{jwt, expires, expired}: a JWT's `exp`, read from its payload locally (not verified, no network).
    Only the expiry leaves this function, nothing else from the payload."""
    out = {"jwt": False, "expires": None, "expired": False}
    parts = (token or "").split(".")
    if len(parts) != 3 or not parts[1]:
        return out
    try:
        payload = json.loads(base64.urlsafe_b64decode((parts[1] + "=" * (-len(parts[1]) % 4)).encode()))
    except ValueError:  # binascii.Error and UnicodeDecodeError are ValueErrors
        return out
    if not isinstance(payload, dict):
        return out
    out["jwt"] = True
    exp = payload.get("exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        out["expires"] = float(exp)
        out["expired"] = exp <= time.time()
    return out


def connection_status(cfg):
    """What the Connection panel shows. The token itself never appears: only whether one is saved."""
    from . import bridge
    tok = cfg.get("agents_token") or ""
    base = base_url(cfg)
    return {"source": source(cfg), "demo_available": demo_available(cfg), "backend": base,
            "token_url": base + TOKEN_PATH, "token_set": bool(tok), "expiry": token_expiry(tok) if tok else None,
            "allow_changes": bool(cfg.get("agents_allow_writes")), "bridge": bridge.public_status(cfg)}


def connect(cfg, data):
    """One read-only list call with the pasted token; saved (read-only mode) only when OS3 accepts it."""
    base = clean_base(data.get("url"))
    token = clean_token(data.get("token"))
    exp = token_expiry(token)
    fresh_hint = f"Open {base}{TOKEN_PATH} in the browser where you are signed in to OS3, copy a fresh token and paste it again."
    if exp["expired"]:
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(exp["expires"]))
        raise BackendError(400, "TOKEN_EXPIRED", f"this token expired at {when}. {fresh_hint}", signin=True)
    try:
        view = _view(_call(dict(cfg, agents_url=base, agents_token=token), "GET", "/api/os3/rabbits"))
    except BackendError as e:
        if e.signin:
            e.message = f"OS3 at {base} refused this sign-in token: it is wrong or expired. {fresh_hint}"
        elif e.code == "UNREACHABLE":
            e.message = f"could not reach {base}: check the address and your network connection"
        elif e.code == "BAD_RESPONSE":
            e.message = f"{base} did not answer like OS3 (no JSON came back): check the address"
        else:
            e.message = f"OS3 at {base} refused the request (HTTP {e.status}): {e.message}"
        raise
    upd = {"agents_url": base, "agents_token": token, "agents_source": "os3", "agents_allow_writes": False}
    config.save(upd)
    invalidate()
    names = [view["defaultRabbit"].get("name") or "main rabbit"] + [r.get("name") or r.get("id") for r in view["rabbits"]]
    return dict(connection_status(dict(cfg, **upd)), ok=True, count=len(names), names=[str(n) for n in names[:50]])


def set_source(cfg, src):
    if src == "demo":
        if not demo_available(cfg):
            raise BackendError(400, "NO_DEMO", "this router has no demo server")
        upd = {"agents_source": "demo"}
    elif src in ("os3", "bridge"):
        upd = {"agents_source": src, "agents_allow_writes": False}  # back on the real OS3: read-only again
    else:
        raise BackendError(400, "INVALID_REQUEST", "source is demo, bridge or os3")
    config.save(upd)
    invalidate()
    return connection_status(dict(cfg, **upd))


def allow_changes(cfg, on):
    if not isinstance(on, bool):
        raise BackendError(400, "INVALID_REQUEST", "on is true or false")
    if on and not configured(effective(cfg)):
        raise BackendError(412, "NOT_CONNECTED", "connect to OS3 first")
    upd = {"agents_allow_writes": on}
    config.save(upd)
    if not on:
        from . import bridge
        bridge.drop_writes()
    return connection_status(dict(cfg, **upd))


# -- the router's /api/agents* routes -------------------------------------------

def handle(method, path, data, q, cfg):
    """(status, body). path is what follows /api/ and starts with "agents"."""
    secrets = (cfg.get("agents_token"), cfg.get("agents_demo_token"), (data or {}).get("token"))
    try:
        return _handle(method, path, data or {}, q, cfg)
    except BackendError as e:
        body = {"error": _scrub(e.message, *secrets), "code": e.code}
        if e.signin:
            body["signin_expired"] = True
        return (e.status if 400 <= e.status < 600 else 502), body
    except Exception as e:  # no exception text: it could hold anything, the token included
        return 500, {"error": f"the Agents page hit an internal error ({type(e).__name__})", "code": "INTERNAL"}


def _handle(method, path, data, q, cfg):
    if path == "agents/bridge" or path.startswith("agents/bridge/"):
        from . import bridge
        return bridge.handle(method, path, data, cfg)
    if method == "GET" and path == "agents/connection":
        return 200, connection_status(cfg)
    if method == "POST" and path == "agents/connect":
        return 200, connect(cfg, data)
    if method == "POST" and path == "agents/source":
        return 200, set_source(cfg, data.get("source"))
    if method == "POST" and path == "agents/allow-changes":
        return 200, allow_changes(cfg, data.get("on"))
    cfg = effective(cfg)
    if method == "POST" and path in WRITES and not cfg["_writes"]:
        raise BackendError(403, "READ_ONLY", READ_ONLY)
    if method == "GET" and path == "agents":
        extra = {}
        if cfg["_source"] == "bridge":
            from . import bridge
            extra["bridge"] = bridge.public_status(cfg)
        if not configured(cfg):
            return 200, dict(extra, connected=False, backend=base_url(cfg), source=cfg["_source"])
        s = snapshot(cfg, fresh=q.get("fresh") == "1")
        if q.get("since") and q["since"] == s["rev"]:
            return 200, dict(extra, connected=True, changed=False, rev=s["rev"], fetched=s["fetched"],
                             source=cfg["_source"])
        return 200, dict(s["view"], **extra, connected=True, changed=True, rev=s["rev"], fetched=s["fetched"],
                         backend=base_url(cfg), source=cfg["_source"], read_only=not cfg["_writes"])
    if method == "GET" and path == "agents/connections":
        return 200, connections(cfg)
    if method == "POST" and path == "agents/connections/models":
        return 200, connection_models(cfg, data.get("connectionId"))
    if method == "POST" and path == "agents/create":
        return 200, {"agent": create(cfg, data)}
    if method == "POST" and path == "agents/update":
        return 200, {"agent": update(cfg, data.get("id"), data.get("changes") or {}, data.get("version"))}
    if method == "POST" and path == "agents/delete":
        return 200, delete(cfg, data.get("id"), data.get("confirm"))
    if method == "POST" and path == "agents/restore":
        return 200, {"agent": restore(cfg, data.get("id"))}
    return 404, {"error": f"unknown endpoint {method} /api/{path}"}
