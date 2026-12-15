"""Claude: the fixed preamble and the application's tool list go to a new session's system prompt (--append-system-prompt),
where Claude Code puts its cache point, so fresh sessions with the same tools share a cached prefix. Same words, same
order; a session keeps exactly the text it started with, and one started in the old format resumes as before.
Offline: Claude Code is never started."""
import os, sys, tempfile, unittest
from unittest import mock

os.environ.setdefault("CODEX_OS3_HOME", tempfile.mkdtemp(prefix="cxos3-test-"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from codex_os3 import claude_runner, config, engine, platform_util, prompt as P, roles, sessions, store  # noqa: E402

TOOLS = [{"type": "function", "function": {"name": "create_task", "description": "Make a task", "parameters": {"type": "object"}}},
         {"type": "function", "function": {"name": "shell", "description": "Run a command", "parameters": {"type": "object"}}}]
NEW_TOOL = {"type": "function", "function": {"name": "brand_new_tool", "description": "Added later", "parameters": {}}}
SYSM = {"role": "system", "content": "You are a helpful rabbit."}
REPLY = '{"kind":"tool_call","content":"","calls":[{"tool":"create_task","arguments_json":"{}"}]}'


class ToolsInSystemPrompt(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.cfg = dict(config.load(), engine="exec", role_routing=False)
        # Claude Code counts as installed (claude_runner.run is faked), so the Claude model is not swapped for Codex
        installed = mock.patch.object(roles, "claude_installed", return_value=True)
        installed.start()
        self.addCleanup(installed.stop)

    def fake(self, thread):
        def run(cfg, prompt, model, schema, alive, images, resume, keep, **kw):
            self.seen.append({"prompt": prompt, "resume": resume, "keep": keep, "append": kw.get("append")})
            return REPLY, {}, resume or thread, None
        return mock.patch.object(claude_runner, "run", side_effect=run)

    def turn(self, msgs, tools=TOOLS, thread="CL-new", cfg=None):
        t = engine.Turn(cfg or self.cfg, {"model": "claude-sonnet-5", "messages": msgs, "tools": tools}, lambda: True)
        with self.fake(thread):
            reply, _ = t.run()
        return t, reply

    @staticmethod
    def answered(msgs, reply):
        return msgs + [reply, {"role": "tool", "tool_call_id": reply["tool_calls"][0]["id"], "content": "ok"}]

    def test_same_words_same_order(self):
        msgs = [SYSM, {"role": "user", "content": "hi"}]
        for own in (False, True):
            full = P.flatten(msgs, TOOLS, own_images=own)
            rest = P.flatten(msgs, TOOLS, own_images=own, head=False)
            self.assertEqual(P.preamble(TOOLS, own) + "\n\n" + rest, full)  # only where the text sits changes
            self.assertNotIn("Application tools:", rest)
        self.assertEqual(P.flatten(msgs, TOOLS, header=False), P.flatten(msgs, TOOLS, header=False, head=False))

    def test_cmd(self):
        with mock.patch.object(claude_runner, "supports", return_value=False):
            cmd = claude_runner.build_cmd({"effort": "low"}, "claude-sonnet-5", resume="abc", append="TOOLS TEXT")
            self.assertEqual(cmd[cmd.index("--append-system-prompt") + 1], "TOOLS TEXT")
            self.assertNotIn("--append-system-prompt", claude_runner.build_cmd({"effort": "low"}, "claude-sonnet-5"))

    @unittest.skipIf(os.name == "nt", "Windows keeps the tools in the prompt; covered by test_stays_in_the_prompt_where_the_flag_cannot_carry_it")
    def test_fresh_session_then_resume_keeps_the_same_system_text(self):
        msgs = [SYSM, {"role": "user", "content": "fresh then resume"}]
        _, reply = self.turn(msgs, thread="CL-1")
        first = self.seen[0]
        self.assertEqual((first["resume"], first["keep"]), (None, True))
        self.assertEqual(first["append"], P.preamble(TOOLS))
        self.assertEqual(first["append"] + "\n\n" + first["prompt"], P.flatten(msgs, TOOLS))
        self.assertEqual(store.thread_sys("CL-1"), first["append"])
        t2, _ = self.turn(self.answered(msgs, reply))
        second = self.seen[1]
        self.assertEqual((second["resume"], second["append"]), ("CL-1", first["append"]))
        self.assertTrue(second["prompt"].startswith("New events since your last reply"))
        sessions.done(t2.task, None, [], False)

    def test_old_format_session_resumes_unchanged(self):
        msgs = [SYSM, {"role": "user", "content": "started before the change"}]
        _, reply = self.turn(msgs, thread="CL-old", cfg=dict(self.cfg, tools_in_system=False))
        self.assertIsNone(self.seen[0]["append"])
        self.assertEqual(self.seen[0]["prompt"], P.flatten(msgs, TOOLS))  # tools in the first message, as before
        self.assertIsNone(store.thread_sys("CL-old"))
        t2, _ = self.turn(self.answered(msgs, reply))  # now with the change switched on
        self.assertEqual((self.seen[1]["resume"], self.seen[1]["append"]), ("CL-old", None))
        self.assertNotIn("Application tools:", self.seen[1]["prompt"])
        sessions.done(t2.task, None, [], False)

    @unittest.skipIf(os.name == "nt", "Windows keeps the tools in the prompt; covered by test_stays_in_the_prompt_where_the_flag_cannot_carry_it")
    def test_tool_change_mid_session_never_reaches_the_flag(self):
        msgs = [SYSM, {"role": "user", "content": "tools change later"}]
        t1, reply = self.turn(msgs, thread="CL-2")
        started = P.preamble(TOOLS)
        store.thread_sys_put("CL-2", P.preamble(TOOLS + [NEW_TOOL]))  # never replaces what the session started with
        self.assertEqual(store.thread_sys("CL-2"), started)
        t2 = engine.Turn(self.cfg, {"model": "claude-sonnet-5", "messages": self.answered(msgs, reply),
                                    "tools": TOOLS + [NEW_TOOL]}, lambda: True)
        t2.note = "Your tools changed: brand_new_tool was added."  # (the change note, as sessions.changes writes it)
        _, prompt = t2.build(full=False, delta=t2.msgs[-1:])
        with self.fake("unused"):
            t2.codex(prompt, resume="CL-2", keep=True)
        sent = self.seen[-1]
        self.assertEqual((sent["resume"], sent["append"]), ("CL-2", started))
        self.assertNotIn("brand_new_tool", sent["append"])
        self.assertTrue(sent["prompt"].startswith("Your tools changed: brand_new_tool"))  # the change goes in the note
        sessions.done(t1.task, None, [], False)
        store.request_end(t2.rid, status="ok")

    def test_stays_in_the_prompt_where_the_flag_cannot_carry_it(self):
        msgs = [SYSM, {"role": "user", "content": "no flag"}]
        for patch in (mock.patch.object(platform_util, "WINDOWS", True), mock.patch.object(claude_runner, "APPEND_MAX", 10)):
            with patch:
                t = engine.Turn(self.cfg, {"model": "claude-sonnet-5", "messages": msgs, "tools": TOOLS}, lambda: True)
                _, prompt = t.build(full=True)
                self.assertIsNone(t.fresh_sys)
                self.assertEqual(prompt, P.flatten(msgs, TOOLS))
                store.request_end(t.rid, status="ok")
        t = engine.Turn(self.cfg, {"model": "gpt-6-luna", "messages": msgs, "tools": TOOLS}, lambda: True)  # Codex
        self.assertEqual(t.build(full=True)[1], P.flatten(msgs, TOOLS))
        store.request_end(t.rid, status="ok")


if __name__ == "__main__":
    unittest.main()
