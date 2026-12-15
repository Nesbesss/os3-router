"""Agent manager: the router lists, creates, renames, re-models, edits and deletes the user's OS3 agents through the
routes the OS3 desktop app uses. Offline: every call goes to tests/fake_os3.py, never to a real OS3 account."""
import os, pathlib, sys, tempfile, unittest

os.environ.setdefault("CODEX_OS3_HOME", tempfile.mkdtemp(prefix="cxos3-test-"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from codex_os3 import agents, config, server, ui_api  # noqa: E402
from fake_os3 import FakeOS3  # noqa: E402

TOKEN = "tok-test-123"


class AgentManager(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOS3(TOKEN)
        self.url = self.fake.start()
        self.cfg = dict(config.load(), agents_url=self.url, agents_token=TOKEN)
        agents.invalidate()

    def tearDown(self):
        self.fake.stop()
        agents.invalidate()

    def api(self, method, path, data=None, q=None, cfg=None):
        code, out, ctype = ui_api.handle(method, path, data or {}, q or {}, cfg or self.cfg)
        self.assertEqual(ctype, "application/json")
        return code, out

    def writes(self):
        return [c for c in self.fake.calls if c[0] in ("POST", "PATCH", "DELETE", "PUT") and not c[1].endswith("/models")]

    def agent(self, name):
        return next(r for r in self.fake.state["rabbits"] if r["name"] == name)

    def test_off_without_a_sign_in(self):
        code, out = self.api("GET", "agents", cfg=dict(self.cfg, agents_token=""))
        self.assertEqual((code, out["connected"]), (200, False))
        self.assertEqual(self.fake.calls, [])
        code, out = self.api("POST", "agents/create", {"name": "x"}, cfg=dict(self.cfg, agents_token=""))
        self.assertEqual((code, out["code"]), (412, "NOT_CONNECTED"))

    def test_list_and_live_revision(self):
        code, out = self.api("GET", "agents")
        self.assertEqual(code, 200)
        self.assertEqual([r["name"] for r in out["rabbits"]], ["scout", "builder"])
        self.assertEqual(out["defaultRabbit"]["id"], "default")
        self.assertEqual(out["teams"][0]["members"], ["default", "psn_demo_scout"])
        self.assertEqual(self.fake.calls[0][:2], ("GET", "/api/os3/rabbits"))
        rev = out["rev"]
        code, out = self.api("GET", "agents", q={"since": rev})
        self.assertEqual((out["changed"], out["rev"]), (False, rev))
        self.assertEqual(len(self.fake.calls), 1)  # pages polling together share one read per POLL_S
        self.agent("scout")["name"] = "scout 2"  # changed in the OS3 app meanwhile
        code, out = self.api("GET", "agents", q={"since": rev, "fresh": "1"})
        self.assertTrue(out["changed"])
        self.assertNotEqual(out["rev"], rev)
        self.assertIn("scout 2", [r["name"] for r in out["rabbits"]])

    def test_rename_sends_the_whole_form_with_its_version(self):
        scout = self.agent("scout")
        code, out = self.api("POST", "agents/update", {"id": scout["id"], "changes": {"name": "  pathfinder "}, "version": 1})
        self.assertEqual(code, 200, out)
        method, path, body = self.writes()[-1]
        self.assertEqual((method, path), ("PATCH", "/api/os3/rabbits/psn_demo_scout"))
        self.assertEqual(body["name"], "pathfinder")
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["prompt"], "Plan trips. Compare at least three options.")  # untouched fields go back as they were
        self.assertNotIn("models", body)  # no model was set, and none is added
        self.assertEqual(self.agent("pathfinder")["version"], 2)

    def test_a_change_made_elsewhere_first_is_refused_not_lost(self):
        scout = self.agent("scout")
        code, out = self.api("POST", "agents/update", {"id": scout["id"], "changes": {"name": "late"}, "version": 0})
        self.assertEqual((code, out["code"]), (409, "RABBIT_CHANGED"))
        self.assertEqual(self.agent("scout")["version"], 1)

    def test_rename_to_a_taken_name(self):
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"name": "Builder"}})
        self.assertEqual((code, out["code"]), (409, "RABBIT_NAME_TAKEN"))

    def test_model_per_agent(self):
        m = {"conversation": {"connectionId": "conn_router", "model": "claude-opus-5-5"},
             "agent": {"connectionId": "conn_openai", "model": "gpt-6", "effort": "high"}}
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"models": m}})
        self.assertEqual(code, 200, out)
        self.assertEqual(self.agent("scout")["models"], m)
        self.assertEqual(self.agent("builder")["models"]["agent"]["model"], "gpt-6-sol")  # the other agent keeps its own
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"models": None}})
        self.assertEqual(code, 200)
        self.assertIsNone(self.agent("scout")["models"])  # back to "same as main"

    def test_bad_model_values_never_reach_os3(self):
        before = len(self.writes())
        for bad in ({"boss": {"connectionId": "conn_router", "model": "x"}},
                    {"agent": {"connectionId": "conn_router", "model": ""}}, "gpt-6"):
            code, out = self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {"models": bad}})
            self.assertEqual(code, 400, bad)
        self.assertEqual(len(self.writes()), before)

    def test_models_to_choose_from(self):
        code, out = self.api("GET", "agents/connections")
        self.assertEqual([c["name"] for c in out["connections"]], ["OS3 Router", "OpenAI key"])
        code, out = self.api("POST", "agents/connections/models", {"connectionId": "conn_router"})
        self.assertIn("claude-opus-5-5", [m["id"] for m in out["models"]])
        code, out = self.api("POST", "agents/connections/models", {"connectionId": "../x"})
        self.assertEqual(code, 400)

    def test_create(self):
        code, out = self.api("POST", "agents/create", {"name": "critic", "description": "reviews drafts",
                                                       "prompt": "Be blunt.", "bogus": 1})
        self.assertEqual(code, 200, out)
        method, path, body = self.writes()[-1]
        self.assertEqual((method, path), ("POST", "/api/os3/rabbits"))
        self.assertEqual(body, {"name": "critic", "color": "default", "mascot": None, "prompt": "Be blunt.",
                                "skills": None, "description": "reviews drafts"})  # the app's own create form
        self.assertTrue(out["agent"]["id"].startswith("psn_"))
        code, out = self.api("GET", "agents")
        self.assertIn("critic", [r["name"] for r in out["rabbits"]])  # the list shows it at once
        code, out = self.api("POST", "agents/create", {"name": "Critic"})
        self.assertEqual((code, out["code"]), (409, "RABBIT_NAME_TAKEN"))
        code, out = self.api("POST", "agents/create", {"name": "   "})
        self.assertEqual(code, 400)

    def test_edit_instructions(self):
        code, out = self.api("POST", "agents/update", {"id": "psn_demo_builder",
                                                       "changes": {"prompt": "Write, test, then explain.", "description": "codes"}})
        self.assertEqual(code, 200, out)
        b = self.agent("builder")
        self.assertEqual((b["prompt"], b["description"], b["skills"]), ("Write, test, then explain.", "codes", ["coding"]))
        self.assertEqual(b["models"]["agent"]["model"], "gpt-6-sol")  # its model choice went back unchanged

    def test_delete_needs_the_typed_name_and_can_be_undone(self):
        for confirm in (None, "", "Scout", "builder"):
            code, out = self.api("POST", "agents/delete", {"id": "psn_demo_scout", "confirm": confirm})
            self.assertEqual((code, out["code"]), (400, "CONFIRM_MISMATCH"))
        self.assertFalse([c for c in self.fake.calls if c[0] == "DELETE"])
        code, out = self.api("POST", "agents/delete", {"id": "psn_demo_scout", "confirm": "scout"})
        self.assertEqual(code, 200, out)
        self.assertNotIn("scout", [r["name"] for r in self.api("GET", "agents")[1]["rabbits"]])
        code, out = self.api("POST", "agents/restore", {"id": "psn_demo_scout"})
        self.assertEqual(code, 200, out)
        self.assertIn("scout", [r["name"] for r in self.api("GET", "agents")[1]["rabbits"]])

    def test_main_rabbit(self):
        code, out = self.api("POST", "agents/update", {"id": "default", "changes": {"name": "operator"}})
        self.assertEqual(code, 200, out)
        self.assertEqual(self.writes()[-1], ("PATCH", "/api/os3/rabbits/default",
                                             {"name": "operator", "color": "default", "mascot": None}))
        n = len(self.writes())
        self.assertEqual(self.api("POST", "agents/delete", {"id": "default", "confirm": "operator"})[0], 400)
        self.assertEqual(self.api("POST", "agents/update", {"id": "default", "changes": {"prompt": "x"}})[0], 400)
        self.assertEqual(len(self.writes()), n)

    def test_bad_ids_and_unknown_agents(self):
        self.assertEqual(self.api("POST", "agents/update", {"id": "../../api/x", "changes": {"name": "a"}})[0], 400)
        self.assertEqual(self.api("POST", "agents/update", {"id": "psn_gone", "changes": {"name": "a"}})[0], 404)
        self.assertEqual(self.api("POST", "agents/update", {"id": "psn_demo_scout", "changes": {}})[0], 400)
        self.assertEqual(self.api("GET", "agents/nope")[0], 404)

    def test_sign_in_problems_and_an_unreachable_server(self):
        code, out = self.api("GET", "agents", cfg=dict(self.cfg, agents_token="wrong"))
        self.assertEqual((code, out["code"]), (401, "UNAUTHORIZED"))
        agents.invalidate()
        code, out = self.api("GET", "agents", cfg=dict(self.cfg, agents_url="http://127.0.0.1:9"))
        self.assertEqual((code, out["code"]), (502, "UNREACHABLE"))

    def test_the_token_is_never_shown(self):
        code, out = self.api("GET", "agents")
        self.assertNotIn(TOKEN, repr(out))
        code, out = self.api("GET", "config")
        self.assertIs(out["agents_token"], True)
        self.assertNotIn(TOKEN, repr(out))
        self.assertNotIn("agents_token", ui_api.EDITABLE)  # and the settings page cannot overwrite it

    def test_page(self):
        page = pathlib.Path(server.UI_DIR, "agents.html").read_text(encoding="utf-8")
        for route in ("agents/create", "agents/update", "agents/delete", "agents/restore", "agents/connections"):
            self.assertIn(route, page)
        self.assertIn("typed.value.trim() !== agent.name", page)  # delete stays disabled until the name is typed
        self.assertIn("setInterval(poll", page)
        self.assertIn('href="/agents"', pathlib.Path(server.UI_DIR, "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
