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
"""
import hashlib, json, re, threading, time, urllib.error, urllib.parse, urllib.request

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


class BackendError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def base_url(cfg):
    return (cfg.get("agents_url") or "https://os3.rabbit.tech").rstrip("/")


def configured(cfg):
    return bool(cfg.get("agents_token"))


def _call(cfg, method, path, body=None):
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
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read() or b"{}")
        except ValueError:
            err = {}
        err = err.get("error") if isinstance(err.get("error"), dict) else err
        raise BackendError(e.code, str(err.get("code") or "HTTP_%d" % e.code),
                           str(err.get("message") or e.reason or "OS3 refused the request")[:300])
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
        if isinstance(mid, str) and mid:
            models.append({"id": mid, "name": (m.get("name") if isinstance(m, dict) else None) or mid,
                           "efforts": (m.get("efforts") if isinstance(m, dict) else None) or []})
    return {"models": models}


# -- the router's /api/agents* routes -------------------------------------------

def handle(method, path, data, q, cfg):
    """(status, body). path is what follows /api/ and starts with "agents"."""
    try:
        if method == "GET" and path == "agents":
            if not configured(cfg):
                return 200, {"connected": False, "backend": base_url(cfg)}
            s = snapshot(cfg, fresh=q.get("fresh") == "1")
            if q.get("since") and q["since"] == s["rev"]:
                return 200, {"connected": True, "changed": False, "rev": s["rev"], "fetched": s["fetched"]}
            return 200, dict(s["view"], connected=True, changed=True, rev=s["rev"], fetched=s["fetched"],
                             backend=base_url(cfg))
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
    except BackendError as e:
        return (e.status if 400 <= e.status < 600 else 502), {"error": e.message, "code": e.code}
    return 404, {"error": f"unknown endpoint {method} /api/{path}"}
