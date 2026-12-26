"""What changed around the router by December 2026: OS3's settings were reorganised ("model & billing", tiers named
main/background, a rabbit OS3 desktop app that can run the rabbit-agent itself), and Claude Code 2.1 (new models,
people with a Claude Code profile per account). Offline: nothing here starts OS3, Claude Code or Codex."""
import json, os, sys, tempfile, unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("CODEX_OS3_HOME", tempfile.mkdtemp(prefix="cxos3-test-"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from codex_os3 import claude_runner, config, onboarding, os3, roles, server, store, ui_api  # noqa: E402


def done(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class AgentHome:
    """A throwaway ~/.rabbit-agent."""
    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        os.makedirs(os.path.join(d, "runtime"))
        self.patches = [mock.patch.object(os3, "AGENT_DIR", d),
                        mock.patch.object(os3, "STATUS", os.path.join(d, "runtime", "rabbit-agent.status.json")),
                        mock.patch.object(os3, "APP_MARKER", os.path.join(d, "legacy-migrated.json"))]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def write(self, name, data):
        with open(os.path.join(self.tmp.name, name), "w") as f:
            json.dump(data, f)


UID = os.getuid() if hasattr(os, "getuid") else None  # (the macOS restart paths address launchd by user id)
mac_paths = unittest.skipIf(UID is None, "launchd's per-user domain needs a POSIX user id")


class AppOwnedAgentTest(unittest.TestCase):
    """The rabbit OS3 desktop app can run the agent as its own background service. Restarting the install
    command's scheduler job then does nothing for it."""

    def restart(self, home, system="Darwin"):
        calls = []

        def run(cmd, timeout=60):
            calls.append(cmd)
            home.write("runtime/rabbit-agent.status.json", {"status": "connected", "pid": os.getpid() + 1})
            return done()
        with mock.patch.object(os3, "_run", side_effect=run), mock.patch.object(os3.platform, "system", return_value=system), \
                mock.patch.object(os3, "WINDOWS", False), mock.patch.object(os3, "terminate") as term, \
                mock.patch.object(os3, "pid_alive", side_effect=lambda p: p == os.getpid() + 1), \
                mock.patch.object(os3.time, "sleep"):
            return os3.restart_agent(), calls, term

    @mac_paths
    def test_the_apps_service_is_restarted_not_the_old_job(self):
        with AgentHome() as home:
            home.write("runtime/rabbit-agent.status.json", {"status": "disconnected", "pid": 1})
            home.write("legacy-migrated.json", {"migratedAt": "2026-12-01T00:00:00Z"})
            self.assertTrue(os3.app_owned())
            (ok, msg), calls, term = self.restart(home)
        self.assertTrue(ok, msg)
        self.assertEqual(calls, [["launchctl", "kickstart", "-k", f"gui/{UID}/tech.rabbit.os3.agent"]])
        term.assert_not_called()  # the service stops its own process: the app's identity keeps the Mac's permissions

    def test_linux_restarts_the_apps_unit(self):
        with AgentHome() as home:
            home.write("legacy-migrated.json", {})
            (ok, _), calls, _ = self.restart(home, system="Linux")
        self.assertTrue(ok)
        self.assertEqual(calls, [["systemctl", "--user", "restart", "rabbit-os3-agent.service"]])

    @mac_paths
    def test_install_command_agent_still_uses_its_scheduler(self):
        with AgentHome() as home:
            home.write("runtime/rabbit-agent.status.json", {"status": "disconnected", "pid": 1})
            self.assertFalse(os3.app_owned())
            (ok, _), calls, _ = self.restart(home)
        self.assertTrue(ok)
        self.assertEqual(calls, [["launchctl", "kickstart", f"gui/{UID}/com.rabbit.rabbit-agent"]])

    @mac_paths
    def test_falls_back_to_the_old_job_when_the_apps_service_is_gone(self):
        """The app took the agent over and was then removed: the marker stays, its service doesn't."""
        with AgentHome() as home:
            home.write("legacy-migrated.json", {})
            calls = []

            def run(cmd, timeout=60):
                calls.append(cmd)
                if "-k" in cmd:
                    return done(113, err="Could not find service")
                home.write("runtime/rabbit-agent.status.json", {"status": "connected", "pid": os.getpid() + 1})
                return done()
            with mock.patch.object(os3, "_run", side_effect=run), mock.patch.object(os3.platform, "system", return_value="Darwin"), \
                    mock.patch.object(os3, "WINDOWS", False), mock.patch.object(os3, "terminate"), \
                    mock.patch.object(os3, "pid_alive", side_effect=lambda p: p == os.getpid() + 1), \
                    mock.patch.object(os3.time, "sleep"):
                ok, _ = os3.restart_agent()
        self.assertTrue(ok)
        self.assertEqual([c[2] if c[2] != "-k" else c[3] for c in calls],
                         [f"gui/{UID}/tech.rabbit.os3.agent", f"gui/{UID}/com.rabbit.rabbit-agent"])

    @mac_paths
    def test_a_failed_restart_says_why(self):
        with AgentHome() as home:
            home.write("legacy-migrated.json", {})
            with mock.patch.object(os3, "_run", return_value=done(1, err="Operation not permitted")), \
                    mock.patch.object(os3.platform, "system", return_value="Darwin"), mock.patch.object(os3, "WINDOWS", False), \
                    mock.patch.object(os3, "terminate"), mock.patch.object(os3, "pid_alive", return_value=False), \
                    mock.patch.object(os3.time, "sleep"):
                ok, msg = os3.restart_agent()
        self.assertFalse(ok)
        self.assertIn("Operation not permitted", msg)

    def test_an_unlinked_computer_is_not_restarted_in_a_loop(self):
        with AgentHome() as home:
            home.write("runtime/rabbit-agent.status.json", {"status": "error", "pid": 1,
                                                            "error": {"code": "NEEDS_RELINK", "isFatal": True}})
            self.assertTrue(os3.status()["needs_relink"])
            with mock.patch.object(os3, "_run") as run:
                ok, msg = os3.restart_agent()
            run.assert_not_called()
            self.assertFalse(ok)
            self.assertIn("no longer linked", msg)
            with mock.patch.object(onboarding.os3, "installed", return_value=True):
                step = onboarding.node_step()
        self.assertEqual(step["state"], "error")
        self.assertIn("rabbit agents", step["detail"])
        self.assertNotIn("action", step)  # a Fix button would only restart it again

    def test_the_watchdog_reports_an_unlinked_computer_without_restarting_it(self):
        from codex_os3 import watchdog
        snap = {"last_response": None, "last_request_ago_s": None, "usage_limit": None, "limits": {}, "hangs_30m": 0,
                "agent_status_age_s": 999, "agent": {"status": "error", "running": False, "needs_relink": True}}
        with mock.patch.object(watchdog.os3, "installed", return_value=True):
            found = watchdog.rules(snap)
        self.assertEqual([(f["kind"], f["action"]) for f in found], [("agent_unlinked", None)])
        self.assertIn("sign in", found[0]["msg"])
        snap["agent"] = {"status": "disconnected", "running": False}  # an ordinary stopped agent is still restarted
        with mock.patch.object(watchdog.os3, "installed", return_value=True):
            self.assertEqual([(f["kind"], f["action"]) for f in watchdog.rules(snap)], [("agent_down", "restart_agent")])

    def test_status_under_another_name_is_found(self):
        """Like the desktop app does: the newest *.status.json when the usual file isn't there."""
        with AgentHome() as home:
            self.assertEqual(os3.status(), {})
            home.write("runtime/os3-agent.status.json", {"status": "connected", "pid": os.getpid(), "nodeId": "n-1"})
            s = os3.status()
            self.assertEqual((s["status"], s["running"], os3.node_id()), ("connected", True, "n-1"))
            home.write("runtime/rabbit-agent.status.json", {"status": "disconnected", "pid": os.getpid()})
            self.assertEqual(os3.status()["status"], "disconnected")  # the usual one wins when it exists

    def test_device_id_from_the_connection_file(self):
        with AgentHome() as home:
            self.assertIsNone(os3.node_id())
            home.write("connection.json", {"nodeId": "n-2"})
            self.assertEqual(os3.node_id(), "n-2")

    def test_a_status_file_that_is_not_an_object(self):
        with AgentHome() as home:
            home.write("runtime/rabbit-agent.status.json", ["unexpected"])
            self.assertEqual(os3.status(), {})


class NewDeviceTest(unittest.TestCase):
    """Reinstalling the agent (or the desktop app connecting the computer anew) gives it a new device id; OS3's
    Local model keeps the old one, and every task says the device can't be reached. The setup page says so."""

    def setUp(self):
        store._w("DELETE FROM requests")
        store.kv_set("auth_fail", None)
        store.kv_set("os3_node", None)
        server._node[0] = None

    def step(self, node):
        with mock.patch.object(onboarding.os3, "node_id", return_value=node):
            return onboarding.connection_step({"api_key": "cx-0123456789abcdef"})

    def test_new_device_id_after_the_last_request(self):
        with mock.patch.object(os3, "node_id", return_value="old-id"):
            server.note_node()
        self.assertEqual(store.kv_get("os3_node"), "old-id")
        store.request_end(store.request_start("t", "127.0.0.1", "m", False, 1, 1, 10, "chat"), status="ok")
        self.assertEqual(self.step("old-id")["state"], "ok")
        s = self.step("new-id")
        self.assertEqual((s["state"], s["problem"]), ("error", "new_device"))
        self.assertIn("model & billing", s["detail"])
        with mock.patch.object(os3, "node_id", return_value="new-id"):  # OS3 reaches the router under the new id
            server.note_node()
        self.assertEqual(self.step("new-id")["state"], "ok")

    def test_no_alarm_without_history(self):
        self.assertEqual(self.step("some-id")["state"], "waiting")  # never connected: nothing to compare
        store.request_end(store.request_start("t", "127.0.0.1", "m", False, 1, 1, 10, "chat"), status="ok")
        self.assertEqual(self.step("some-id")["state"], "ok")       # an install from before this was tracked
        self.assertEqual(self.step(None)["state"], "ok")            # no agent status to read

    def test_bookkeeping_never_fails_a_request(self):
        with mock.patch.object(os3, "node_id", side_effect=OSError("disk")):
            server.note_node()


class ModelListTest(unittest.TestCase):
    CODEX = [{"slug": "gpt-6-luna", "name": "L", "efforts": ["low"], "default_effort": "low", "backend": "codex", "context": 272000},
             {"slug": "gpt-6.1-terra", "name": "T", "efforts": ["low"], "default_effort": "low", "backend": "codex", "context": 500000}]

    def cfg(self, **kw):
        return dict(config.DEFAULTS, **kw)

    def models(self, cfg):
        with mock.patch.object(roles, "all_codex_models", return_value=self.CODEX), \
                mock.patch.object(roles, "claude_installed", return_value=True):
            return server.model_list(cfg)

    def test_the_neutral_id_comes_first_and_every_model_follows(self):
        ids = [m["id"] for m in self.models(self.cfg())]
        self.assertEqual(ids[0], "os3-router")
        for want in ("gpt-6-luna", "gpt-6.1-terra", "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
            self.assertIn(want, ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_no_more_room_than_the_cap(self):
        """A router on Claude 5.5 told OS3 "one million tokens": OS3 uses the room it is given, on your limits."""
        roles_ = {k: {"model": "claude-sonnet-5-5"} for k in ("chat", "worker", "background")}
        self.assertEqual(config.DEFAULTS["max_context"], 200000)
        self.assertEqual(self.models(self.cfg(roles=roles_))[0]["context_window"], 200000)
        self.assertEqual(self.models(self.cfg(roles=roles_, max_context=0))[0]["context_window"], 1000000)
        self.assertEqual(self.models(self.cfg(roles=roles_, max_context=400000))[0]["context_window"], 400000)

    def test_with_roles_every_id_reports_the_smallest_window_in_use(self):
        cfg = self.cfg(max_context=0, roles={"chat": {"model": "gpt-6.1-terra"}, "worker": {"model": "claude-sonnet-5-5"},
                              "background": {"model": "gpt-6-luna"}}, fallback={})
        for m in self.models(cfg):
            if m["id"] == "codex-image":  # makes images only: no context window
                continue
            self.assertEqual((m["context_window"], m["context_length"], m["max_model_len"]), (272000,) * 3, m["id"])
        cfg["fallback"] = {"worker": {"model": "claude-haiku-4-5"}}  # a fallback may be the one that answers
        self.assertEqual(self.models(cfg)[0]["context_window"], 200000)

    def test_one_model_for_everything_reports_its_own_window(self):
        by = {m["id"]: m for m in self.models(self.cfg(role_routing=False, model="gpt-6.1-terra", max_context=0))}
        self.assertEqual(by["os3-router"]["context_window"], 500000)  # the neutral id stands for cfg["model"]
        self.assertEqual(by["claude-haiku-4-5"]["context_window"], 200000)
        self.assertNotIn("context_window", self.models(self.cfg(role_routing=False, model="something-unknown"))[0])

    def test_the_neutral_id_never_reaches_a_cli_as_a_model_name(self):
        cfg = self.cfg(role_routing=False, model="gpt-6-sol")
        with mock.patch.object(roles, "claude_installed", return_value=False):
            self.assertEqual(roles.pick(cfg, "chat", "os3-router"), "gpt-6-sol")
            self.assertEqual(roles.pick(cfg, "chat", "os3-router", "high"), "gpt-6-sol")
            routed = dict(cfg, role_routing=True, roles={})
            self.assertEqual(roles.pick(routed, "worker", "os3-router"), "gpt-6-sol-medium")

    def test_claude_models_follow_claude_code(self):
        slugs = [m["slug"] for m in roles.CLAUDE]
        self.assertEqual(slugs[:2], ["claude-sonnet-5-6", "claude-opus-5-6"])
        self.assertEqual(slugs[2:6], ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5", "claude-fable-5-2"])
        for old in ("claude-sonnet-5", "claude-fable-5-1", "claude-haiku-4-5"):  # still runnable for people who chose them
            self.assertIn(old, slugs)
        self.assertTrue(all(m["backend"] == "claude" and m["context"] >= 200000 for m in roles.CLAUDE))
        self.assertEqual(onboarding.CLAUDE_ROLES["background"]["model"], "claude-haiku-5-5")
        self.assertTrue(all(r["model"] in slugs for r in onboarding.CLAUDE_ROLES.values()))

    @mock.patch.object(roles, "claude_path", return_value="/x/claude")
    @mock.patch.object(claude_runner, "supports", return_value=True)
    def test_claude_56_catalog_validation_and_routing(self, supports, path):
        efforts = ["low", "medium", "high", "xhigh", "max"]
        with mock.patch.object(roles, "all_codex_models", return_value=self.CODEX):
            catalog = {m["slug"]: m for m in roles.available_models()}
            ids = [m["id"] for m in server.model_list(self.cfg())]
            for slug in ("claude-sonnet-5-6", "claude-opus-5-6"):
                with self.subTest(model=slug):
                    self.assertIn(slug, catalog)
                    self.assertEqual(ids.count(slug), 1)
                    m = catalog[slug]
                    self.assertEqual((m["backend"], m["context"], m["default_effort"]), ("claude", 1000000, "medium"))
                    self.assertEqual(m["efforts"], efforts)
                    invalid = {"worker": {"model": slug, "effort": "ultra"}}
                    self.assertEqual(ui_api.clean_roles(invalid)["worker"]["effort"], "medium")
                    for effort in efforts:
                        choice = {"worker": {"model": slug, "effort": effort}}
                        self.assertEqual(ui_api.clean_roles(choice), choice)
                        cfg = self.cfg(roles=choice, fallback=choice, role_routing=True)
                        selected = roles.pick(cfg, "worker", roles.ROUTER_MODEL)
                        self.assertEqual(selected, slug + "-" + effort)
                        self.assertEqual(roles.pick_fallback(cfg, "worker"), selected)
                        self.assertEqual(roles.backend(selected), "claude")
                        cmd = claude_runner.build_cmd(cfg, selected)
                        self.assertEqual(cmd[cmd.index("--model") + 1], slug)
                        self.assertEqual(cmd[cmd.index("--effort") + 1], effort)

    def test_role_names_do_not_borrow_os3s_tier_names(self):
        """OS3 shows its "small" tier as "background" and "standard" as "main" now: "Small (main chat)" read wrong."""
        self.assertEqual(roles.LABEL, {"chat": "Chat", "worker": "Workers", "background": "Background"})
        with mock.patch.object(roles, "available_models", return_value=[]):
            detail = onboarding.models_step(self.cfg())["detail"]
        self.assertTrue(detail.startswith("Chat: "), detail)
        self.assertIn("Workers: ", detail)


class ClaudeProfileTest(unittest.TestCase):
    """Two Claude subscriptions on one computer live in two Claude Code folders. The router's service started the
    default one, so it ran on the account its owner did not want."""

    def test_the_chosen_profile_reaches_claude_code(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/from/the/service"}):
            env = claude_runner.environ("/x/bin/claude", {"claude_config_dir": "~/.claude-work"})
            self.assertEqual(env["CLAUDE_CONFIG_DIR"], os.path.normpath(os.path.expanduser("~/.claude-work")))
            self.assertEqual(claude_runner.environ("/x/bin/claude", {})["CLAUDE_CONFIG_DIR"], "/from/the/service")
            self.assertEqual(roles.claude_home({"claude_config_dir": ""}), "/from/the/service")
            # the default profile is the absence of the variable: set to ~/.claude, Claude Code reports "not logged in"
            self.assertNotIn("CLAUDE_CONFIG_DIR", claude_runner.environ("/x/bin/claude", {"claude_config_dir": "~/.claude"}))
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            self.assertNotIn("CLAUDE_CONFIG_DIR", claude_runner.environ("/x/bin/claude", {}))
            self.assertNotIn("CLAUDE_CONFIG_DIR", claude_runner.environ("/x/bin/claude", {"claude_config_dir": "~/.claude/"}))
            self.assertEqual(roles.claude_home({}), os.path.expanduser("~/.claude"))
            self.assertEqual(roles.claude_home({"claude_config_dir": "/p"}), "/p")

    def test_a_surrounding_claude_code_session_is_not_inherited(self):
        inherited = {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_EFFORT": "max",
                     "CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "k"}
        with mock.patch.dict(os.environ, inherited):
            env = claude_runner.environ("/x/bin/claude", {})
        for gone in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_EFFORT"):
            self.assertNotIn(gone, env)
        self.assertEqual((env["CLAUDE_CODE_USE_BEDROCK"], env["ANTHROPIC_API_KEY"]), ("1", "k"))  # the user's own settings stay
        self.assertIn(os.path.dirname("/x/bin/claude"), env["PATH"].split(os.pathsep)[:2])  # claude's own folder first

    def test_sessions_are_looked_up_in_the_chosen_profile(self):
        from codex_os3 import sessions
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as other:
            os.makedirs(os.path.join(work, "projects", "p"))
            open(os.path.join(work, "projects", "p", "THREAD-1.jsonl"), "w").close()
            with mock.patch.object(config, "load", return_value=dict(config.DEFAULTS, claude_config_dir=work)):
                self.assertTrue(sessions.is_claude("THREAD-1"))
                self.assertIn(os.path.join(work, "projects", "p", "THREAD-1.jsonl"), sessions.rollout_files("THREAD-1"))
            with mock.patch.object(config, "load", return_value=dict(config.DEFAULTS, claude_config_dir=other)):
                self.assertFalse(sessions.is_claude("THREAD-1"))

    def test_who_is_signed_in_comes_from_claude_code(self):
        seen = []

        def run(cmd, **kw):
            seen.append((cmd, kw["env"].get("CLAUDE_CONFIG_DIR")))
            return done(out=json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "me@example.com",
                                        "subscriptionType": "max", "planTier": "max_20x"}))
        cfg = {"claude_bin": "/x/claude", "claude_config_dir": "/profiles/work"}
        with mock.patch.object(ui_api.subprocess, "run", side_effect=run), \
                mock.patch.object(ui_api.roles, "claude_path", return_value="/x/claude"):
            info = ui_api.claude_info(cfg, fresh=True)
        self.assertEqual(seen, [(["/x/claude", "auth", "status"], os.path.normpath("/profiles/work"))])
        self.assertEqual((info["logged_in"], info["email"], info["plan"], info["home"]), (True, "me@example.com", "max 20x", "/profiles/work"))

    def test_an_answer_that_is_not_json_means_unknown_not_a_crash(self):
        with mock.patch.object(ui_api.subprocess, "run", return_value=done(out="Not logged in")), \
                mock.patch.object(ui_api.roles, "claude_path", return_value="/x/claude"):
            info = ui_api.claude_info({"claude_bin": "/x/claude"}, fresh=True)
        self.assertIsNone(info["logged_in"])

    def test_the_email_stays_out_of_what_reports_carry(self):
        claude = {"path": "/x/claude", "logged_in": True, "detail": "claude.ai", "email": "me@example.com", "plan": "max", "home": "/p"}
        cfg = dict(config.DEFAULTS, roles={"chat": {"model": "claude-sonnet-5-5"}}, claude_config_dir="/p")
        with mock.patch.object(ui_api, "claude_info", return_value=claude), \
                mock.patch.object(ui_api, "codex_info", return_value={"path": "/x/codex", "version": "9.9.9", "logged_in": True}), \
                mock.patch.object(ui_api.os3, "status", return_value={}), mock.patch.object(ui_api.os3, "installed", return_value=False):
            checks = json.dumps(ui_api.doctor(cfg))
        self.assertNotIn("me@example.com", checks)
        self.assertIn("/p", checks)

    def test_profiles_on_this_computer(self):
        with tempfile.TemporaryDirectory() as home:
            for d in (".claude", ".claude_personal", ".claude-old"):
                os.makedirs(os.path.join(home, d))
            open(os.path.join(home, ".claude_personal", ".claude.json"), "w").close()  # (.claude-old holds no config: not a profile)
            real = os.path.expanduser
            with mock.patch.object(roles.os.path, "expanduser", side_effect=lambda p: real(p).replace(real("~"), home, 1) if p.startswith("~") else p), \
                    mock.patch.dict(os.environ):
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
                self.assertEqual(roles.claude_homes({}), [os.path.join(home, ".claude"), os.path.join(home, ".claude_personal")])

                def run(cmd, **kw):
                    asked = kw["env"].get("CLAUDE_CONFIG_DIR")
                    self.assertIn(asked, (None, os.path.join(home, ".claude_personal")))  # the default one: no variable at all
                    return done(out=json.dumps({"loggedIn": True, "email": "b@example.com" if asked else "a@example.com", "subscriptionType": "max"}))
                cfg = dict(config.DEFAULTS, claude_config_dir=os.path.join(home, ".claude_personal"))
                with mock.patch.object(ui_api.subprocess, "run", side_effect=run), \
                        mock.patch.object(ui_api.roles, "claude_path", return_value="/x/claude"):
                    ps = ui_api.claude_profiles(cfg, fresh=True)
        self.assertEqual([(p["email"], p["current"], p["default"]) for p in ps],
                         [("a@example.com", False, True), ("b@example.com", True, False)])

    def test_saving_a_profile_folder(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ui_api.config, "save", return_value=dict(config.DEFAULTS)) as save, \
                mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            code, out, _ = ui_api.handle("POST", "config", {"claude_config_dir": os.path.join(d, "missing")}, {}, dict(config.DEFAULTS))
            self.assertEqual(code, 400)
            save.assert_not_called()
            code, _, _ = ui_api.handle("POST", "config", {"claude_config_dir": d + os.sep}, {}, dict(config.DEFAULTS))
            self.assertEqual((code, save.call_args[0][0]), (200, {"claude_config_dir": os.path.normpath(d)}))
            ui_api.handle("POST", "config", {"claude_config_dir": "~/.claude", "os3_effort": 1}, {}, dict(config.DEFAULTS))
            self.assertEqual(save.call_args[0][0], {"claude_config_dir": "", "os3_effort": True})  # the default: nothing to set


class SignedOutTest(unittest.TestCase):
    def test_the_message_names_the_profile_to_sign_in_to(self):
        from codex_os3 import engine
        from codex_os3.codex_runner import SignedOut
        body = {"model": "os3-router", "messages": [{"role": "user", "content": "hi"}]}
        for home, want in (("", "run `claude`, then"), ("/profiles/work", "run `CLAUDE_CONFIG_DIR=/profiles/work claude`, then")):
            cfg = dict(config.DEFAULTS, claude_config_dir=home, roles={"background": {"model": "claude-haiku-5-5", "effort": "low"}})
            with mock.patch.object(roles, "claude_installed", return_value=True), \
                    mock.patch.object(claude_runner, "run", side_effect=SignedOut("Not logged in · Please run /login")):
                msg, _ = engine.Turn(cfg, body, lambda: True, source="selftest").run()
            self.assertIn(want, msg["content"])


class ClaudeCodeCliTest(unittest.TestCase):
    HELP = "Options:\n  --safe-mode   Start with all customizations disabled\n  --tools <tools...>\n  --json-schema <schema>\n"

    def setUp(self):
        claude_runner._flags.clear()

    def test_safe_mode_only_when_this_claude_code_knows_it(self):
        with mock.patch.object(claude_runner, "binary", return_value="/x/claude"), \
                mock.patch.object(claude_runner.subprocess, "run", return_value=done(out=self.HELP)) as run:
            cmd = claude_runner.build_cmd({"effort": "low"}, "claude-sonnet-5-5")
            self.assertIn("--safe-mode", cmd)
            claude_runner.build_cmd({"effort": "low"}, "claude-sonnet-5-5")
            self.assertEqual(run.call_count, 1)  # asked once per binary
        claude_runner._flags.clear()
        with mock.patch.object(claude_runner, "binary", return_value="/x/claude"), \
                mock.patch.object(claude_runner.subprocess, "run", return_value=done(out="Options:\n  --tools <tools...>\n")):
            cmd = claude_runner.build_cmd({"effort": "low"}, "claude-sonnet-5-5")
        self.assertNotIn("--safe-mode", cmd)  # an older Claude Code would stop with "unknown option"
        for kept in ("--tools", "--strict-mcp-config", "--disable-slash-commands", "--setting-sources"):
            self.assertIn(kept, cmd)

    def test_a_help_that_could_not_be_read_is_asked_again(self):
        with mock.patch.object(claude_runner.subprocess, "run", side_effect=OSError("busy")):
            self.assertFalse(claude_runner.supports("/x/claude", "--safe-mode"))
        with mock.patch.object(claude_runner.subprocess, "run", return_value=done(out=self.HELP)):
            self.assertTrue(claude_runner.supports("/x/claude", "--safe-mode"))

    def test_the_end_of_a_turn_is_read_as_json(self):
        self.assertTrue(claude_runner.is_result('{"type":"result","subtype":"success","is_error":false}'))
        self.assertTrue(claude_runner.is_result('{"duration_ms": 3, "is_error": false, "type": "result"}'))  # other spacing and order
        self.assertFalse(claude_runner.is_result('{"type":"stream_event","event":{"delta":{"text":"the \\"result\\" is"}}}'))
        self.assertFalse(claude_runner.is_result('{"type":"assistant","message":{"content":[{"type":"text","text":"result"}]}}'))
        self.assertFalse(claude_runner.is_result('"result" but not json'))

    def test_a_run_reads_what_claude_code_2_1_prints(self):
        lines = [json.dumps({"type": "system", "subtype": "init", "session_id": "S"}),
                 json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
                     "five_hour": {"utilization": 0.15, "resetsAt": 10}, "seven_day": {"utilization": 0.27, "resetsAt": 20}}}}),
                 json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "{}", "structured_output": {"kind": "final"},
                             "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1288, "cache_read_input_tokens": 10,
                                       "output_tokens": 275, "output_tokens_details": {"thinking_tokens": 132}}})]
        cfg = {"effort": "medium", "max_codex": 3, "hang_idle_s": 90, "claude_config_dir": "/p"}
        with mock.patch.object(claude_runner, "_supervise", return_value=(lines, [], "S")) as sup, \
                mock.patch.object(claude_runner, "supports", return_value=True), mock.patch.object(claude_runner, "binary", return_value="/x/claude"):
            text, usage, thread, rl = claude_runner.run(cfg, "hi", "claude-haiku-5-5-low", {"type": "object"})
        self.assertEqual((json.loads(text), thread), ({"kind": "final"}, "S"))
        self.assertEqual(usage, {"input_tokens": 1300, "cached_input_tokens": 10, "output_tokens": 275, "reasoning_output_tokens": 132})
        self.assertEqual((rl["primary"]["used_percent"], rl["secondary"]["used_percent"]), (15.0, 27.0))
        self.assertEqual(sup.call_args.kwargs["env"]["CLAUDE_CONFIG_DIR"], os.path.normpath("/p"))
        self.assertIs(sup.call_args.kwargs["final"], claude_runner.is_result)


class SetupTextTest(unittest.TestCase):
    """The words people are told to look for must be the ones OS3 shows now."""

    def ui(self, name):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "codex_os3", "ui", name), encoding="utf-8") as f:
            return f.read()

    def test_the_wizards_name_os3s_current_screens(self):
        for page in ("app.html", "index.html"):
            html = self.ui(page)
            for now in ("model &amp; billing", "add provider", "save connection", "<b>main</b>", "<b>background</b>", "o.os3_model", "o.endpoint"):
                self.assertIn(now, html, f"{page}: {now}")
            for old in ("Settings → <b>api keys</b>", "delete connection", "/guide/${", "last used · ok", "http://127.1:${"):
                self.assertNotIn(old, html, f"{page}: {old}")

    def test_the_old_screenshots_are_gone(self):
        guide = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "codex_os3", "ui", "guide")
        self.assertEqual(sorted(os.listdir(guide)), ["app-icon.png"])

    def test_setup_values(self):
        cfg = dict(config.DEFAULTS, api_key="cx-0123456789abcdef", port=11500)
        with mock.patch.object(onboarding, "engine_step", return_value={"id": "engine", "state": "ok"}), \
                mock.patch.object(onboarding, "node_step", return_value={"id": "node", "state": "ok"}), \
                mock.patch.object(onboarding, "engines", return_value={}), mock.patch.object(roles, "available_models", return_value=[]), \
                mock.patch.object(onboarding.os3, "app_owned", return_value=True), mock.patch.object(onboarding.os3, "node_id", return_value=None):
            o = onboarding.status(cfg)
        self.assertEqual((o["endpoint"], o["endpoint_alt"], o["os3_model"], o["agent_app"]),
                         ("http://localhost:11500/v1", "http://127.1:11500/v1", "os3-router", True))


if __name__ == "__main__":
    unittest.main()
