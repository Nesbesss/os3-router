"""Connect via browser: the Agents page reaches the user's OS3 through a script in his own signed-in OS3 tab. Offline:
a stand-in for that script (TabBridge) reads tests/fake_os3.py with the tab's own sign-in and talks to a real router
HTTP server, through the router page (postMessage relay, Origin = the router page) or straight from the OS3 origin.
The router never gets the tab's sign-in."""
import json, os, pathlib, sys, tempfile, threading, time, unittest, urllib.error, urllib.request

os.environ.setdefault("CODEX_OS3_HOME", tempfile.mkdtemp(prefix="cxos3-test-"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from codex_os3 import agents, bridge, config, server  # noqa: E402
from fake_os3 import FakeOS3  # noqa: E402

TAB_TOKEN = "tab-signin-7f3a9c"   # what the OS3 tab signs in with; it must never reach the router
OS3 = "https://os3.rabbit.tech"
KEYS = {"agents_url": OS3, "agents_token": "", "agents_source": "os3", "agents_allow_writes": False,
        "agents_demo_url": "", "agents_demo_token": "", "port": config.DEFAULTS["port"]}


def http(url, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = dict(headers or {})
    if data is not None:
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw, code, hdrs = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, code, hdrs = e.read(), e.code, e.headers
    try:
        out = json.loads(raw) if raw else {}
    except ValueError:
        out = {"raw": raw.decode(errors="replace")}
    return code, out, hdrs


class TabBridge:
    """What the bridge script does in the OS3 tab: read OS3 with the tab's sign-in, push the answers, do the queued
    requests. transport "page" = relayed by the router page (postMessage), "fetch" = straight from the OS3 origin."""

    def __init__(self, os3_url, router, transport="page", answer=True):
        self.os3, self.router, self.transport, self.answer = os3_url, router, transport, answer
        self.session, self.results, self.taken = None, [], []
        self.extra = {}

    def headers(self):
        origin = OS3 if self.transport == "fetch" else self.router.replace("127.0.0.1", "localhost")
        return {"Origin": origin, "X-Codex-OS3": "1"}

    def post(self, route, body):
        return http(self.router + "/api/agents/bridge/" + route, "POST", body, self.headers())

    def pair(self, code):
        code_, out, _ = self.post("pair", {"code": code, "origin": OS3})
        if code_ == 200:
            self.session = out["session"]
        return code_, out

    def os3_call(self, method, path, body=None):
        assert bridge.allowed(method, path), (method, path)  # the script keeps the same list
        code, out, _ = http(self.os3 + path, method, body, {"Authorization": "Bearer " + TAB_TOKEN})
        return {"status": code, "body": out}

    def sync(self):
        body = dict(self.extra, session=self.session, rabbits=self.os3_call("GET", "/api/os3/rabbits"),
                    connections=self.os3_call("GET", "/api/model-connections"), results=self.results)
        body["signed_out"] = body["rabbits"]["status"] == 401
        self.results = []
        code, out, _ = self.post("sync", body)
        if code == 200:
            for w in out["writes"]:
                self.taken.append(w)
                if self.answer:
                    self.results.append(dict(self.os3_call(w["method"], w["path"], w["body"]), id=w["id"]))
        return code, out

    def run(self, stop, every=0.05):
        while not stop.is_set():
            self.sync()
            stop.wait(every)


class Bridge(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOS3(TAB_TOKEN)
        self.os3 = self.fake.start()
        self.srv = server.Server(("127.0.0.1", 0))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        config.save(dict(KEYS, port=self.port))
        self.router = "http://127.0.0.1:%d" % self.port
        self.page = {"Origin": "http://localhost:%d" % self.port, "X-Codex-OS3": "1"}
        bridge.new_code()
        agents.invalidate()
        self.stop = threading.Event()

    def tearDown(self):
        self.stop.set()
        self.srv.shutdown()
        self.srv.server_close()
        self.fake.stop()
        bridge.new_code()
        config.save(KEYS)
        agents.invalidate()

    # -- helpers -----------------------------------------------------------------
    def api(self, method, path, body=None, headers=None):
        h = dict(self.page if headers is None else headers)
        if method == "GET":
            h.pop("Origin", None)  # a same-origin GET carries no Origin
        return http(self.router + "/api/" + path, method, body, h)[:2]

    def code(self):
        code, out = self.api("GET", "agents/bridge")
        self.assertEqual(code, 200, out)
        return out["code"]

    def connected(self, transport="page", answer=True, run=True):
        tab = TabBridge(self.os3, self.router, transport, answer)
        code, out = tab.pair(self.code())
        self.assertEqual(code, 200, out)
        self.assertEqual(tab.sync()[0], 200)
        if run:
            threading.Thread(target=tab.run, args=(self.stop,), daemon=True).start()
        return tab

    def writes(self):
        return [c for c in self.fake.calls if c[0] in ("POST", "PATCH", "DELETE") and not c[1].endswith("/models")]

    # -- pairing -----------------------------------------------------------------
    def test_starts_not_connected_with_a_pairing_code(self):
        code, out = self.api("GET", "agents/bridge")
        self.assertEqual(out["state"], "not_connected")
        self.assertRegex(out["code"], r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertNotIn("session", out)
        self.assertEqual(self.api("GET", "agents/bridge")[1]["code"], out["code"])  # the same until used
        self.assertEqual(self.fake.calls, [])

    def test_the_code_is_needed_and_works_once(self):
        tab = TabBridge(self.os3, self.router)
        code = self.code()
        c, out = tab.pair("WRNG-CODE")
        self.assertEqual((c, out["code"]), (403, "BAD_CODE"))
        c, out = tab.pair(code.lower().replace("-", " "))  # typed loosely still counts
        self.assertEqual(c, 200, out)
        self.assertEqual(TabBridge(self.os3, self.router).pair(code)[0], 403)  # one-time
        self.assertNotEqual(self.api("GET", "agents/bridge")[1].get("code"), code)

    def test_too_many_wrong_codes_replace_the_code(self):
        tab = TabBridge(self.os3, self.router)
        code = self.code()
        for _ in range(bridge.MAX_TRIES - 1):
            self.assertEqual(tab.pair("AAAA-AAAA")[1]["code"], "BAD_CODE")
        self.assertEqual(tab.pair("AAAA-AAAA")[1]["code"], "CODE_REPLACED")
        self.assertEqual(tab.pair(code)[0], 403)

    def test_sync_needs_the_session(self):
        tab = self.connected(run=False)
        tab.session = "guessed"
        self.assertEqual(tab.sync()[1]["code"], "NOT_PAIRED")
        self.api("POST", "agents/bridge/code", {})  # "new code" on the page forgets the paired tab
        self.assertEqual(self.api("GET", "agents/bridge")[1]["state"], "not_connected")

    # -- the list ----------------------------------------------------------------
    def test_lists_the_agents_through_the_tab(self):
        for transport in ("page", "fetch"):
            self.connected(transport, run=False)
            code, out = self.api("GET", "agents")
            self.assertEqual(code, 200, out)
            self.assertEqual([r["name"] for r in out["rabbits"]], ["scout", "builder"])
            self.assertEqual(out["teams"][0]["name"], "trip team")
            self.assertEqual((out["source"], out["read_only"]), ("bridge", True))
            self.assertEqual(out["bridge"]["state"], "connected")
            self.assertEqual(out["bridge"]["transport"], "postMessage" if transport == "page" else "fetch")
            code, out = self.api("GET", "agents/connections")
            self.assertEqual([c["name"] for c in out["connections"]], ["OS3 Router", "OpenAI key"])

    def test_live_changes_show_up(self):
        tab = self.connected(run=False)
        rev = self.api("GET", "agents")[1]["rev"]
        self.assertFalse(self.api("GET", "agents?since=" + rev)[1]["changed"])
        self.fake.state["rabbits"][0]["name"] = "scout 2"  # renamed in the OS3 app
        tab.sync()
        out = self.api("GET", "agents?since=" + rev)[1]
        self.assertTrue(out["changed"])
        self.assertIn("scout 2", [r["name"] for r in out["rabbits"]])

    def test_model_list_of_a_key_is_read_without_allow_changes(self):
        self.connected()
        code, out = self.api("POST", "agents/connections/models", {"connectionId": "conn_router"})
        self.assertEqual(code, 200, out)
        self.assertIn("claude-opus-5-5", [m["id"] for m in out["models"]])

    # -- changes -----------------------------------------------------------------
    def test_changes_only_with_allow_changes(self):
        tab = self.connected()
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"name": "pathfinder"}})
        self.assertEqual((code, out["code"]), (403, "READ_ONLY"))
        self.assertEqual(self.writes(), [])
        self.assertEqual(tab.taken, [])
        self.assertEqual(self.api("POST", "agents/allow-changes", {"on": True})[0], 200)
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"name": "pathfinder"}})
        self.assertEqual(code, 200, out)
        method, path, body = self.writes()[-1]
        self.assertEqual((method, path), ("PATCH", "/api/os3/rabbits/psn_demo_scout"))
        self.assertEqual((body["name"], body["version"]), ("pathfinder", 1))
        self.assertEqual(body["prompt"], "Plan trips. Compare at least three options.")  # the app's whole form
        m = {"agent": {"connectionId": "conn_router", "model": "claude-opus-5-5"}}
        self.assertEqual(self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"models": m}})[0], 200)
        self.assertEqual(self.fake.state["rabbits"][0]["models"], m)
        code, out = self.api("POST", "agents/create", {"name": "critic"})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["agent"]["id"].startswith("psn_"))

    def test_delete_keeps_the_typed_name_confirm(self):
        self.connected()
        self.api("POST", "agents/allow-changes", {"on": True})
        code, out = self.api("POST", "agents/delete", {"id": "psn_demo_scout", "confirm": "scou"})
        self.assertEqual((code, out["code"]), (400, "CONFIRM_MISMATCH"))
        self.assertEqual(self.writes(), [])
        code, out = self.api("POST", "agents/delete", {"id": "psn_demo_scout", "confirm": "scout"})
        self.assertEqual(code, 200, out)
        self.assertEqual(self.writes()[-1][:2], ("DELETE", "/api/os3/rabbits/psn_demo_scout"))
        self.assertEqual(self.api("POST", "agents/restore", {"id": "psn_demo_scout"})[0], 200)

    def test_os3_errors_come_through(self):
        self.connected()
        self.api("POST", "agents/allow-changes", {"on": True})
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"name": "late"}, "version": 0})
        self.assertEqual((code, out["code"]), (409, "RABBIT_CHANGED"))

    def test_a_new_pairing_and_allow_changes_off_start_read_only(self):
        self.connected(run=False)
        self.api("POST", "agents/allow-changes", {"on": True})
        self.connected(run=False)
        self.assertFalse(config.load()["agents_allow_writes"])

    def test_a_change_the_tab_takes_but_never_answers_is_not_sent_twice(self):
        tab = self.connected(answer=False)
        self.api("POST", "agents/allow-changes", {"on": True})
        old = bridge.WRITE_WAIT_S
        bridge.WRITE_WAIT_S = 1.0
        try:
            code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"name": "x"}})
        finally:
            bridge.WRITE_WAIT_S = old
        self.assertEqual((code, out["code"]), (504, "OUTCOME_UNKNOWN"))
        time.sleep(0.3)
        self.assertEqual(len(tab.taken), 1)

    def test_only_the_listed_os3_requests(self):
        for method, path in (("GET", "/api/auth/token"), ("GET", "/api/nodes"), ("DELETE", "/api/os3/rabbits"),
                             ("PATCH", "/api/os3/rabbits/../x"), ("POST", "/api/os3/personality")):
            self.assertFalse(bridge.allowed(method, path), path)
            with self.assertRaises(agents.BackendError):
                bridge.request({"_writes": True}, method, path)

    # -- status ------------------------------------------------------------------
    def test_tab_closed_and_signed_out(self):
        tab = self.connected(run=False)
        self.assertEqual(self.api("GET", "agents/bridge")[1]["state"], "connected")
        self.fake.token = "signed-in-again"  # the tab's sign-in ended
        tab.sync()
        self.assertEqual(self.api("GET", "agents/bridge")[1]["state"], "signed_out")
        code, out = self.api("GET", "agents")
        self.assertEqual(code, 401)
        self.assertTrue(out["signin_expired"])
        self.fake.token = TAB_TOKEN
        tab.sync()
        self.assertEqual(self.api("GET", "agents/bridge")[1]["state"], "connected")
        tab.post("bye", {"session": tab.session})
        out = self.api("GET", "agents/bridge")[1]
        self.assertEqual(out["state"], "tab_closed")
        self.assertTrue(out["code"])  # a code to connect again
        code, out = self.api("GET", "agents")
        self.assertEqual(code, 200)  # the last list stays visible, marked as from a closed tab
        self.assertEqual(out["bridge"]["state"], "tab_closed")
        old = bridge.STALE_S
        bridge.STALE_S = 0.2
        try:
            tab.sync()
            time.sleep(0.3)
            self.assertEqual(self.api("GET", "agents/bridge")[1]["state"], "tab_closed")  # stopped syncing
        finally:
            bridge.STALE_S = old

    # -- origins and secrets -----------------------------------------------------
    def test_exact_origin_only(self):
        url = self.router + "/api/agents/bridge/sync"
        pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,x-codex-os3",
               "Access-Control-Request-Private-Network": "true"}
        code, _, h = http(url, "OPTIONS", headers=dict(pre, Origin=OS3))
        self.assertEqual(code, 204)
        self.assertEqual(h["Access-Control-Allow-Origin"], OS3)
        self.assertEqual(h["Access-Control-Allow-Private-Network"], "true")
        self.assertIn("X-Codex-OS3", h["Access-Control-Allow-Headers"])
        self.assertIsNone(h["Access-Control-Allow-Credentials"])
        for bad in ("https://evil.example", "http://os3.rabbit.tech", "https://os3.rabbit.tech.evil.example",
                    "https://x.os3.rabbit.tech", "null"):
            code, _, h = http(url, "OPTIONS", headers=dict(pre, Origin=bad))
            self.assertEqual(code, 403, bad)
            self.assertIsNone(h["Access-Control-Allow-Origin"])
            code, out, h = http(url, "POST", {"session": "x"}, {"Origin": bad, "X-Codex-OS3": "1"})
            self.assertEqual((code, out.get("code")), (403, "BAD_ORIGIN"), bad)
            self.assertIsNone(h["Access-Control-Allow-Origin"])
        # the OS3 origin reaches only pair/sync/bye: not the code, not the agents routes
        self.assertEqual(http(self.router + "/api/agents/bridge", headers={"Origin": OS3})[0], 403)
        self.assertEqual(http(self.router + "/api/agents/bridge/code", "OPTIONS", headers=dict(pre, Origin=OS3))[0], 403)
        code, out, h = http(self.router + "/api/agents/bridge/code", "POST", {}, {"Origin": OS3, "X-Codex-OS3": "1"})
        self.assertEqual(code, 403)
        # another router port is not the router page
        code, out, _ = http(self.router + "/api/agents/bridge/pair", "POST", {"code": self.code(), "origin": OS3},
                            {"Origin": "http://localhost:1", "X-Codex-OS3": "1"})
        self.assertEqual(code, 403)
        # the router page relays only what came from the OS3 origin
        code, out, _ = http(self.router + "/api/agents/bridge/pair", "POST", {"code": self.code(), "origin": "https://evil.example"},
                            self.page)
        self.assertEqual((code, out["code"]), (403, "BAD_ORIGIN"))
        # and the router's safety header stays required, from either side
        code, out, _ = http(self.router + "/api/agents/bridge/pair", "POST", {"code": self.code()}, {"Origin": OS3})
        self.assertEqual(code, 403)
        self.assertIn("X-Codex-OS3", out["error"])

    def test_a_caller_cannot_claim_to_be_the_page(self):
        code, out, _ = http(self.router + "/api/agents/bridge/code", "POST", {"_via": "page"},
                            {"Origin": OS3, "X-Codex-OS3": "1"})
        self.assertEqual(code, 403)
        tab = TabBridge(self.os3, self.router, "fetch")
        code, out = tab.post("pair", {"code": self.code(), "_via": "page", "origin": "https://evil.example"})[:2]
        self.assertEqual(code, 200)  # _via is set by the server from the real Origin (os3), not from the body

    def test_no_sign_in_is_kept_shown_or_exported(self):
        tab = self.connected(run=False)
        tab.extra = {"accessToken": TAB_TOKEN}  # even if a bridge sent one
        rabbits = tab.os3_call("GET", "/api/os3/rabbits")
        rabbits["body"]["rabbits"][0]["accessToken"] = TAB_TOKEN
        tab.post("sync", {"session": tab.session, "rabbits": rabbits, "accessToken": TAB_TOKEN})
        seen = []
        for path in ("agents", "agents/bridge", "agents/connection", "config"):
            seen.append(json.dumps(self.api("GET", path)[1]))
        seen.append(pathlib.Path(config.PATH).read_text(encoding="utf-8"))
        seen.append(repr(bridge._s))
        for text in seen:
            self.assertNotIn(TAB_TOKEN, text)
            self.assertNotIn(tab.session, text)  # the bridge session is kept only as a hash
        self.assertEqual(config.load()["agents_token"], "")
        self.assertEqual(config.load()["agents_source"], "bridge")


class BridgeScript(unittest.TestCase):
    """The script the user runs in his OS3 tab (codex_os3/ui/bridge.js)."""
    JS = pathlib.Path(server.UI_DIR, "bridge.js")

    def setUp(self):
        self.js = self.JS.read_text(encoding="utf-8")

    def test_never_touches_cookies_or_storage(self):
        for bad in ("document.cookie", "localStorage", "sessionStorage", "indexedDB", "credentials: \"include\"",
                    "eval(", "innerHTML", "\"*\")", "'*')"):
            self.assertNotIn(bad, self.js)
        # the sign-in token is fetched in the tab and used only in the Authorization header to OS3 itself
        self.assertIn('fetch("/api/auth/token", {credentials: "same-origin"', self.js)
        self.assertNotRegex(self.js, r"call\([^)]*token")
        self.assertIn('credentials: "omit"', self.js)  # the fallback to the router carries no cookie either

    def test_strict_origins(self):
        self.assertIn("if (location.origin !== OS3)", self.js)
        self.assertIn("if (e.origin !== ROUTER", self.js)
        self.assertIn("e.source !== window.opener && e.source !== popup", self.js)
        self.assertIn("postMessage({os3bridge: 1, type: \"call\", id: id, route: route, body: body}, ROUTER)", self.js)

    def test_the_same_request_list_as_the_router(self):
        js = set()
        for m, expr in __import__("re").findall(r'\["(GET|POST|PATCH|DELETE)", ("/api/[^\]]+)\]', self.js):
            js.add((m, "".join(bridge.ID if part.strip() == "ID" else part.strip().strip('"')
                               for part in expr.split("+"))))
        self.assertEqual(js, {(m, p.pattern) for m, p in bridge.ALLOWED})

    def test_it_parses(self):
        node = next((p for p in ("/usr/local/bin/node", os.path.expanduser("~/.local/bin/node"), "/usr/bin/node")
                     if os.path.exists(p)), None)
        if node is None:
            self.skipTest("no node here")
        filled = self.js.replace("__ROUTER__", "http://localhost:11536").replace("__OS3__", OS3).replace("__CODE__", "ABCD-EFGH")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(filled)
        try:
            import subprocess
            r = subprocess.run([node, "--check", f.name], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
        finally:
            os.unlink(f.name)

    def test_served_to_the_page_only(self):
        srv = server.Server(("127.0.0.1", 0))
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            url = "http://127.0.0.1:%d/agents/bridge.js" % srv.server_address[1]
            with urllib.request.urlopen(url, timeout=10) as r:
                self.assertEqual(r.headers["Content-Type"], "text/javascript; charset=utf-8")
                self.assertIsNone(r.headers["Access-Control-Allow-Origin"])
                self.assertIn("__CODE__", r.read().decode())
            req = urllib.request.Request(url, headers={"Host": "evil.example"})  # DNS rebinding
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(req, timeout=10)
        finally:
            srv.shutdown()
            srv.server_close()


class AgentsPage(unittest.TestCase):
    PAGE = pathlib.Path(server.UI_DIR, "agents.html")

    def test_connect_via_browser_panel(self):
        page = self.PAGE.read_text(encoding="utf-8")
        for text in ("Connect via browser", 'id="b-code"', "Copy bridge", "Open OS3", "agents/bridge/code", "/agents/bridge.js",
                     "Use demo data", "Allow changes", "Other way: paste a sign-in token"):
            self.assertIn(text, page)
        self.assertEqual(page.count('<li>'), 3 + 4)  # three steps for the bridge, the token panel's four
        # the relay: exact origin and a known window, only the three bridge routes, replies to that origin only
        self.assertIn("if (e.origin !== os3Origin() || !e.data || e.data.os3bridge !== 1) return;", page)
        self.assertIn("e.source !== os3Win && e.source !== window.opener", page)
        self.assertIn('["pair", "sync", "bye"].includes(d.route)', page)
        for m in __import__("re").finditer(r"postMessage\((.*?)\);", page):
            self.assertTrue(m.group(1).endswith((", e.origin)", ", e.origin", ", os3Origin()")), m.group(0))
        self.assertNotIn("document.cookie", page)

    def test_page_script_parses(self):
        node = next((p for p in ("/usr/local/bin/node", os.path.expanduser("~/.local/bin/node"), "/usr/bin/node")
                     if os.path.exists(p)), None)
        if node is None:
            self.skipTest("no node here")
        page = self.PAGE.read_text(encoding="utf-8")
        script = page.split("<script>", 1)[1].split("</script>", 1)[0]
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(script)
        try:
            import subprocess
            r = subprocess.run([node, "--check", f.name], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
        finally:
            os.unlink(f.name)


class FakeSignIn(unittest.TestCase):
    def test_the_fake_os3_gives_a_token_only_to_its_signed_in_browser(self):
        fake = FakeOS3(TAB_TOKEN)
        url = fake.start()
        try:
            self.assertEqual(http(url + "/api/auth/token")[1], {"accessToken": ""})
            with urllib.request.urlopen(url + "/", timeout=10) as r:
                cookie = r.headers["Set-Cookie"].split(";")[0]
            self.assertEqual(http(url + "/api/auth/token", headers={"Cookie": cookie})[1], {"accessToken": TAB_TOKEN})
        finally:
            fake.stop()


if __name__ == "__main__":
    unittest.main()
