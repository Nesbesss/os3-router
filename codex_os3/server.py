"""HTTP worker: the OpenAI-compatible API for OS3 plus the local web UI and its JSON API."""
import hmac, json, os, re, select, signal, socket, threading, time, urllib.parse, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, config, engine, images, platform_util, store, ui_api
from .platform_util import pid_alive

UI_DIR = os.path.join(os.path.dirname(__file__), "ui")
LOCAL = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
HTTP_IO_TIMEOUT_S = 30  # stalled uploads/writes must not hold a request forever


def loopback_host(host):
    """Is this a Host header that names this machine (localhost, 127.x incl. short forms like 127.1, ::1)?
    No header at all is a non-browser client."""
    h = host.strip().lower()
    h = h[1:h.find("]")] if h.startswith("[") else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
    if h in ("", "localhost", "::1") or h.endswith(".localhost"):
        return True
    try:
        return socket.inet_aton(h)[0] == 127
    except OSError:
        return False


def model_list(cfg):
    """/v1/models: the neutral id first (the one the setup wizard gives), then every model on offer. Each entry
    carries its context window under the names the common local servers use (OS3 reads the size "from endpoint"
    when its own field is left blank; rabbit doesn't document which name it looks for)."""
    from . import roles
    ids = list(dict.fromkeys([roles.ROUTER_MODEL] + list(cfg.get("model_aliases") or {}) + cfg["models"]
                             + [m["slug"] for m in roles.available_models()]))
    out = []
    for m in ids:
        e = {"id": m, "object": "model", "created": 0, "owned_by": "os3-router"}
        try:
            size = roles.context_window(cfg, m)
        except Exception:  # a model list must never fail over a size
            size = None
        if size:
            e.update(context_window=size, context_length=size, max_context_length=size, max_model_len=size)
        out.append(e)
    if images.enabled(cfg):
        out.append(images.listing())
    return out


_node = [None]  # the OS3 device id the last request arrived under (kept in the store; this is its cache)


def note_node():
    """Remember which OS3 device id this computer had when OS3 last reached the router. The rabbit-agent gets a
    new id when it is registered again (reinstalled, or the desktop app connected this computer anew), and a
    Local model connection in OS3 keeps pointing at the old one: the setup page can then say so."""
    try:
        from . import os3
        n = os3.node_id()
        if n and n != _node[0]:
            _node[0] = n
            if store.kv_get("os3_node") != n:
                store.kv_set("os3_node", n)
    except Exception:  # never fail a request over bookkeeping
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "os3-router/" + __version__

    def setup(self):
        super().setup()
        self.connection.settimeout(HTTP_IO_TIMEOUT_S)

    def log_message(self, fmt, *a):  # request lines are noise; the engine logs what matters
        pass

    # -- helpers ------------------------------------------------------------

    def send(self, code, body, ctype="application/json", headers=()):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        if code >= 400 and not self.path.startswith("/api/"):  # OS3 only says "device can't be reached"
            store.event("http_error", f"{code} {self.command} {self.path.split('?')[0]}: {raw[:160].decode(errors='replace')}", level="warn")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def local(self):
        """From this machine and addressed by a loopback name. A web page whose own name was re-pointed
        to 127.0.0.1 (DNS rebinding) also arrives from here, but with its own name in Host."""
        return self.client_address[0] in LOCAL and loopback_host(self.headers.get("Host", ""))

    def api_key_ok(self, cfg):
        got = self.headers.get("Authorization", "")
        return bool(cfg["api_key"]) and hmac.compare_digest(got, f"Bearer {cfg['api_key']}")

    def ui_ok(self, cfg):
        """UI/API: always from this machine; remotely only with the key (header or cookie)."""
        if self.local():
            return True
        cookies = dict(c.strip().split("=", 1) for c in self.headers.get("Cookie", "").split(";") if "=" in c)
        return self.api_key_ok(cfg) or (bool(cfg["api_key"]) and
                                         hmac.compare_digest(cookies.get("cxos3", ""), cfg["api_key"]))

    def client_alive(self):
        try:
            r, _, _ = select.select([self.connection], [], [], 0)
            if r and not self.connection.recv(1, socket.MSG_PEEK):
                return False
        except OSError:
            return False
        return True

    def body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        return json.loads(self.rfile.read(n) or b"{}"), n

    # -- routes -------------------------------------------------------------

    def handle_one_request(self):
        """Count only requests being processed: idle keep-alive connections (an open dashboard
        tab) must not keep a draining worker alive."""
        try:
            self.raw_requestline = self.rfile.readline(65537)
        except OSError:
            self.close_connection = True
            return
        if not self.raw_requestline:
            self.close_connection = True
            return
        srv = self.server
        with srv.active_lock:
            srv.active += 1
        try:
            if not self.parse_request():
                return
            if srv.draining:
                self.close_connection = True  # finish this one, then let the client reconnect elsewhere
            method = getattr(self, "do_" + self.command, None)
            if method is None:
                return self.send_error(501, f"Unsupported method ({self.command!r})")
            method()
            self.wfile.flush()
        finally:
            with srv.active_lock:
                srv.active -= 1

    def do_OPTIONS(self):
        path = self.path.split("?")[0].rstrip("/")
        if path.startswith("/api/agents/bridge"):  # the OS3 tab's fallback transport: exact origin, never a wildcard
            from . import bridge
            h = bridge.preflight(path[len("/api/"):], self.headers.get("Origin"),
                                 self.headers.get("Access-Control-Request-Method"),
                                 self.headers.get("Access-Control-Request-Private-Network") == "true", config.load())
            if h is None or not self.ui_ok(config.load()):
                return self.send(403, b"", "text/plain", [("Vary", "Origin")])
            return self.send(204, b"", "text/plain", h)
        self.send(204, b"", "text/plain", [("Access-Control-Allow-Origin", "*"),
                                            ("Access-Control-Allow-Headers", "Authorization, Content-Type")])

    def do_GET(self):
        cfg = config.load()
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/v1/models", "/models"):
            return self.send(200, {"object": "list", "data": model_list(cfg)})
        m = re.fullmatch(r"(?:/v1)?/models/([A-Za-z0-9._:-]{1,80})", path)
        if m:  # OpenAI's "retrieve model": clients look up the one id they were given
            hit = next((x for x in model_list(cfg) if x["id"] == m.group(1)), None)
            return self.send(200, hit) if hit else self.send(404, {"error": {"message": f"no model named {m.group(1)}"}})
        if path in ("/health", "/v1"):
            # Readiness must not wait up to 30 s for optional CLI status checks.
            # Keep the existing diagnostic health response for ordinary callers.
            if path == "/health" and urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("ready") == ["1"]:
                return self.send(200, {"status": "ok", "version": __version__, "pid": os.getpid()})
            codex = ui_api.codex_info(cfg)
            # Keep service liveness independent of an optional backend: the supervisor must not restart
            # a responsive Claude-only router or loop on a broken Codex installation.
            return self.send(200, {"status": "ok", "version": __version__, "pid": os.getpid(),
                                   "codex_available": bool(codex["path"]) and not codex.get("error"),
                                   "codex_error": codex.get("error")})
        if path == "/login":  # remote dashboard access: /login?key=<api key> sets a cookie
            key = dict(p.split("=", 1) for p in self.path.split("?", 1)[-1].split("&") if "=" in p).get("key", "")
            if not cfg["api_key"] or not hmac.compare_digest(urllib.parse.unquote(key), cfg["api_key"]):
                return self.send(401, b"wrong key", "text/plain")
            return self.send(302, b"", "text/plain", [
                ("Location", "/"),
                ("Set-Cookie", f"cxos3={cfg['api_key']}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000")])
        if path == "/agents/bridge.js":  # the bridge script the Agents page hands out (bookmarklet / snippet)
            if not self.ui_ok(cfg):
                return self.send(401, b"unauthorized", "text/plain")
            with open(os.path.join(UI_DIR, "bridge.js"), "rb") as f:
                return self.send(200, f.read(), "text/javascript; charset=utf-8", [("Cache-Control", "no-store")])
        if path in ("", "/ui", "/index.html", "/app", "/agents"):
            if not self.ui_ok(cfg):
                return self.send(401, b"unauthorized: open this page on the router's machine, "
                                 b"or log in once with /login?key=<api key>", "text/plain")
            page = {"/app": "app.html", "/agents": "agents.html"}.get(path, "index.html")
            with open(os.path.join(UI_DIR, page), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if path.startswith("/api/"):
            return self.api("GET", path, cfg)
        m = re.fullmatch(r"/guide/([0-9a-z-]+\.(jpg|png))", path)  # setup screenshots, app icon
        if m and os.path.isfile(os.path.join(UI_DIR, "guide", m.group(1))):
            with open(os.path.join(UI_DIR, "guide", m.group(1)), "rb") as f:
                return self.send(200, f.read(), "image/" + ("jpeg" if m.group(2) == "jpg" else "png"),
                                 [("Cache-Control", "max-age=86400")])
        if path == "/app.webmanifest":  # name and icon for the app window (Edge / Chrome app mode)
            return self.send(200, {"name": "OS3 Router", "short_name": "OS3 Router", "start_url": "/app",
                                   "display": "standalone", "background_color": "#1b1b1e", "theme_color": "#1b1b1e",
                                   "icons": [{"src": "/guide/app-icon.png", "sizes": "256x256", "type": "image/png"}]},
                             "application/manifest+json")
        self.send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        cfg = config.load()
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/v1/chat/completions", "/chat/completions"):
            return self.chat(cfg)
        if path in ("/v1/images/generations", "/images/generations", "/v1/images/edits", "/images/edits"):
            return self.images(cfg, path.endswith("/edits"))
        if path.startswith("/api/"):
            return self.api("POST", path, cfg)
        self.send(404, {"error": {"message": "not found"}})

    def api(self, method, path, cfg):
        if not self.ui_ok(cfg):
            return self.send(401, {"error": "unauthorized"})
        # a web page on another origin can't send custom headers without a CORS preflight
        # (which we never answer for /api), so this blocks drive-by POSTs from the browser
        cors, who = [], None
        if path.startswith("/api/agents/bridge"):  # Connect via browser (bridge.py): who is calling, by exact origin
            from . import bridge
            who = bridge.via(path[len("/api/"):], self.headers.get("Origin"), cfg, self.headers.get("Host"))
            if who is None:
                return self.send(403, {"error": "not allowed from this origin", "code": "BAD_ORIGIN"},
                                 headers=[("Vary", "Origin")])
            cors = bridge.cors_headers(who, cfg)
        if method == "POST" and self.headers.get("X-Codex-OS3") != "1":
            return self.send(403, {"error": "missing X-Codex-OS3 header"}, headers=cors)
        q = {}
        try:
            data = self.body()[0] if method == "POST" else {}
            if who is not None:
                if not isinstance(data, dict):
                    data = {}
                data["_via"] = who  # set here only: whatever a caller sends under this name is replaced
            elif isinstance(data, dict):
                data.pop("_via", None)
            q = dict(p.split("=", 1) for p in self.path.split("?", 1)[1].split("&") if "=" in p) \
                if "?" in self.path else {}
            code, out, ctype = ui_api.handle(method, path[len("/api/"):], data, q, cfg)
        except Exception as e:  # never take the worker down from the UI
            code, out, ctype = 500, {"error": f"{type(e).__name__}: {e}"}, "application/json"
        extra = [("Content-Disposition", f'attachment; filename="{q.get("name", "export")}.zip"')] \
            if ctype == "application/zip" else list(cors)
        self.send(code, out, ctype, extra)

    def images(self, cfg, edit):
        """/v1/images/generations and /v1/images/edits (images.py)."""
        rid = None
        try:
            if not self.api_key_ok(cfg):
                self.close_connection = True  # the body stays unread
                return self.send(401, {"error": {"message": "wrong api key: use the key from the os3-router setup page",
                                                 "type": "invalid_request_error", "param": None, "code": "invalid_api_key"}})
            note_node()
            try:
                raw = images.read_body(self)
                if not images.enabled(cfg):
                    raise images.ImageError(501, "image generation is switched off on this router, or Codex isn't installed",
                                            "images_unavailable")
                opts, inputs = images.parse(self.headers.get("Content-Type") or "", raw, edit)
                rid, out = images.make(cfg, opts, inputs, self.client_alive, self.client_address[0], len(raw))
            except socket.timeout:
                self.close_connection = True
                return self.send(408, {"error": {"message": "request body transfer stalled; retry the request"}})
            except images.ImageError as e:
                self.close_connection = self.close_connection or e.status == 413
                return self.send(e.status, e.body())
            except ValueError as e:
                self.close_connection = True
                return self.send(400, {"error": {"message": f"unreadable request: {e}"}})
            self.send(200, out)
        except engine.ClientGone:
            self.close_connection = True
        except OSError as e:
            self.close_connection = True
            if rid is not None:
                store.request_end(rid, status="gone", error="response delivery failed")
                store.event("response_delivery_failed", f"request {rid}: {type(e).__name__}", source="http", level="warn")

    def chat(self, cfg):
        self._turn = None
        self._delivery_error = None
        try:
            return self._chat(cfg)
        except OSError as e:
            self.delivery_failed(e)
            self.close_connection = True

    def delivery_failed(self, error):
        # A model completion precedes the HTTP write. Losing the client while
        # sending the answer must not leave a misleading successful request.
        turn = self._turn
        if turn is not None:
            store.request_end(turn.rid, status="gone", error="response delivery failed")
            store.event("response_delivery_failed", f"request {turn.rid}: {type(error).__name__}",
                        task=turn.task, source="http", level="warn")

    def _chat(self, cfg):
        if not self.api_key_ok(cfg):
            # usually an old OS3 connection (key rotated, reinstalled): the setup page explains it
            got = self.headers.get("Authorization", "").replace("Bearer ", "").strip()
            store.kv_set("auth_fail", {"ts": time.time(), "key_end": got[-4:] if len(got) >= 8 else ("none" if not got else "?")})
            return self.send(401, {"error": {"message": "wrong api key: copy the key from the os3-router setup page "
                                             "into your OS3 connection (delete the old connection first)"}})
        note_node()
        try:
            body, _ = self.body()
        except socket.timeout:
            self.close_connection = True
            return self.send(408, {"error": {"message": "request body transfer stalled; retry the request"}})
        except ValueError as e:
            self.close_connection = True
            return self.send(400, {"error": {"message": str(e)}})
        if body.get("model") == images.MODEL:  # role routing would answer it with a chat model
            return self.send(400, images.bad(f"{images.MODEL} only makes images: use /v1/images/generations or "
                                             "/v1/images/edits, and another model for chat", "model", "not_a_chat_model").body())
        stream = bool(body.get("stream"))
        alive = self.client_alive
        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()

            def stream_alive():
                try:  # SSE comment: ignored by clients, keeps idle timeouts from firing
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    return self.client_alive()
                except OSError as e:
                    self._delivery_error = e
                    return False
            alive = stream_alive

        turn = engine.Turn(cfg, body, alive, source=self.client_address[0])
        self._turn = turn
        cid, created = f"chatcmpl-{uuid.uuid4().hex[:24]}", int(time.time())
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": turn.requested}

        def chunk(delta, fin=None):
            self.wfile.write(f"data: {json.dumps(dict(base, choices=[{'index': 0, 'delta': delta, 'finish_reason': fin}]))}\n\n".encode())
            self.wfile.flush()
        if stream:
            # A real ChatCompletionChunk opens the stream promptly. SSE comments
            # keep a socket alive but don't open the model stream for SDK clients.
            chunk({"role": "assistant", "content": ""})
        if stream and cfg.get("stream_chat"):  # prototype: answer text goes out while it's written
            def emit_text(text):
                try:
                    chunk({"role": "assistant", "content": text} if turn.streamed == text else {"content": text})
                except OSError as e:
                    self._delivery_error = e
                    raise engine.ClientGone() from e  # never retry a model after losing its consumer
            turn.stream_sink = emit_text
        try:
            msg, finish = turn.run()
        except engine.ClientGone:
            if self._delivery_error is not None:
                self.delivery_failed(self._delivery_error)
            self.close_connection = True
            return
        except engine.EngineError as e:
            err = {"error": {"message": str(e), "type": "codex_error"}}
            if stream:
                self.wfile.write(f"data: {json.dumps(err)}\n\ndata: [DONE]\n\n".encode())
                self.wfile.flush()
                self.close_connection = True
                return
            return self.send(502, err)

        model = turn.requested
        if stream:
            first = {} if turn.streamed else {"role": "assistant"}
            if msg.get("tool_calls"):
                first["tool_calls"] = [dict(tc, index=i) for i, tc in enumerate(msg["tool_calls"])]
            else:
                content = msg.get("content") or ""
                if turn.streamed:  # already sent while it was written: only what's left
                    store.event("streamed", f"{len(turn.streamed)} of {len(content)} chars sent while written", task=turn.task)
                    rest = content[len(turn.streamed):] if content.startswith(turn.streamed) else ""
                    if not content.startswith(turn.streamed):
                        store.event("stream_mismatch", "the final answer changed after streaming began", task=turn.task, level="warn")
                    content = rest
                if content or not turn.streamed:
                    first["content"] = content
            if first:
                chunk(first)
            chunk({}, finish)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            store.event("response_sent", f"request {turn.rid}: stream completed", task=turn.task, source="http")
            self.close_connection = True
            return
        r = store.q("SELECT in_tok, out_tok FROM requests WHERE id=?", (turn.rid,))
        i, o = (r[0]["in_tok"] or 0, r[0]["out_tok"] or 0) if r else (0, 0)
        self.send(200, {"id": cid, "object": "chat.completion", "created": created, "model": model,
                        "usage": {"prompt_tokens": i, "completion_tokens": o, "total_tokens": i + o},
                        "choices": [{"index": 0, "finish_reason": finish, "message": msg}]})
        self.wfile.flush()
        store.event("response_sent", f"request {turn.rid}: response completed", task=turn.task, source="http")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256  # (the default of 5 turns connections away when many chats start in the same moment)

    def __init__(self, addr, cfg=None):
        self.cfg = cfg or {}
        self.active = 0
        self.draining = False
        self.active_lock = threading.Lock()
        super().__init__(addr, Handler, bind_and_activate=False)
        if hasattr(socket, "SO_REUSEPORT"):  # lets a new worker bind while the old one drains
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self.server_bind()
        self.server_activate()

    def verify_request(self, request, client_address):
        """allow_from: both the caller and the address it reached must be inside it (or loopback)."""
        try:
            here = request.getsockname()[0]
        except OSError:
            return False
        return config.allowed_addr(self.cfg, client_address[0]) and config.allowed_addr(self.cfg, here)


def serve_worker():
    """Run one worker until SIGTERM, then stop accepting and drain in-flight requests."""
    cfg = config.ensure_key()
    # a request holds a socket, three pipes to its model process and a database connection: 100 at once need far
    # more than the 256 open files launchd gives a service
    platform_util.raise_fd_limit()
    srv = Server((cfg["bind"], cfg["port"]), cfg)
    extra = None  # lan_bind: a second listener for the local network, limited by allow_from
    if cfg.get("lan_bind") and cfg.get("allow_from") and cfg["lan_bind"] != cfg["bind"]:
        try:
            extra = Server((cfg["lan_bind"], cfg["port"]), cfg)
            threading.Thread(target=extra.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                             name="lan-listener").start()
        except OSError as e:  # the loopback listener (OS3's tunnel) must come up regardless
            engine.log(f"lan_bind {cfg['lan_bind']}:{cfg['port']} failed: {e}")
            store.event("lan_bind_failed", f"{cfg['lan_bind']}:{cfg['port']}: {e}", source="worker", level="error")
            extra = None
    stopping = threading.Event()

    def on_term(*_):
        wd_stop.set()  # the replacement worker takes the watchdog lease
        srv.draining = True
        if extra is not None:
            extra.draining = True
            threading.Thread(target=extra.shutdown, daemon=True).start()
        stopping.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    drain_file = os.path.join(config.HOME, f"drain-{os.getpid()}")

    parent = os.environ.get("CODEX_OS3_SUPERVISOR")

    def watch_drain():  # the supervisor's portable stop request, or the supervisor vanishing
        while not stopping.is_set():
            if parent and not pid_alive(parent):  # killed hard (e.g. Task Scheduler "End")
                engine.log(f"supervisor {parent} is gone, draining")
                on_term()
                return
            if os.path.exists(drain_file):
                try:
                    os.unlink(drain_file)
                except OSError:
                    pass
                on_term()
                return
            time.sleep(0.5)
    threading.Thread(target=watch_drain, daemon=True).start()
    from . import watchdog
    wd_stop = threading.Event()
    threading.Thread(target=watchdog.loop, args=(wd_stop,), daemon=True, name="watchdog").start()
    where = f"{cfg['bind']}:{cfg['port']}" + (f" + {cfg['lan_bind']}:{cfg['port']} (allow_from {', '.join(cfg['allow_from'])})"
                                              if extra is not None else "")
    engine.log(f"worker {os.getpid()} listening on {where}")
    store.event("worker_start", f"worker {os.getpid()} on {where}", source="worker")
    from . import update_progress
    threading.Thread(target=update_progress.confirm_worker, args=(cfg,), daemon=True, name="update-health").start()
    srv.serve_forever(poll_interval=0.5)
    # Linux spreads SO_REUSEPORT connections over both workers' sockets: whatever already waits
    # in this socket's queue would be reset by close(), so serve it first
    for s in [srv] + ([extra] if extra is not None else []):
        s.socket.settimeout(0)
        quiet, end = 0, time.time() + 3
        while quiet < 4 and time.time() < end:
            try:
                conn, addr = s.socket.accept()
            except OSError:
                quiet += 1
                time.sleep(0.05)
                continue
            quiet = 0
            conn.settimeout(None)
            if s.verify_request(conn, addr):
                s.process_request(conn, addr)
            else:
                s.shutdown_request(conn)
        s.socket.close()  # new connections now go to the new worker only
    deadline = time.time() + 900
    while (srv.active or (extra is not None and extra.active)) and time.time() < deadline:
        time.sleep(0.5)
    engine.log(f"worker {os.getpid()} drained, exiting")
