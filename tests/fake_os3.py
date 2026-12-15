"""A fake OS3 server for the agent manager: the agent (rabbit) and model-key routes the OS3 desktop app uses,
kept in memory. Tests and the preview run against it, so nothing touches a real OS3 account.

  python3 tests/fake_os3.py --port 11537 --token demo-token     # serve with demo agents until killed

Like the real web app it also has a page (/) that signs the browser in with a cookie, and GET /api/auth/token, which
gives that browser its sign-in token ({"accessToken": ...}; empty when signed out), so the in-browser bridge can be
tried against it.
"""
import argparse, copy, json, re, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEED = {
    "defaultRabbit": {"name": "rabbit", "handle": "rabbit", "color": "default", "mascot": None},
    "rabbits": [
        {"id": "psn_demo_scout", "name": "scout", "handle": "scout", "color": "blue", "mascot": None,
         "prompt": "Plan trips. Compare at least three options.", "description": "plans trips", "skills": None,
         "models": None, "version": 1},
        {"id": "psn_demo_builder", "name": "builder", "handle": "builder", "color": "green", "mascot": None,
         "prompt": "Write and test code.", "description": "writes code", "skills": ["coding"],
         "models": {"agent": {"connectionId": "conn_router", "model": "gpt-6-sol"}}, "version": 3},
    ],
    "rabbitHoles": [{"id": "wrn_demo_team", "name": "trip team", "members": ["default", "psn_demo_scout"]}],
    "connections": [
        {"id": "conn_router", "name": "OS3 Router", "provider": "local", "model": "os3-router",
         "models": ["os3-router", "gpt-6-luna", "gpt-6-sol", "claude-opus-5-5", "claude-haiku-5"]},
        {"id": "conn_openai", "name": "OpenAI key", "provider": "openai", "model": "gpt-6",
         "models": ["gpt-6", "gpt-6-mini"]},
    ],
}
FIELDS = ("name", "color", "mascot", "prompt", "description", "skills", "models", "personality", "apps", "appsOff")


class FakeOS3:
    def __init__(self, token="fake-token", seed=None):
        self.token = token
        self.state = copy.deepcopy(seed if seed is not None else SEED)
        self.deleted = {}
        self.calls = []          # (method, path, body) of every request, for the tests
        self.redirect = None     # a path: answer every request with a 302 there (like a sign-in page)
        self.session = "fake-session-" + uuid.uuid4().hex[:8]   # the browser's sign-in cookie (set by GET /)
        self.lock = threading.Lock()
        self.httpd = None

    # -- the routes ---------------------------------------------------------
    def handle(self, method, path, body, auth, cookie=""):
        if method == "GET" and path == "/api/auth/token":  # the web app's own token, for a signed-in browser only
            signed_in = f"os3_fake={self.session}" in [c.strip() for c in (cookie or "").split(";")]
            return 200, {"accessToken": self.token if signed_in else ""}
        if auth != f"Bearer {self.token}":
            return 401, {"code": "UNAUTHORIZED", "message": "sign in again"}
        s = self.state
        if method == "GET" and path == "/api/os3/rabbits":
            return 200, {"rabbitsMode": True, "rabbits": s["rabbits"], "defaultRabbit": s["defaultRabbit"],
                         "rabbitHoles": s["rabbitHoles"]}
        if method == "GET" and path == "/api/model-connections":
            return 200, {"connections": [{k: v for k, v in c.items() if k != "models"} for c in s["connections"]]}
        m = re.fullmatch(r"/api/model-connections/([^/]+)/models", path)
        if method == "POST" and m:
            c = next((c for c in s["connections"] if c["id"] == m.group(1)), None)
            if c is None:
                return 404, {"code": "NOT_FOUND", "message": "no such key"}
            return 200, {"models": [{"id": x, "name": x} for x in c["models"]]}
        if method == "POST" and path == "/api/os3/rabbits":
            name = (body.get("name") or "").strip()
            if not name:
                return 400, {"code": "INVALID_REQUEST", "message": "name is required"}
            if self._taken(name):
                return 409, {"code": "RABBIT_NAME_TAKEN", "message": "that name is taken"}
            r = {k: body.get(k) for k in FIELDS if k in body}
            r.update(id="psn_" + uuid.uuid4().hex[:12], name=name, handle=re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
                     version=1)
            s["rabbits"].append(r)
            return 200, r
        m = re.fullmatch(r"/api/os3/rabbits/([^/]+)(/restore)?", path)
        if not m:
            return 404, {"code": "NOT_FOUND", "message": "no such route"}
        rid, restore = m.group(1), m.group(2)
        if method == "POST" and restore:
            r = self.deleted.pop(rid, None)
            if r is None:
                return 404, {"code": "NOT_FOUND", "message": "nothing to restore"}
            r["version"] += 1
            s["rabbits"].append(r)
            return 200, r
        if rid == "default" and method == "PATCH":
            for k in ("name", "color", "mascot"):
                if k in body:
                    s["defaultRabbit"][k] = body[k]
            return 200, s["defaultRabbit"]
        r = next((r for r in s["rabbits"] if r["id"] == rid), None)
        if r is None:
            return 404, {"code": "NOT_FOUND", "message": "no such rabbit"}
        if method == "PATCH":
            if "version" in body and body["version"] != r["version"]:
                return 409, {"code": "RABBIT_CHANGED", "message": "this rabbit changed"}
            if "name" in body and body["name"].lower() != r["name"].lower() and self._taken(body["name"]):
                return 409, {"code": "RABBIT_NAME_TAKEN", "message": "that name is taken"}
            for k in FIELDS:
                if k in body:
                    r[k] = body[k]
            r["version"] += 1
            return 200, r
        if method == "DELETE":
            s["rabbits"].remove(r)
            self.deleted[rid] = r
            return 200, {"ok": True}
        return 405, {"code": "METHOD", "message": "method not allowed"}

    def _taken(self, name):
        n = name.strip().lower()
        return n == self.state["defaultRabbit"]["name"].lower() or any(r["name"].lower() == n for r in self.state["rabbits"])

    # -- serving ------------------------------------------------------------
    def start(self, port=0):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                if self.command == "GET" and self.path.split("?")[0] in ("/", "/index.html"):
                    page = ("<!doctype html><title>fake OS3</title><h1>fake OS3</h1>"
                            "<p>Signed in (demo). Run the OS3 Router bridge here.</p>").encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Set-Cookie", f"os3_fake={fake.session}; HttpOnly; SameSite=Lax; Path=/")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                with fake.lock:
                    fake.calls.append((self.command, self.path, body))
                    if fake.redirect:
                        self.send_response(302)
                        self.send_header("Location", fake.redirect)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    code, out = fake.handle(self.command, self.path.split("?")[0], body,
                                            self.headers.get("Authorization", ""), self.headers.get("Cookie", ""))
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = _go

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=11537)
    ap.add_argument("--token", default="demo-token")
    a = ap.parse_args()
    f = FakeOS3(a.token)
    print("fake OS3 on", f.start(a.port), flush=True)
    threading.Event().wait()
