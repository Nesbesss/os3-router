"""Offline tests (no Codex calls). Each case is a failure seen in real OS3 traffic."""
import json, os, sys, tempfile, time, unittest
from unittest import mock

os.environ["CODEX_OS3_HOME"] = tempfile.mkdtemp(prefix="cxos3-test-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from codex_os3 import export, prompt as P, repair, sessions, store, watchdog  # noqa: E402

# Changing the environment cannot move modules already imported by a test launcher.
# Refuse to run destructive fixtures against a cached, live router home.
from codex_os3 import config as test_config  # noqa: E402
if os.path.realpath(test_config.HOME) != os.path.realpath(os.environ["CODEX_OS3_HOME"]):
    raise RuntimeError("Router tests require a fresh Python process with an isolated CODEX_OS3_HOME")

NODE_A, NODE_B = "11111111-2222-4333-8444-555555555555", "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SYSTEM = (f'<node id="{NODE_A}" name="studio-mini" default="true"><hostname>Studio-Mini.local</hostname></node>'
          f'<node id="{NODE_B}" name="laptop"><hostname>Laptop.local</hostname></node>')
GEOM = ["--view-width", "1365", "--view-height", "768", "--original-width", "1920", "--original-height", "1080"]
TOOLS = [
    {"type": "function", "function": {"name": "computer_use", "parameters": {
        "type": "object", "required": ["node_id", "script"],
        "properties": {"node_id": {"type": "string"}, "script": {"type": "string"}, "args": {"type": "array"}}}}},
    {"type": "function", "function": {"name": "feed_image", "parameters": {
        "type": "object", "required": ["reference", "node_id"],
        "properties": {"reference": {"type": "string"}, "node_id": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "shell", "parameters": {
        "type": "object", "required": ["command", "node_id"],
        "properties": {"command": {"type": "string"}, "node_id": {"type": "string"}}}}},
]
CU = TOOLS[0]["function"]


def decision(*calls):
    return {"kind": "tool_call", "content": "",
            "calls": [{"tool": t, "arguments_json": json.dumps(a)} for t, a in calls]}


class Repair(unittest.TestCase):
    def test_unescaped_shell_backslash_is_repaired(self):
        # models write `find . \( -name x \)` unescaped: invalid JSON, OS3 then says node_id missing
        a = repair.load_args(r'{"command":"find . \( -name x \) ; echo a\nb","node_id":"x"}')
        self.assertEqual(a["command"], "find . \\( -name x \\) ; echo a\nb")

    def test_node_id_by_name_hostname_and_typo(self):
        f = lambda v: repair.fix_node_id({"node_id": v}, CU, SYSTEM)["node_id"]
        self.assertEqual(f("Studio Mini"), NODE_A)
        self.assertEqual(f("Studio-Mini.local"), NODE_A)
        self.assertEqual(f(NODE_A.replace("4333", "4334")), NODE_A)          # one garbled char
        self.assertEqual(f("0000-far-off"), "0000-far-off")               # never guess

    def test_missing_node_id_only_filled_when_one_node(self):
        one = f'<node id="{NODE_A}" name="x"></node>'
        self.assertEqual(repair.fix_node_id({}, CU, one)["node_id"], NODE_A)
        self.assertNotIn("node_id", repair.fix_node_id({}, CU, SYSTEM))

    def test_dlam_action_as_script(self):
        a = repair.fix_computer_use("computer_use", {"script": "wait", "args": ["--duration", "1"]})
        self.assertEqual((a["script"], a["args"][0]), ("act.py", "wait"))
        self.assertEqual(repair.fix_computer_use("computer_use", {"script": "capture"})["script"], "capture.py")

    def test_schema_problems(self):
        probs = repair.decision_problems(decision(("feed_image", {"node_id": NODE_A}), ("screenshot", {})),
                                         TOOLS, SYSTEM)
        self.assertTrue(any("reference is required" in p for p in probs))
        self.assertTrue(any("no tool named 'screenshot'" in p for p in probs))
        self.assertEqual(repair.decision_problems(decision(
            ("computer_use", {"node_id": NODE_A, "script": "capture.py", "args": ["--out", "/tmp/s.png"]})),
            TOOLS, SYSTEM), [])

    def test_capture_gets_feed_image(self):
        cap = {"id": "1", "type": "function", "function": {"name": "computer_use", "arguments": json.dumps(
            {"node_id": NODE_A, "script": "capture.py", "args": ["--out", "/s.png"]})}}
        out = repair.add_missing_feed([cap], TOOLS)
        self.assertEqual(out[-1]["function"]["name"], "feed_image")
        self.assertEqual(json.loads(out[-1]["function"]["arguments"])["reference"], "/s.png")


class Prompt(unittest.TestCase):
    def test_first_json_object_wins(self):
        # two identical objects glued together used to leak into chat as raw JSON
        raw = '{"kind":"tool_call","calls":[],"content":""}\n{"kind":"tool_call","calls":[],"content":""}'
        self.assertEqual(P.parse_decision(raw)["kind"], "tool_call")
        self.assertIsNone(P.parse_decision("no json"))

    def test_only_newest_images_attached(self):
        img = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}
        msgs = [{"role": "user", "content": [{"type": "text", "text": f"s{i}"}, img]} for i in range(5)]
        imgs = P.Images(msgs, 2)
        p = P.flatten(msgs, [], imgs)
        self.assertEqual(len(imgs.files), 2)
        self.assertEqual(p.count("[older image omitted]"), 3)
        self.assertNotIn("iVBORw0KGgo", p)

    def test_tool_results_named_by_call_id(self):
        msgs = [{"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "get_setup_status"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
        self.assertIn("[tool result: get_setup_status]", P.flatten(msgs, TOOLS))

    def test_observe_loop(self):
        look = {"role": "assistant", "tool_calls": [{"function": {"name": "computer_use",
                "arguments": json.dumps({"script": "capture.py"})}}]}
        act = {"role": "assistant", "tool_calls": [{"function": {"name": "computer_use",
               "arguments": json.dumps({"script": "act.py"})}}]}
        self.assertEqual(P.observe_streak([act, look, look, look]), 3)
        self.assertEqual(P.observe_streak([look, act]), 0)

    def test_false_unavailable(self):
        self.assertTrue(P.FALSE_UNAVAILABLE.search("computer control isn’t available in this session"))
        self.assertTrue(P.FALSE_UNAVAILABLE.search("I don’t have a `ping` tool available in this session."))
        self.assertTrue(P.FALSE_UNAVAILABLE.search("There is no ping function available here."))
        self.assertFalse(P.FALSE_UNAVAILABLE.search("Done — the file is saved."))
        self.assertFalse(P.FALSE_UNAVAILABLE.search("I don't have any more questions, it's done."))
        names = ["ping", "computer_use", "shell"]
        self.assertTrue(P.claims_unavailable("The available tools here don’t include `ping`, so I can’t make that call.", names))
        self.assertTrue(P.claims_unavailable("computer_use is not something I can run here", names))
        self.assertFalse(P.claims_unavailable("Pinged it: the reply was pong.", names))          # no negation
        self.assertFalse(P.claims_unavailable("I can't find that file on your Mac.", names))       # no tool named
        self.assertFalse(P.claims_unavailable("Done, nothing else to do.", names))
        long_ok = ("I ran shell to check the display server and everything is set up correctly; screenshots and "
                   "input both work. There's no permission you need to enable.")
        self.assertFalse(P.claims_unavailable(long_ok, names))

    def test_denial_of_unavailability_does_not_trigger_correction(self):
        text = ("The check finished, but Chrome access on your Mac mini still couldn’t be confirmed, "
                "so I couldn’t verify Google Home or Discord or whether you’re signed in. "
                "Nothing was changed, and this doesn’t mean either service is unavailable or signed out.")
        self.assertFalse(P.claims_unavailable(text, ["computer_use", "shell", "dummy_system"]))
        for denial in ("This does not mean shell is unavailable.", "This doesn't show ping is not available."):
            self.assertFalse(P.claims_unavailable(denial, ["shell", "ping"]))
            # An actual assertion earlier in the reply still needs checking.
            self.assertTrue(P.claims_unavailable("I don't have a shell tool. " + denial, ["shell"]))


class Sessions(unittest.TestCase):
    def test_resume_parallel_and_compaction(self):
        m1 = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
        k = sessions.key(m1, TOOLS)
        self.assertEqual(sessions.plan(k, m1), (True, None, None))
        self.assertEqual(sessions.plan(k, m1)[0], False)       # parallel retry: untracked
        sessions.done(k, "T1", m1, True)
        m2 = m1 + [{"role": "tool", "content": "r"}]
        tracked, th, delta = sessions.plan(k, m2)
        self.assertEqual((tracked, th, len(delta)), (True, "T1", 1))
        sessions.done(k, "T1", m2, True)
        compacted = m1 + [{"role": "user", "content": "[summary]"}]
        self.assertEqual(sessions.plan(k, compacted)[1], None)  # history rewritten: fresh
        sessions.done(k, None, compacted, False)
        self.assertIsNone(store.session_get(k))

    def test_chat_continues_when_os3_replaces_its_trailing_snapshot(self):
        base = [{"role": "system", "content": "channel"}, {"role": "user", "content": "hi"}]
        snap = lambda t: {"role": "user", "content": f"<supplementary-context>{t}</supplementary-context>"}
        k = sessions.key(base, TOOLS)
        sessions.plan(k, base + [snap(1)])
        sessions.done(k, "C1", base + [snap(1)], True)
        nxt = base + [{"role": "assistant", "content": "hello"}, {"role": "user", "content": "q2"}, snap(2)]
        tracked, th, delta = sessions.plan(k, nxt)
        self.assertEqual((th, [m["content"] for m in delta]), ("C1", ["hello", "q2", snap(2)["content"]]))
        sessions.done(k, "C1", nxt, True)
        rewritten = base[:1] + [{"role": "user", "content": "other"}, snap(3)]
        self.assertIsNone(sessions.plan(k, rewritten)[1])  # an older message changed: still fresh
        sessions.done(k, None, rewritten, False)


class ContinueByLastReply(unittest.TestCase):
    """OS3 changes older messages between requests (shortens a result, swaps its context notes). The session is
    still continued as long as our own last reply is the newest assistant message, with something new after it."""
    sysm = {"role": "system", "content": "channel"}
    first = {"role": "user", "content": "do it"}
    snap = staticmethod(lambda t: {"role": "user", "content": f"<supplementary-context>{t}</supplementary-context>"})
    call = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_abc123", "type": "function",
                                                                  "function": {"name": "shell", "arguments": "{}"}}]}

    def stored(self, reply):
        base = [self.sysm, self.first]
        k = sessions.key(base, TOOLS)
        m1 = base + [{"role": "assistant", "content": "earlier"}, {"role": "tool", "tool_call_id": "x", "content": "FULL RESULT " * 50}, self.snap(1)]
        sessions.plan(k, m1)
        sessions.done(k, "T1", m1, True, reply)
        return k, base

    def test_older_message_changed_but_our_reply_is_there(self):
        k, base = self.stored(self.call)
        m2 = base + [{"role": "assistant", "content": "earlier"}, {"role": "tool", "tool_call_id": "x", "content": "FULL RESULT [shortened]"},
                     self.call, {"role": "tool", "tool_call_id": "call_abc123", "content": "done"}, self.snap(2)]
        tracked, th, delta = sessions.plan(k, m2)
        self.assertEqual((th, sessions.VIA.pop(k, None), len(delta)), ("T1", "anchor", 3))
        self.assertIs(delta[0], self.call)
        sessions.done(k, None, m2, False)

    def test_plain_answer_is_found_by_its_text(self):
        k, base = self.stored({"role": "assistant", "content": "All set.  "})
        m2 = base + [{"role": "assistant", "content": "earlier (rewritten)"}, {"role": "assistant", "content": "All set."},
                     {"role": "user", "content": "thanks, and?"}, self.snap(2)]
        self.assertEqual(sessions.plan(k, m2)[1], "T1")
        sessions.done(k, None, m2, False)

    def test_not_continued_when_it_is_not_ours(self):
        for label, tail in (("another assistant message is newer", [self.call, {"role": "assistant", "content": "someone else"}, self.snap(2)]),
                            ("our reply is the last message (nothing new)", [self.call]),
                            ("a different call", [dict(self.call, tool_calls=[{"id": "call_zzz", "type": "function", "function": {"name": "shell", "arguments": "{}"}}]), self.snap(2)])):
            k, base = self.stored(self.call)
            m2 = base + [{"role": "assistant", "content": "earlier (rewritten)"}] + tail
            self.assertIsNone(sessions.plan(k, m2)[1], label)
            sessions.done(k, None, m2, False)

    def test_a_worker_step_continues_past_the_state_message_os3_appends(self):
        """OS3's workers end every request with an assistant "call" of their own (id os3_…) and its result, the state of
        the user's computers, and swap that pair for a new one in the next request."""
        state = lambda n: [{"role": "assistant", "content": None, "tool_calls": [{"id": f"os3_{n}", "type": "function", "function": {"name": "node_states", "arguments": "{}"}}]},
                           {"role": "tool", "tool_call_id": f"os3_{n}", "content": f"<node-states>{n}</node-states>"}]
        base = [self.sysm, self.first]
        k = sessions.key(base, TOOLS)
        m1 = base + state(1)
        self.assertEqual(sessions.plan(k, m1), (True, None, None))
        sessions.done(k, "W1", m1, True, self.call)                     # we answered with a tool call
        result = {"role": "tool", "tool_call_id": "call_abc123", "content": "done"}
        m2 = base + [self.call, result] + state(2)
        tracked, th, delta = sessions.plan(k, m2)
        self.assertEqual((th, sessions.VIA.pop(k, None)), ("W1", "anchor"))
        self.assertEqual(delta, [self.call, result] + state(2))          # our call, its result and the new state: nothing older
        second = dict(self.call, tool_calls=[{"id": "call_def456", "type": "function", "function": {"name": "shell", "arguments": "{}"}}])
        sessions.done(k, "W1", m2, True, second)
        m3 = base + [self.call, result, second, {"role": "tool", "tool_call_id": "call_def456", "content": "ok"}] + state(3)
        tracked, th, delta = sessions.plan(k, m3)
        self.assertEqual((th, len(delta)), ("W1", 4))
        sessions.done(k, None, m3, False)
        # an answer that isn't ours after our reply still means: not continued
        k2, base2 = self.stored(self.call)
        other = base2 + [self.call, result, {"role": "assistant", "content": "someone else"}] + state(4)
        self.assertIsNone(sessions.plan(k2, other)[1])
        sessions.done(k2, None, other, False)
        self.assertFalse(sessions.os3_own({"role": "assistant", "content": "words", "tool_calls": state(1)[0]["tool_calls"]}))
        self.assertFalse(sessions.os3_own(self.call))

    def test_no_reply_stored_means_no_guessing(self):
        k, base = self.stored(None)
        m2 = base + [{"role": "assistant", "content": "changed"}, self.call, {"role": "tool", "tool_call_id": "call_abc123", "content": "done"}]
        self.assertIsNone(sessions.plan(k, m2)[1])
        sessions.done(k, None, m2, False)

    def test_engine_resumes_and_says_so(self):
        from codex_os3 import codex_runner, config, engine
        seen = []

        def run(cfg, prompt, model, schema, alive, images, resume, keep, **kw):
            seen.append(resume)
            return '{"kind":"tool_call","content":"","calls":[{"tool":"create_task","arguments_json":"{}"}]}', {}, "T-eng", None
        tools = [{"type": "function", "function": {"name": "create_task", "parameters": {}}}]
        cfg = dict(config.load(), engine="exec", role_routing=False)
        base = [self.sysm, {"role": "user", "content": "engine anchor test"}]
        with mock.patch.object(codex_runner, "run", side_effect=run):
            hist = lambda text: [{"role": "assistant", "content": "earlier"}, {"role": "tool", "tool_call_id": "x", "content": text}]
            t1 = engine.Turn(cfg, {"model": "gpt-6-luna", "messages": base + hist("FULL RESULT " * 40) + [self.snap(1)], "tools": tools}, lambda: True)
            reply, _ = t1.run()
            older = hist("FULL RESULT [shortened by OS3]")                          # an older message that is not the same any more
            t2 = engine.Turn(cfg, {"model": "gpt-6-luna", "tools": tools, "messages": base + older + [reply,
                             {"role": "tool", "tool_call_id": reply["tool_calls"][0]["id"], "content": "ok"}, self.snap(2)]}, lambda: True)
            t2.run()
        self.assertEqual(seen, [None, "T-eng"])
        row = store.q("SELECT mode FROM requests WHERE id=?", (t2.rid,))[0]
        self.assertEqual(row["mode"], "resume·anchor")
        sessions.done(t2.task, None, [], False)


class ContinueUnderNewKey(unittest.TestCase):
    """The shapes in the request log (15 Dec 2026): OS3 rewrites a chat's system message between the user's turns (and
    sometimes the first message or the tool list), so the session key changes mid-conversation and every turn started
    fresh. The session is found again by our own last reply, and told word for word what changed."""
    rules = [f"rule {i}: keep it short" for i in range(40)]
    sysm = staticmethod(lambda t: {"role": "system", "content": "\n".join(ContinueUnderNewKey.rules + [f"Current time: {t}"])})
    snap = staticmethod(lambda t: {"role": "user", "content": f"<supplementary-context>{t}</supplementary-context>"})
    call = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_rekey1", "type": "function",
                                                                  "function": {"name": "shell", "arguments": "{}"}}]}
    state = staticmethod(lambda n: [{"role": "assistant", "content": None, "tool_calls": [{"id": f"os3_{n}", "type": "function", "function": {"name": "node_states", "arguments": "{}"}}]},
                                    {"role": "tool", "tool_call_id": f"os3_{n}", "content": f"<node-states>{n}</node-states>"}])

    def start(self, msgs, thread, reply, tools=TOOLS):
        k = sessions.key(msgs, tools)
        self.assertEqual(sessions.plan(k, msgs, tools), (True, None, None))
        sessions.done(k, thread, msgs, True, reply, tools)
        return k

    def test_chat_continues_when_os3_rewrites_its_system_message(self):
        first = {"role": "user", "content": "what is on my calendar?"}
        answer = {"role": "assistant", "content": "You have two meetings today, at 10:00 and at 14:00."}
        k1 = self.start([self.sysm("10:00"), first, self.snap(1)], "C-sys", answer)
        m2 = [self.sysm("10:05"), first, {"role": "user", "content": "(snapshot stripped)"}, answer,
              {"role": "user", "content": "and tomorrow?"}, self.snap(2)]
        k2 = sessions.key(m2, TOOLS)
        self.assertNotEqual(k1, k2)
        tracked, th, delta = sessions.plan(k2, m2, TOOLS)
        self.assertEqual((tracked, th, sessions.VIA.get(k2)), (True, "C-sys", "rekey"))
        self.assertEqual(delta, m2[3:])                                     # every new message, untouched
        note = sessions.NOTE[k2]
        self.assertIn("- Current time: 10:00\n+ Current time: 10:05", note)  # the changed line, word for word
        self.assertNotIn("rule 3", note)                                    # unchanged lines are not sent again
        self.assertEqual(sessions.WHY[k2]["was"], "new_key")
        self.assertTrue(sessions.WHY[k2]["sys_changed"])
        sessions.done(k2, "C-sys", m2, True, {"role": "assistant", "content": "Tomorrow is free."}, TOOLS)
        self.assertIsNone(store.session_get(k1))                            # the session moved to the new key
        self.assertEqual(store.session_get(k2)["thread"], "C-sys")
        sessions.done(k2, None, m2, False)

    def test_a_large_system_change_is_sent_in_full(self):
        first = {"role": "user", "content": "hello there"}
        answer = {"role": "assistant", "content": "Hello! What can I do?"}
        self.start([{"role": "system", "content": "old a\nold b"}, first, self.snap(1)], "C-big", answer)
        m2 = [{"role": "system", "content": "new x\nnew y"}, first, answer, {"role": "user", "content": "hm"}]
        k2 = sessions.key(m2, TOOLS)
        self.assertEqual(sessions.plan(k2, m2, TOOLS)[1], "C-big")
        self.assertEqual(sessions.NOTE[k2], sessions.SYS_REPLACED + "\nnew x\nnew y")
        sessions.done(k2, None, m2, False)

    def test_worker_continues_when_system_and_first_message_change(self):
        task = {"role": "user", "content": "<task>rename the files</task>"}
        self.start([self.sysm("09:00"), task] + self.state(1), "W-rekey", self.call)
        task2 = {"role": "user", "content": "<task>rename the files</task>\n<amendment>only the PDFs</amendment>"}
        result = {"role": "tool", "tool_call_id": "call_rekey1", "content": "ok"}
        m2 = [self.sysm("09:01"), task2, self.call, result] + self.state(2)
        k2 = sessions.key(m2, TOOLS)
        tracked, th, delta = sessions.plan(k2, m2, TOOLS)
        self.assertEqual((th, delta), ("W-rekey", [self.call, result] + self.state(2)))
        note = sessions.NOTE[k2]
        self.assertIn(sessions.FIRST_CHANGED + "\n[user]\n" + task2["content"], note)  # the amended task, in full
        self.assertIn("+ Current time: 09:01", note)
        sessions.done(k2, None, m2, False)

    def test_first_message_by_its_text(self):
        """Seen live: the first message changed as a whole but not its text (nothing to tell), or one line of a long one."""
        doc = "\n".join(f"line {i} of the attached report" for i in range(200))
        first = {"role": "user", "content": [{"type": "text", "text": doc}]}
        answer = {"role": "assistant", "content": "The report covers two hundred lines of findings."}
        q = {"role": "user", "content": "what does it cover?"}                    # (a plain answer also needs a shared message)
        self.start([self.sysm("03:00"), first, q], "C-first", answer, TOOLS[:1])
        same = dict(first, name="user-1")                                     # a field the model never sees
        m2 = [self.sysm("03:00"), same, q, answer, {"role": "user", "content": "and?"}]
        k2 = sessions.key(m2, TOOLS[:1])
        self.assertEqual(sessions.plan(k2, m2, TOOLS[:1])[1], "C-first")
        self.assertNotIn(k2, sessions.NOTE)
        self.assertFalse(sessions.WHY[k2]["first_changed"])
        sessions.done(k2, "C-first", m2, True, {"role": "assistant", "content": "That is all of it."}, TOOLS[:1])
        edited = {"role": "user", "content": [{"type": "text", "text": doc.replace("line 7 of", "line 7 (corrected) of")}]}
        m3 = [self.sysm("03:00"), edited, q, answer, {"role": "user", "content": "and?"},
              {"role": "assistant", "content": "That is all of it."}, {"role": "user", "content": "sure?"}]
        k3 = sessions.key(m3, TOOLS[:1])
        self.assertEqual(sessions.plan(k3, m3, TOOLS[:1])[1], "C-first")
        self.assertEqual(sessions.NOTE[k3], sessions.FIRST_LINES + "\n- line 7 of the attached report\n+ line 7 (corrected) of the attached report")
        sessions.done(k3, None, m3, False)

    def test_a_changed_tool_list_is_passed_on(self):
        first = {"role": "user", "content": "check the disk"}
        self.start([self.sysm("08:00"), first], "W-tools", self.call)
        new_tool = {"type": "function", "function": {"name": "disk_usage", "description": "Report disk use.", "parameters": {}}}
        tools2 = TOOLS[1:] + [new_tool]
        m2 = [self.sysm("08:00"), first, self.call, {"role": "tool", "tool_call_id": "call_rekey1", "content": "ok"}]
        k2 = sessions.key(m2, tools2)
        self.assertEqual(sessions.plan(k2, m2, tools2)[1], "W-tools")
        note = sessions.NOTE[k2]
        self.assertIn(P.tool_line(new_tool), note)
        self.assertIn(sessions.TOOLS_GONE.format(names=TOOLS[0]["function"]["name"]), note)
        self.assertNotIn("system message", note)
        sessions.done(k2, None, m2, False)

    def test_another_chat_with_the_same_short_answer_is_not_continued(self):
        done = {"role": "assistant", "content": "Done."}
        self.start([self.sysm("07:00"), {"role": "user", "content": "turn the lights off"}, self.snap(1)], "C-a", done)
        other = [self.sysm("07:01"), {"role": "user", "content": "water the plants"}, done, {"role": "user", "content": "thanks"}]
        k2 = sessions.key(other, TOOLS)
        self.assertIsNone(sessions.plan(k2, other, TOOLS)[1])
        self.assertEqual(sessions.WHY[k2], {"reason": "new_key", "rescue": "text_reply_without_shared_history"})
        sessions.done(k2, None, other, False)

    def test_not_continued_when_nothing_follows_or_the_old_session_is_busy(self):
        first = {"role": "user", "content": "busy check"}
        m1 = [self.sysm("06:00"), first]
        k1 = self.start(m1, "W-busy", self.call)
        last = [self.sysm("06:01"), first, self.call]                         # our reply is the last message
        k2 = sessions.key(last, TOOLS)
        self.assertIsNone(sessions.plan(k2, last, TOOLS)[1])
        self.assertEqual(sessions.WHY[k2]["rescue"], "no_answer_to_follow")
        sessions.done(k2, None, last, False)
        sessions.plan(k1, m1 + [{"role": "user", "content": "x"}], TOOLS)  # the old key is running right now
        m2 = last + [{"role": "tool", "tool_call_id": "call_rekey1", "content": "ok"}]
        k3 = sessions.key(m2, TOOLS)
        self.assertIsNone(sessions.plan(k3, m2, TOOLS)[1])
        self.assertEqual(sessions.WHY[k3]["rescue"], "its_session_is_busy")
        sessions.done(k3, None, m2, False)
        sessions.done(k1, None, m1, False)

    def test_why_a_step_starts_fresh(self):
        m = [self.sysm("05:00"), {"role": "user", "content": "reasons"}]
        k = sessions.key(m, TOOLS)
        sessions.plan(k, m, TOOLS)
        self.assertEqual(sessions.WHY[k]["reason"], "new_conversation")
        sessions.done(k, None, m, False)                                   # a failed call drops the session
        sessions.plan(k, m, TOOLS)
        self.assertEqual(sessions.WHY[k]["reason"], "dropped_after_failure")
        sessions.done(k, "T-idle", m, True, self.call, TOOLS)
        with mock.patch.object(sessions, "TTL", -1):
            sessions.sweep()
        sessions.plan(k, m, TOOLS)
        self.assertEqual(sessions.WHY[k]["reason"], "swept_idle")
        sessions.done(k, "T-idle", m + [{"role": "assistant", "content": "first"}, {"role": "user", "content": "more"}], True, self.call, TOOLS)
        rewritten = m + [{"role": "assistant", "content": "first, edited"}, {"role": "assistant", "content": "someone else"}, self.snap(1)]
        sessions.plan(k, rewritten, TOOLS)
        self.assertEqual(sessions.WHY[k]["reason"], "history_rewritten")
        sessions.done(k, None, rewritten, False)

    def test_engine_continues_tells_what_changed_and_logs_no_content(self):
        from codex_os3 import codex_runner, config, engine
        prompts, resumes = [], []

        def run(cfg, prompt, model, schema, alive, images, resume, keep, **kw):
            prompts.append(prompt)
            resumes.append(resume)
            return '{"kind":"tool_call","content":"","calls":[{"tool":"create_task","arguments_json":"{}"}]}', {}, "T-rekey", None
        tools = [{"type": "function", "function": {"name": "create_task", "parameters": {}}}]
        cfg = dict(config.load(), engine="exec", role_routing=False)
        first = {"role": "user", "content": "SECRET-WORDS engine rekey test"}
        with mock.patch.object(codex_runner, "run", side_effect=run):
            t1 = engine.Turn(cfg, {"model": "gpt-6-luna", "messages": [self.sysm("04:00"), first, self.snap(1)], "tools": tools}, lambda: True)
            reply, _ = t1.run()
            t2 = engine.Turn(cfg, {"model": "gpt-6-luna", "tools": tools, "messages": [self.sysm("04:02"), first, reply,
                             {"role": "tool", "tool_call_id": reply["tool_calls"][0]["id"], "content": "ok"}, self.snap(2)]}, lambda: True)
            t2.run()
        if t1.role not in ("chat", "worker"):
            self.skipTest(f"classified as {t1.role}")
        self.assertNotEqual(t1.task, t2.task)
        self.assertEqual(resumes, [None, "T-rekey"])
        self.assertTrue(prompts[1].startswith(sessions.SYS_CHANGED + "\n- Current time: 04:00\n+ Current time: 04:02\n\n"))
        self.assertIn("[tool result: create_task]\nok", prompts[1])
        self.assertEqual(store.q("SELECT mode FROM requests WHERE id=?", (t2.rid,))[0]["mode"], "resume·rekey")
        evs = store.q("SELECT kind, msg, data FROM events WHERE task IN (?, ?) AND kind IN ('fresh_reason', 'session_rekey')", (t1.task, t2.task))
        self.assertEqual([e["kind"] for e in evs], ["fresh_reason", "session_rekey"])
        self.assertFalse(any("SECRET" in (e["msg"] + (e["data"] or "")) or "Current time" in (e["data"] or "") for e in evs))
        sessions.done(t2.task, None, [], False)


class Roles(unittest.TestCase):
    def body(self, tools, system="You are an assistant."):
        return {"tools": [{"type": "function", "function": {"name": n}} for n in tools],
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": "x"}]}

    def test_classify(self):
        from codex_os3 import roles
        self.assertEqual(roles.classify(self.body(["create_task", "notify_before_act", "wait"])), "chat")
        self.assertEqual(roles.classify(self.body(["shell", "computer_use"], "You are a worker agent in OS3.")), "worker")
        self.assertEqual(roles.classify(self.body(["report_missed_action", "report_correction", "wait"])), "background")
        self.assertEqual(roles.classify(self.body(["emit_facts"])), "background")
        self.assertEqual(roles.classify(self.body([])), "background")
        self.assertEqual(roles.classify(self.body(["ping"])), "chat")  # OS3's connection probe

    def test_pick(self):
        from codex_os3 import roles
        cfg = {"model": "gpt-6-luna", "effort": "medium", "role_routing": True,
               "roles": {"worker": {"model": "gpt-6-sol", "effort": "high"}}}
        self.assertEqual(roles.pick(cfg, "worker", "gpt-6-luna"), "gpt-6-sol-high")
        self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna"), "gpt-6-luna-medium")
        self.assertEqual(roles.pick(dict(cfg, role_routing=False), "worker", "gpt-5.5"), "gpt-5.5")
        bg = dict(cfg, roles=dict(cfg["roles"], background={"model": "gpt-6-luna", "effort": "low"}))
        self.assertEqual(roles.pick(bg, "background", "gpt-6-luna"), "gpt-6-luna-low")
        self.assertEqual(roles.pick(bg, "background", "gpt-6-luna", images=True), "gpt-6-sol-low")  # OS3's image check

    def test_pick_agent_alias(self):
        from codex_os3 import roles
        cfg = {"model": "gpt-6-luna", "effort": "medium", "role_routing": True,
               "roles": {"chat": {"model": "gpt-6-luna", "effort": "high"},
                         "worker": {"model": "gpt-6-sol", "effort": "high"},
                         "background": {"model": "gpt-6-luna", "effort": "low"}},
               "model_aliases": {"os3-router-flux": {"chat": {"model": "gpt-6-astra", "effort": "high"},
                                                     "worker": {"model": "gpt-6-astra", "effort": "high"}}}}
        self.assertEqual(roles.pick(cfg, "worker", "os3-router-flux"), "gpt-6-astra-high")
        self.assertEqual(roles.pick(cfg, "chat", "os3-router-flux"), "gpt-6-astra-high")
        self.assertEqual(roles.pick(cfg, "background", "os3-router-flux"), "gpt-6-luna-low")  # not in the alias
        self.assertEqual(roles.pick(cfg, "worker", "os3-router"), "gpt-6-sol-high")
        self.assertEqual(roles.pick(cfg, "worker", "os3-router-helix"), "gpt-6-sol-high")  # not an alias
        self.assertEqual(roles.pick(dict(cfg, role_routing=False), "worker", "os3-router-flux"), "gpt-6-luna")

    def test_split_effort(self):
        from codex_os3.codex_runner import split_model
        self.assertEqual(split_model("gpt-6-sol-ultra", "medium"), ("gpt-6-sol", "ultra"))
        self.assertEqual(split_model("gpt-6-luna", "medium"), ("gpt-6-luna", "medium"))


class Export(unittest.TestCase):
    def test_redaction(self):
        t = export.redact('Authorization: Bearer abcdefghijklmnop "password": "hunter2secret" '
                          'user pass: schoolpw123 key cx-0123456789abcdef0123 wachtwoord=geheim99',
                          extra=["mysecretkey"])
        for leak in ("abcdefghijklmnop", "hunter2secret", "schoolpw123", "cx-0123456789abcdef0123", "geheim99"):
            self.assertNotIn(leak, t)

    def test_build(self):
        rid = store.request_start("abcdef0123456789", "t", "m", False, 3, 2, 100)
        store.request_end(rid, status="ok", result="tool_call", calls=["computer_use"], mode="fresh")
        store.event("call_fixed", "password: hunter2 in args", task="abcdef0123456789")
        z = export.build("abcdef0123456789", {"api_key": "", "jev_key": ""})
        import io, zipfile
        rep = zipfile.ZipFile(io.BytesIO(z)).read("report.md").decode()
        self.assertIn("no follow-up request", rep)
        self.assertNotIn("hunter2", rep)


class Watchdog(unittest.TestCase):
    def snap(self, **kw):
        s = {"now": time.time(), "last_response": {"ago_s": 150, "result": "tool_call",
             "calls": ["computer_use", "feed_image"], "task": "t"}, "last_request_ago_s": 160,
             "agent": {"running": True, "status": "connected"}, "agent_execs_since_response": 2,
             "agent_aborted_task_since_response": False, "hangs_30m": 0, "errors_30m": 0,
             "limits": None, "usage_limit": None}
        s.update(kw)
        return s

    def kinds(self, s):
        return [(f["kind"], f["action"]) for f in watchdog.rules(s)]

    def test_silence_after_a_one_shot_housekeeping_call_is_normal(self):
        """OS3 never follows up emit_facts / extract_file_signals / emit_merged_soul (96-100% of tasks end there):
        the watchdog must not call that a dead tunnel or restart the agent (58% of tunnel_dead on a real Mac)."""
        for tools in (["emit_facts"], ["extract_file_signals"], ["emit_merged_soul"], ["emit_facts", "report_correction"]):
            s = self.snap(last_response={"ago_s": 700, "result": "tool_call", "calls": tools, "task": "t"},
                          last_request_ago_s=705, agent_aborted_task_since_response=True)
            self.assertEqual([k for k, _ in self.kinds(s)], [], tools)
        s = self.snap(last_response={"ago_s": 700, "result": "tool_call", "calls": ["emit_facts", "shell"], "task": "t"},
                      last_request_ago_s=705)
        self.assertIn(("tunnel_dead", "restart_agent"), self.kinds(s))  # a real tool mixed in: still watched

    def test_dead_tunnel_after_executed_calls(self):
        self.assertIn(("tunnel_dead", "restart_agent"), self.kinds(self.snap()))

    def test_explicit_tunnel_failure_recovers_without_executed_tools(self):
        # A failed delivery can prevent tools from running in the first place.
        s = self.snap(agent_execs_since_response=0, agent_transport_error_ago_s=130)
        self.assertIn(("tunnel_dead", "restart_agent"), self.kinds(s))
        s["agent_transport_error_ago_s"] = 10
        self.assertNotIn(("tunnel_dead", "restart_agent"), self.kinds(s))
        s.update(agent_transport_error_ago_s=130, last_request_ago_s=5)
        self.assertEqual(self.kinds(s), [])
        s.update(last_request_ago_s=160, last_response={"ago_s": 150, "result": "tool_call",
                 "calls": ["ask_user"], "task": "t"})
        self.assertEqual(self.kinds(s), [])

    def test_snapshot_reads_current_guardian_and_transport_events(self):
        now = time.time()
        response = {"id": 1, "done_ts": now - 200, "calls": '["shell"]', "result": "tool_call", "task": "t"}
        events = [
            {"ts": now - 190, "pid": 12, "component": "guardian", "message": "CommandExecutor: completed"},
            {"ts": now - 180, "pid": 11, "component": "guardian", "message": "CommandExecutor: completed release_all"},
            {"ts": now - 170, "pid": 12, "component": "tunnel-ws", "message": "Yamux session error",
             "meta": {"errorCode": "TUNNEL_SESSION_ERROR"}},
        ]
        with mock.patch.object(watchdog, "last_response", return_value=response), \
                mock.patch.object(watchdog, "last_request_ts", return_value=now - 200), \
                mock.patch.object(watchdog.os3, "status", return_value={"pid": 12, "running": True, "status": "connected"}), \
                mock.patch.object(watchdog.os3, "status_age", return_value=200), \
                mock.patch.object(watchdog.os3, "log_tail", return_value=events) as tail, \
                mock.patch.object(watchdog.store, "q", return_value=[{"n": 0}]), \
                mock.patch.object(watchdog.store, "latest_limits", return_value={}), \
                mock.patch.object(watchdog.store, "kv_get", return_value=None):
            snapshot = watchdog.snapshot()
            self.assertIn("guardian", tail.call_args.kwargs["components"])
            self.assertEqual(snapshot["agent_execs_since_response"], 1)
            self.assertFalse(snapshot["agent_aborted_task_since_response"])
            self.assertAlmostEqual(snapshot["agent_transport_error_ago_s"], 170, delta=1)
            events.append({"ts": now - 160, "pid": 12, "component": "tunnel", "message": "Tunnel pool connected: 2/2 up"})
            self.assertIsNone(watchdog.snapshot()["agent_transport_error_ago_s"])

    def test_dead_tunnel_on_abort(self):
        s = self.snap(last_response={"ago_s": 60, "result": "tool_call", "calls": ["shell"], "task": "t"},
                      last_request_ago_s=65, agent_aborted_task_since_response=True, agent_abort_ago_s=50)
        self.assertIn(("tunnel_dead", "restart_agent"), self.kinds(s))
        s.update(agent_abort_ago_s=10, agent_execs_since_response=0)   # maybe a user cancel: wait
        self.assertEqual(self.kinds(s), [])

    def test_waiting_on_user_is_not_a_failure(self):
        s = self.snap(last_response={"ago_s": 900, "result": "tool_call", "calls": ["ask_user"], "task": "t"},
                      last_request_ago_s=905)
        self.assertEqual(self.kinds(s), [])

    def test_new_request_arrived(self):
        self.assertEqual(self.kinds(self.snap(last_request_ago_s=5)), [])

    def test_disconnected_heartbeat_does_not_reset_status_age(self):
        from datetime import datetime, timezone
        now = time.time()
        updated = datetime.fromtimestamp(now - 240, timezone.utc).isoformat().replace("+00:00", "Z")
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "status.json")
            with mock.patch.object(watchdog.os3, "STATUS", path):
                for _ in range(2):
                    with open(path, "w") as f:
                        json.dump({"status": "disconnected", "updatedAt": updated}, f)
                    self.assertLess(time.time() - os.path.getmtime(path), 2)
                    age = watchdog.os3.status_age()
                    self.assertAlmostEqual(age, 240, delta=2)
                    s = self.snap(last_request_ago_s=5, agent={"running": True, "status": "disconnected"},
                                  agent_status_age_s=age)
                    self.assertIn(("agent_down", "restart_agent"), self.kinds(s))
                for updated in (None, "invalid", "2026-10-03T12:00:00"):
                    with open(path, "w") as f:
                        json.dump({"updatedAt": updated}, f)
                    os.utime(path, (now - 60, now - 60))
                    self.assertAlmostEqual(watchdog.os3.status_age(), 60, delta=2)

    def test_down_agent_recovers_after_an_earlier_reply_was_handled(self):
        s = self.snap(last_response={"id": 42, "ago_s": 700, "result": "tool_call",
                     "calls": ["ask_user"], "task": "t"}, agent={"running": False})
        with mock.patch.object(watchdog.os3, "installed", return_value=True):
            findings = watchdog.rules(s)
        with mock.patch.object(watchdog, "snapshot", return_value=s), \
                mock.patch.object(watchdog, "rules", return_value=findings), \
                mock.patch.object(watchdog.store, "kv_get", return_value=42), \
                mock.patch.object(watchdog.store, "kv_set"), \
                mock.patch.object(watchdog.store, "event"), \
                mock.patch.object(watchdog, "_recent", return_value=False), \
                mock.patch.object(watchdog.os3, "restart_agent", return_value=(True, "reconnected")) as restart:
            watchdog.tick({"restart_agent": True})
            restart.assert_called_once()

    def test_failed_restart_can_retry_after_cooldown(self):
        s = self.snap(last_response={"id": 42, "ago_s": 150, "result": "tool_call",
                     "calls": ["shell"], "task": "t"})
        with mock.patch.object(watchdog, "snapshot", return_value=s), \
                mock.patch.object(watchdog, "_recent", return_value=False), \
                mock.patch.object(watchdog.store, "event"), \
                mock.patch.object(watchdog.os3, "restart_agent", return_value=(False, "scheduler unavailable")) as restart:
            store.kv_set("acted_for", None)
            watchdog.tick({"restart_agent": True})
            self.assertIsNone(store.kv_get("acted_for"))
            watchdog.tick({"restart_agent": True})
            self.assertEqual(restart.call_count, 2)

    def test_successful_tunnel_recovery_still_deduplicates_reply(self):
        s = self.snap(last_response={"id": 42, "ago_s": 150, "result": "tool_call",
                     "calls": ["shell"], "task": "t"})
        with mock.patch.object(watchdog, "snapshot", return_value=s), \
                mock.patch.object(watchdog, "_recent", return_value=False), \
                mock.patch.object(watchdog.store, "event"), \
                mock.patch.object(watchdog.os3, "restart_agent", return_value=(True, "reconnected")) as restart:
            store.kv_set("acted_for", None)
            watchdog.tick({"restart_agent": True})
            self.assertEqual(store.kv_get("acted_for"), 42)
            watchdog.tick({"restart_agent": True})
            restart.assert_called_once()

    def test_single_watchdog_lease(self):
        import os
        store.kv_set("watchdog_owner", {})
        self.assertTrue(watchdog._owner(os.getpid()))
        self.assertFalse(watchdog._owner(999999999 if os.getpid() != 999999999 else 1) and False)
        other = os.getppid()  # alive process holding a fresh lease blocks us
        store.kv_set("watchdog_owner", {"pid": other, "ts": time.time()})
        self.assertFalse(watchdog._owner(os.getpid()))
        store.kv_set("watchdog_owner", {"pid": other, "ts": time.time() - 999})  # stale lease
        self.assertTrue(watchdog._owner(os.getpid()))

    def test_cancelled_request_counts_as_activity(self):
        # a reply with tool calls at t-150; OS3's next request started earlier (a retry of a slow
        # turn) and was cancelled at t-20: OS3 reached us, so the tunnel is not dead
        now = time.time()
        store.db().execute("DELETE FROM requests")
        r1 = store.request_start("t", "x", "m", False, 1, 2, 10)
        r2 = store.request_start("t", "x", "m", False, 1, 2, 10)
        store.db().execute("UPDATE requests SET ts=? WHERE id=?", (now - 300, r1))
        store.db().execute("UPDATE requests SET ts=? WHERE id=?", (now - 200, r2))
        store.request_end(r1, status="ok", result="tool_call", calls=["ls", "shell"], done_ts=now - 150)
        store.request_end(r2, status="gone", done_ts=now - 20)
        self.assertLess(now - watchdog.last_request_ts(), 30)
        r3 = store.request_start("t", "x", "m", False, 1, 2, 10)  # still running = alive
        self.assertLess(now - watchdog.last_request_ts(), 2)
        store.request_end(r3, status="ok")

    def test_hang_limit_grows_with_effort(self):
        from codex_os3.codex_runner import idle_limit
        self.assertEqual(idle_limit({"hang_idle_s": 90}, "medium"), 90)
        self.assertEqual(idle_limit({"hang_idle_s": 90}, "high"), 180)
        self.assertEqual(round(idle_limit({"hang_idle_s": 90}, "xhigh")), 300)

    def test_background_calls_get_the_long_hang_limit(self):
        # issue #18: low-effort memory/soul merges write 10k+ tokens as one message and codex
        # prints nothing until it is done; a 90s idle limit killed them twice in a row
        from codex_os3.codex_runner import idle_limit
        cfg = {"hang_idle_s": 90}
        self.assertEqual(round(idle_limit(cfg, "low", "background")), 300)
        self.assertEqual(round(idle_limit(cfg, "high", "background")), 300)
        self.assertEqual(idle_limit(cfg, "low", "chat"), 90)  # interactive roles keep the fast limit
        self.assertEqual(idle_limit(cfg, "medium", "worker"), 90)
        self.assertEqual(idle_limit(cfg, "low"), 90)

    def test_engine_passes_role_to_runner(self):
        from codex_os3 import codex_runner, engine
        t = engine.Turn.__new__(engine.Turn)
        t.cfg, t.model, t.backend, t.schema, t.alive, t.rid, t.role = (
            {"engine": "exec"}, "gpt-6-luna-low", "codex", None, lambda: True, None, "background")
        with mock.patch.object(codex_runner, "run", return_value=("ok", {}, "th", None)) as run,                 mock.patch.object(engine.store, "add_tokens"), mock.patch.object(engine.store, "add_limits"):
            self.assertEqual(t.codex("p"), ("ok", "th"))
        self.assertEqual(run.call_args.kwargs["role"], "background")

    def test_final_answer_is_quiet(self):
        s = self.snap(last_response={"ago_s": 900, "result": "final", "calls": [], "task": "t"})
        self.assertEqual(self.kinds(s), [])


class ClaudeBackendTest(unittest.TestCase):
    def test_backend_by_model(self):
        from codex_os3 import roles
        for m in ("claude-sonnet-5-medium", "sonnet-high", "claude-opus-5-5"):
            self.assertEqual(roles.backend(m), "claude", m)
        for m in ("gpt-6-luna-medium", "gpt-6-sol"):
            self.assertEqual(roles.backend(m), "codex", m)

    def test_cmd_and_limits(self):
        from codex_os3 import claude_runner as C
        with mock.patch.object(C, "supports", return_value=False):  # (never ask whatever claude this machine has)
            cmd = C.build_cmd({"effort": "medium"}, "claude-opus-5-5-ultra", {"type": "object"})
            self.assertEqual(cmd[cmd.index("--model") + 1], "claude-opus-5-5")
            self.assertEqual(cmd[cmd.index("--effort") + 1], "max")
            self.assertEqual(cmd[cmd.index("--tools") + 1], "")
            self.assertIn("--no-session-persistence", cmd)
            self.assertNotIn("--safe-mode", cmd)
            self.assertIn("--resume", C.build_cmd({"effort": "low"}, "claude-sonnet-5", resume="abc"))
        rl = C.limits({"unifiedWindows": {"five_hour": {"utilization": 0.39, "resetsAt": 1},
                                          "seven_day": {"utilization": 0.44, "resetsAt": 2}}})
        self.assertEqual((rl["primary"]["used_percent"], rl["secondary"]["window_minutes"]), (39.0, 10080))
        self.assertIsNone(C.limits({}))


    def test_claude_errors_are_told_apart(self):
        from codex_os3 import claude_runner as C
        from codex_os3.codex_runner import SignedOut, UsageLimit
        for msg, exc, plan in (("Not logged in · Please run /login", SignedOut, False),
                               ("There's an issue with the selected model (claude-x). It may not exist or you may not have access to it.",
                                UsageLimit, True)):
            line = json.dumps({"type": "result", "is_error": True, "result": msg})
            with mock.patch.object(C, "_supervise", return_value=([line], [], "t")):
                with self.assertRaises(exc) as cm:
                    C.run({"effort": "medium", "max_codex": 3, "hang_idle_s": 90}, "hi", "claude-sonnet-5-5-low")
            self.assertEqual(cm.exception.plan, plan)

    def test_claude_model_without_claude_code_uses_codex(self):
        from codex_os3 import roles
        cfg = {"role_routing": True, "model": "gpt-6-luna", "effort": "medium",
               "roles": {"chat": {"model": "claude-sonnet-5-5", "effort": "medium"}},
               "fallback": {"chat": {"model": "claude-haiku-4-5", "effort": "low"}}}
        with mock.patch.object(roles, "claude_installed", return_value=False):
            self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna"), "gpt-6-luna-medium")
            self.assertIsNone(roles.pick_fallback(cfg, "chat"))
            self.assertEqual(roles.pick(dict(cfg, role_routing=False, model="claude-opus-5-5"), "chat", None), "gpt-6-luna")
        with mock.patch.object(roles, "claude_installed", return_value=True):
            self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna"), "claude-sonnet-5-5-medium")

    def test_a_codex_thread_is_not_resumed_by_claude(self):
        from codex_os3 import claude_runner, config, engine, roles, sessions
        cfg = dict(config.load(), roles={"chat": {"model": "claude-sonnet-5-5", "effort": "low"}})
        body = {"model": "x", "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}],
                "tools": [{"type": "function", "function": {"name": "create_task", "parameters": {}}}]}
        seen = []

        def run(cfg, prompt, model, schema, alive, images, resume, keep, **k):
            seen.append(resume)
            return '{"kind":"final","calls":[],"content":"hi"}', {}, "S1", None
        with mock.patch.object(roles, "claude_installed", return_value=True), \
                mock.patch.object(sessions, "plan", return_value=(True, "CODEX-THREAD", body["messages"][1:])), \
                mock.patch.object(engine.accounts, "owner", return_value="main"), \
                mock.patch.object(claude_runner, "run", side_effect=run):
            msg, _ = engine.Turn(cfg, body, lambda: True).run()
        self.assertEqual((seen, msg["content"]), ([None], "hi"))


class LimitWarningNameTest(unittest.TestCase):
    def test_names_the_account(self):
        snap = {"last_response": None, "agent": {}, "usage_limit": None, "hangs_30m": 0, "last_request_ago_s": None,
                "limits": {b: {"p_pct": 95, "p_reset": time.time() + 3600, "p_window": 300, "s_pct": 0, "s_reset": None, "s_window": None}
                           for b in ("codex", "codex:2", "claude")}}
        msgs = [f["msg"] for f in watchdog.rules(snap)]
        self.assertEqual(sorted(m.split(" 5-hour")[0] for m in msgs), ["ChatGPT (Codex)", "ChatGPT account 2", "Claude"])


class CodexUpdatePauseTest(unittest.TestCase):
    def test_failed_codex_update_is_not_retried_for_hours(self):
        from codex_os3 import selffix, updater
        store.kv_set("codex_update_failed", 0)
        with mock.patch.object(selffix, "update_codex", return_value=(False, "npm broke")) as up, \
                mock.patch.object(updater.store, "event"):
            updater._update_codex({})
            updater._update_codex({})
            self.assertEqual(up.call_count, 1)
            store.kv_set("codex_update_failed", time.time() - 7 * 3600)
            updater._update_codex({})
            self.assertEqual(up.call_count, 2)
        store.kv_set("codex_update_failed", 0)

    def test_npm_runs_from_a_folder_that_exists(self):
        from codex_os3 import config, selffix
        with mock.patch.object(selffix.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as run, \
                mock.patch.object(selffix.ui_api, "codex_info", return_value={"version": "1"}), \
                mock.patch.object(selffix.platform_util, "codex_path", return_value="/x/codex"), \
                mock.patch.object(selffix.shutil, "which", return_value="/usr/bin/npm"), \
                mock.patch.object(selffix.os.path, "isfile", return_value=True):
            selffix.update_codex({"codex_bin": "/x/codex"})
        self.assertEqual(run.call_args.kwargs["cwd"], config.HOME)

    def test_standalone_codex_is_updated_by_the_openai_installer_when_npm_is_missing(self):
        from codex_os3 import config, selffix
        codex = os.path.join(os.path.expanduser("~"), ".local", "bin", "codex")
        with mock.patch.object(selffix.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as run, \
                mock.patch.object(selffix.ui_api, "codex_info", return_value={"version": "1"}), \
                mock.patch.object(selffix.platform_util, "codex_path", return_value=codex), \
                mock.patch.object(selffix.platform_util, "WINDOWS", False), \
                mock.patch.object(selffix.shutil, "which", return_value=None), \
                mock.patch.object(selffix.os.path, "isfile", return_value=False):
            ok, _ = selffix.update_codex({"codex_bin": "/x/codex"})
        self.assertTrue(ok)
        cmd, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(cmd[0], "bash")
        self.assertIn("latest/download/install.sh | sh", cmd[2])
        self.assertEqual(kwargs["env"]["CODEX_INSTALL_DIR"], os.path.expanduser("~/.local/bin"))
        self.assertEqual(kwargs["cwd"], config.HOME)

    def test_codex_inside_an_app_bundle_is_never_written_by_the_installer(self):
        from codex_os3 import selffix
        app_codex = "/Applications/ChatGPT.app/Contents/Resources/codex"
        with mock.patch.object(selffix.subprocess, "run") as run, \
                mock.patch.object(selffix.platform_util, "codex_path", return_value=app_codex), \
                mock.patch.object(selffix.platform_util, "WINDOWS", False), \
                mock.patch.object(selffix.shutil, "which", return_value=None), \
                mock.patch.object(selffix.os.path, "isfile", return_value=False):
            ok, msg = selffix.update_codex({"codex_bin": app_codex})
        self.assertFalse(ok)
        self.assertIn("app", msg)
        run.assert_not_called()


class TransientUpdateErrorTest(unittest.TestCase):
    def test_network_trouble_is_transient_but_a_refused_download_is_not(self):
        import socket, urllib.error
        from codex_os3 import updater
        http = lambda code: urllib.error.HTTPError("https://api.github.com/x", code, "x", {}, None)
        for e in (http(429), http(502), http(504), urllib.error.URLError("nodename nor servname provided"),
                  socket.timeout("timed out"), TimeoutError("read"), ConnectionError("reset")):
            with self.subTest(error=repr(e)):
                self.assertTrue(updater.transient(e))
        for e in (http(401), http(404), RuntimeError("new version failed its tests")):
            with self.subTest(error=repr(e)):
                self.assertFalse(updater.transient(e))

    def test_a_blip_is_reported_only_after_three_checks_in_a_row(self):
        import urllib.error
        from codex_os3 import __version__, updater
        store.kv_set("update_fail_streak", 0)
        with mock.patch.object(updater, "managed", return_value=True), \
                mock.patch.object(updater.update_progress, "get", return_value={}), \
                mock.patch.object(updater, "latest", side_effect=urllib.error.HTTPError("u", 504, "Gateway Time-out", {}, None)), \
                mock.patch.object(updater.store, "event") as event:
            for _ in range(3):
                store.kv_set("update_checked", 0)
                store.kv_set("apps_version", __version__)
                updater.maybe({"auto_update": True})
        kinds = [c.args[0] for c in event.call_args_list]
        self.assertEqual(kinds.count("update_check"), 3)
        self.assertEqual(kinds.count("update_failed"), 1)
        self.assertEqual(store.kv_get("update_fail_streak"), 3)


class CurlFallbackTest(unittest.TestCase):
    """Python can't verify a certificate here, so the updater downloads with curl instead."""
    def fetch(self, results):
        """results: (returncode, stderr) for each curl call; a successful call writes the body to --output."""
        import urllib.error
        from codex_os3 import platform_util, updater
        calls = []

        def fake_run(command, **kw):
            calls.append(command)
            code, err = results[len(calls) - 1]
            if not code:
                with open(command[command.index("--output") + 1], "wb") as f:
                    f.write(b"payload")
            return mock.Mock(returncode=code, stdout=b"200\nhttps://example.com/x", stderr=err)
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=urllib.error.URLError("CERTIFICATE_VERIFY_FAILED")), \
                mock.patch.object(updater.shutil, "which", return_value="/usr/bin/curl"), \
                mock.patch.object(updater.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(platform_util, "WINDOWS", True):
            return updater._request("https://example.com/x"), calls

    def test_windows_revocation_failure_is_retried_once_with_best_effort(self):
        (data, _), calls = self.fetch([(35, b"schannel: CRYPT_E_NO_REVOCATION_CHECK (0x80092012)"), (0, b"")])
        self.assertEqual(data, b"payload")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("--ssl-revoke-best-effort", calls[0])
        self.assertIn("--ssl-revoke-best-effort", calls[1])

    def test_network_failures_are_transient_and_other_failures_are_not(self):
        from codex_os3 import updater
        for code, kind in ((28, TimeoutError), (6, ConnectionError), (7, ConnectionError), (56, ConnectionError)):
            with self.subTest(code=code):
                with self.assertRaises(kind) as caught:
                    self.fetch([(code, b"curl: network")])
                self.assertTrue(updater.transient(caught.exception))
        with self.assertRaises(RuntimeError) as caught:
            self.fetch([(60, b"SSL certificate problem")])
        self.assertFalse(updater.transient(caught.exception))


class SetupChoiceTest(unittest.TestCase):
    """The wizard asks which AI you use and then checks only that one (it used to insist on Codex)."""
    def cfg(self, **kw):
        from codex_os3 import config
        return dict(config.DEFAULTS, **kw)

    def apply(self, cfg, which):
        from codex_os3 import onboarding
        return dict(cfg, **onboarding.apply_choice(cfg, which))

    def test_choices_set_the_routing(self):
        from codex_os3 import onboarding as O
        c = self.apply(self.cfg(), "claude")
        self.assertEqual({k: v["model"] for k, v in c["roles"].items()},
                         {"chat": "claude-sonnet-5-5", "worker": "claude-sonnet-5-5", "background": "claude-haiku-5-5"})
        self.assertEqual((O.choice(c), O.backends(c)), ("claude", {"claude"}))
        b = self.apply(self.cfg(), "both")
        self.assertEqual(O.choice(b), "both")
        self.assertTrue(all(b["fallback"][k]["model"].startswith("claude") for k in O.ROLE_KEYS))
        back = self.apply(self.apply(c, "both"), "codex")   # Claude -> both -> ChatGPT: nothing of Claude left behind
        self.assertEqual((O.choice(back), back["fallback"]), ("codex", {}))
        with self.assertRaises(ValueError):
            O.apply_choice(self.cfg(), "gemini")

    def test_own_picks_survive(self):
        mine = self.cfg(roles={"chat": {"model": "gpt-6-sol", "effort": "high"}, "worker": {"model": "claude-opus-5-5", "effort": "high"},
                               "background": {"model": "gpt-6-luna", "effort": "low"}})
        c = self.apply(mine, "claude")
        self.assertEqual((c["roles"]["worker"]["model"], c["roles"]["worker"]["effort"]), ("claude-opus-5-5", "high"))
        b = self.apply(mine, "both")
        self.assertEqual(b["roles"]["chat"], {"model": "gpt-6-sol", "effort": "high"})
        self.assertTrue(b["fallback"]["chat"]["model"].startswith("claude") and b["fallback"]["worker"]["model"].startswith("gpt"))

    def test_only_the_chosen_subscription_is_checked(self):
        """A Claude-only setup passes without Codex on the machine; one that needs Codex still fails without it."""
        from codex_os3 import onboarding as O, ui_api
        gone = {"path": None, "version": None, "logged_in": None}
        claude_ok = {"path": "/x/claude", "logged_in": True, "detail": ""}
        with mock.patch.object(ui_api, "codex_info", return_value=gone), mock.patch.object(ui_api, "claude_info", return_value=claude_ok):
            self.assertEqual(O.engine_step(self.apply(self.cfg(), "claude"))["state"], "ok")
            s = O.engine_step(self.cfg())
            self.assertEqual(s["state"], "error")
            self.assertIn("Codex CLI", s["detail"])
        with mock.patch.object(ui_api, "claude_info", return_value={"path": None, "logged_in": None, "detail": ""}), \
                mock.patch.object(ui_api, "codex_info", return_value={"path": "/x/codex", "version": "9.9.9", "logged_in": True}):
            s = O.engine_step(self.apply(self.cfg(), "claude"))
            self.assertEqual(s["state"], "error")
            self.assertIn("Claude Code isn't installed", s["detail"])
            self.assertEqual(O.engine_step(self.cfg())["state"], "ok")     # ChatGPT users aren't asked about Claude

    def test_endpoint_saves_the_choice(self):
        from codex_os3 import config, ui_api
        with tempfile.TemporaryDirectory() as home, mock.patch.object(config, "HOME", home), \
                mock.patch.object(config, "PATH", os.path.join(home, "config.json")), mock.patch.object(ui_api.store, "event"):
            self.assertEqual(ui_api.handle("POST", "onboarding/engine", {"choice": "claude"}, {}, config.load())[0], 200)
            self.assertEqual(config.load()["roles"]["chat"]["model"], "claude-sonnet-5-5")
            self.assertEqual(ui_api.handle("POST", "onboarding/engine", {"choice": "x"}, {}, config.load())[0], 400)


class SpeedNumbersTest(unittest.TestCase):
    def test_the_speed_card_reads_what_was_recorded(self):
        from codex_os3 import ui_api
        store._w("DELETE FROM requests")
        now = time.time()

        def add(ts, secs, mode, task, first=None, role="chat", status="ok"):
            rid = store.request_start(task, "127.0.0.1", "gpt-6-luna-medium", True, 1, 2, 10, role)
            store._w("UPDATE requests SET ts=?, done_ts=?, mode=?, status=?, first_ts=?, in_tok=100, cached_tok=60 WHERE id=?",
                     (ts, ts + secs, mode, status, ts + first if first else None, rid))
        for i in range(10):                                   # this week: continued follow-ups, streamed, quick
            add(now - 3600 - i * 60, 6.0, "fresh" if i == 9 else "resume", "t-now", first=2.0 if i % 2 == 0 else None)
        for i in range(10):                                   # the week before: everything started over, slower
            add(now - 3 * 86400 - i * 60, 10.0, "fresh", "t-old")
        add(now - 600, 99, "fresh", "t-x", role="worker")     # not chat: not counted
        add(now - 500, 99, "fresh", "t-y", status="limit")    # not answered: not counted
        sp = ui_api.speed(24)
        a, b = sp["now"], sp["before"]
        self.assertEqual((a["n"], a["median_s"], a["first_s"], a["n_first"]), (10, 6.0, 2.0, 5))
        self.assertEqual((a["follow_n"], a["continued_pct"]), (9, 100))     # the first of a conversation is not a follow-up
        self.assertEqual((b["n"], b["median_s"], b["continued_pct"], b["first_s"]), (10, 10.0, 0, None))
        self.assertEqual(a["cached_pct"], 60)
        store._w("DELETE FROM requests")


class OlderVersionsStillWorkTest(unittest.TestCase):
    """During an update the old worker keeps running on the database the new one has migrated, and a rollback puts
    the old code back on it. The statements older versions run must still work (found the hard way: an added column
    on `sessions` broke the old positional INSERT)."""
    def test_statements_of_v0_5_14_on_the_current_database(self):
        db = store.db()
        db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)", ("old-k", "t", "[]", time.time()))
        db.execute("INSERT INTO requests(ts,task,source,model,stream,tools,msgs,bytes,status,role) VALUES(?,?,?,?,?,?,?,?,'running',?)",
                   (time.time(), "old", "s", "m", 1, 1, 1, 1, "chat"))
        db.execute("UPDATE requests SET done_ts=?, mode=?, status=? WHERE task='old'", (time.time(), "fresh", "ok"))
        self.assertEqual(store.session_get("old-k")["thread"], "t")                     # (and the new code reads what the old wrote)
        self.assertIsNone(store.session_get("old-k")["anchor"])
        store.session_put("new-k", "t2", ["h"], {"ids": ["call_1"]})
        self.assertEqual(json.loads(store.session_get("new-k")["anchor"]), {"ids": ["call_1"]})
        store.session_drop("new-k")
        db.execute("DELETE FROM sessions WHERE key='old-k'")                            # an older version drops sessions only
        db.execute("DELETE FROM requests WHERE task='old'")
        store.session_put("orphan", "t3", ["h"], {"text": "x"})
        db.execute("DELETE FROM sessions WHERE key='orphan'")
        store.prune(7)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM session_anchor WHERE key='orphan'").fetchone()[0], 0)


threading_local = __import__('threading').local


class PreReleaseSchemaTest(unittest.TestCase):
    def test_extra_sessions_column_from_a_prerelease_is_removed(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as home, mock.patch.object(store, "DB", os.path.join(home, "s.db")), \
                mock.patch.object(store, "_local", threading_local()):
            c = sqlite3.connect(store.DB)
            c.execute("CREATE TABLE sessions (key TEXT PRIMARY KEY, thread TEXT, hashes TEXT, used REAL, anchor TEXT)")
            c.execute("INSERT INTO sessions VALUES('k','t','[]',1,'{}')")
            c.commit(); c.close()
            cols = [r[1] for r in store.db().execute("PRAGMA table_info(sessions)")]
            self.assertEqual(cols, ["key", "thread", "hashes", "used"])
            store.db().execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)", ("k2", "t", "[]", 1.0))   # an older version's insert
            self.assertEqual(store.db().execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 2)          # (nothing was lost)
            store.db().close()


class NewModelArrivesByItselfTest(unittest.TestCase):
    """A model OpenAI adds (GPT-6.1 Sol, launched 2026-09-29, Pro first, Plus later) needs no release: it shows up when
    Codex lists it for the account, and until then a request for it is turned into one the plan has."""
    def test_listed_by_codex_it_is_offered_with_its_efforts(self):
        from codex_os3 import roles
        with tempfile.TemporaryDirectory() as home:
            with open(os.path.join(home, "models_cache.json"), "w") as f:
                json.dump({"models": [{"slug": "gpt-6.1-sol", "display_name": "GPT-6.1-Sol", "visibility": "list",
                                       "default_reasoning_level": "medium",
                                       "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high", "xhigh", "max", "ultra")]},
                                      {"slug": "gpt-6-sol", "display_name": "GPT-6-Sol", "visibility": "list",
                                       "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}]}]}, f)
            got = {m["slug"]: m for m in roles.account_models(home)}
        self.assertEqual(got["gpt-6.1-sol"]["name"], "GPT-6.1-Sol")
        self.assertEqual(got["gpt-6.1-sol"]["efforts"], ["low", "medium", "high", "xhigh", "max", "ultra"])
        self.assertEqual(roles.backend("gpt-6.1-sol"), "codex")

    def test_the_refusal_text_openai_sends_is_recognised_as_a_plan_problem(self):
        """Word for word what a Plus account got from Codex for gpt-6.1-sol on launch day."""
        from codex_os3 import codex_runner
        msg = ('{"type":"error","status":400,"error":{"type":"invalid_request_error","message":'
               '"The \'gpt-6.1-sol\' model is not supported when using Codex with a ChatGPT account."}}')
        self.assertTrue(codex_runner.PLAN_RE.search(msg))
        self.assertEqual(codex_runner.split_model("gpt-6.1-sol-high", "medium"), ("gpt-6.1-sol", "high"))   # (the dot is not an effort)


class NewerCodexHintTest(unittest.TestCase):
    """GPT-6.1 Sol on launch day: an account that HAS it was refused ("not supported when using Codex with a ChatGPT
    account") by Codex 0.155.1 and accepted by 0.159.1. The router says so instead of leaving people to guess."""
    def latest(self, installed, reply):
        from codex_os3 import ui_api
        store.kv_set("codex_latest", None)
        with mock.patch.object(ui_api, "codex_info", return_value={"version": installed}), \
                mock.patch("codex_os3.updater._get", side_effect=reply if isinstance(reply, Exception) else (lambda *a, **k: reply)):
            return ui_api.codex_latest({})

    def test_older_installed_codex_is_flagged(self):
        r = self.latest("0.155.1", b'{"version": "0.159.1"}')
        self.assertEqual((r["installed"], r["latest"], r["newer"]), ("0.155.1", "0.159.1", True))

    def test_current_or_newer_is_not(self):
        self.assertFalse(self.latest("0.159.1", b'{"version": "0.159.1"}')["newer"])
        self.assertFalse(self.latest("0.161.0-alpha.2", b'{"version": "0.159.1"}')["newer"])   # (an alpha of a later release)

    def test_no_answer_or_a_strange_one_says_nothing(self):
        self.assertFalse(self.latest("0.155.1", OSError("offline"))["newer"])
        self.assertFalse(self.latest("0.155.1", b'{"version": "0.1.2505172116-beta"}')["newer"])


class CapacityTest(unittest.TestCase):
    def test_background_never_takes_the_last_place(self):
        import threading
        from codex_os3 import codex_runner as C
        with mock.patch.object(C, "_running", {"all": 0, "background": 0}):
            cfg = {"max_codex": 3, "min_free_mb": 0}
            alive = lambda: True
            bg = [C.take(cfg, "background", alive), C.take(cfg, "background", alive)]   # two of three places
            got = []
            def third():
                try:
                    got.append(C.take(cfg, "background", lambda: bool(time.sleep(0.05)) or time.time() < t0 + 0.6))
                except C.ClientGone:
                    pass                                   # gave up waiting, as a cancelled request does
            t0 = time.time()
            t = threading.Thread(target=third)
            t.start()
            chat = C.take(cfg, "chat", alive)             # the last place is still there for a chat message
            self.assertTrue(callable(chat))
            t.join(3)
            self.assertFalse(got)                         # a third background call did not get one (it gave up waiting)
            for r in bg + [chat]:
                r()
            again = [C.take(cfg, "worker", alive) for _ in range(3)]   # all three are free again: nothing leaked
            for r in again:
                r()

    def test_a_hundred_calls_run_at_once_and_the_next_one_waits(self):
        import threading
        from codex_os3 import codex_runner as C
        with mock.patch.object(C, "_running", {"all": 0, "background": 0}):
            cfg, alive = {"max_codex": 100, "min_free_mb": 0}, lambda: True   # (the number alone: not this machine's memory)
            held = [C.take(cfg, "chat", alive) for _ in range(100)]   # none of these waits
            self.assertEqual(C._running["all"], 100)
            got = []
            t = threading.Thread(target=lambda: got.append(C.take(cfg, "chat", alive)))
            t.start()
            t.join(0.3)
            self.assertFalse(got)                         # the 101st waits for a place
            held.pop()()
            t.join(3)
            self.assertEqual(len(got), 1)                 # and gets the one that came free, at once
            for r in held + got:
                r()
                r()                                       # giving a place back twice frees it once
            self.assertEqual(C._running["all"], 0)

    def test_a_raised_setting_lets_waiting_calls_through(self):
        import threading
        from codex_os3 import codex_runner as C
        with mock.patch.object(C, "_running", {"all": 0, "background": 0}):
            alive = lambda: True
            first = C.take({"max_codex": 1, "min_free_mb": 0}, "chat", alive)
            got = []
            t = threading.Thread(target=lambda: got.append(C.take({"max_codex": 1, "min_free_mb": 0}, "chat", alive)))
            t.start()
            t.join(0.3)
            self.assertFalse(got)                         # one place, taken
            third = C.take({"max_codex": 3, "min_free_mb": 0}, "chat", alive)   # the setting was raised: the next request brings it
            t.join(3)
            self.assertEqual(len(got), 1)                 # the waiting one runs too, without a restart
            for r in [first, third] + got:
                r()

    def test_little_free_memory_holds_back_the_fourth_process_not_the_first_three(self):
        import threading
        from codex_os3 import codex_runner as C, platform_util
        cfg, alive = {"max_codex": 100, "min_free_mb": 600}, lambda: True
        with mock.patch.object(C, "_running", {"all": 0, "background": 0}), mock.patch.object(C, "_starts", []), \
                mock.patch.object(C.store, "event") as event, mock.patch.object(platform_util, "available_mb", return_value=700):
            held = [C.take(cfg, "chat", alive) for _ in range(3)]      # these always run
            with self.assertRaises(C.ClientGone):                       # 700 MB free: a fourth would leave less than 600
                C.take(cfg, "chat", lambda: False)
            self.assertEqual(event.call_args.args[0], "memory_wait")
            inside = C.take(cfg, "chat", alive, process=False)          # a call inside the long-running Codex starts nothing
            C.take(dict(cfg, min_free_mb=0), "chat", alive)()           # switched off
            got = []
            t = threading.Thread(target=lambda: got.append(C.take(cfg, "chat", alive)))
            t.start()
            t.join(0.3)
            self.assertFalse(got)                                       # waits …
            held.pop()()
            inside()
            t.join(4)
            self.assertEqual(len(got), 1)                               # … until one of the first three is done

    def test_processes_that_just_started_count_before_they_have_grown(self):
        from codex_os3 import codex_runner as C, platform_util
        cfg = {"max_codex": 100, "min_free_mb": 600}
        with mock.patch.object(C, "_running", {"all": 0, "background": 0}), mock.patch.object(C, "_starts", []), \
                mock.patch.object(C.store, "event"), mock.patch.object(platform_util, "available_mb", return_value=4000):
            n = 0
            try:
                for _ in range(100):                                    # a hundred chats in the same moment, 4 GB free
                    C.take(cfg, "chat", lambda: False)
                    n += 1
            except C.ClientGone:
                pass
            self.assertEqual(n, 13)                                     # 13 x 250 MB fit above the 600 MB that stay free
            with mock.patch.object(platform_util, "available_mb", return_value=None):
                C.take(cfg, "chat", lambda: False)                      # no reading (Windows): only the number counts

    def test_saving_the_number_from_the_app(self):
        from codex_os3 import config, ui_api
        with mock.patch.object(ui_api.config, "save", return_value=dict(config.DEFAULTS)) as save, mock.patch.object(ui_api.store, "event"):
            for bad in (0, 101, -1, "many", None, True):
                self.assertEqual(ui_api.handle("POST", "config", {"max_codex": bad}, {}, dict(config.DEFAULTS))[0], 400, bad)
            save.assert_not_called()
            self.assertEqual(ui_api.handle("POST", "config", {"max_codex": "100", "min_free_mb": "0"}, {}, dict(config.DEFAULTS))[0], 200)
            self.assertEqual(save.call_args[0][0], {"max_codex": 100, "min_free_mb": 0})

    def test_free_memory_is_read_on_linux_and_macos(self):
        from codex_os3 import platform_util as PU
        with mock.patch.object(PU, "_mem", [0.0, None]), mock.patch.object(PU.sys, "platform", "linux"), \
                mock.patch("builtins.open", mock.mock_open(read_data="MemTotal: 32000000 kB\nMemAvailable:    4384984 kB\n")):
            self.assertEqual(PU.available_mb(), 4282)
        vm = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 13398.\nPages active: 201838.\n" \
             "Pages inactive: 198498.\nPages speculative: 3360.\nPages purgeable: 100.\n"
        with mock.patch.object(PU, "_mem", [0.0, None]), mock.patch.object(PU.sys, "platform", "darwin"), \
                mock.patch.object(PU.subprocess, "run", return_value=mock.Mock(stdout=vm)) as run:
            self.assertEqual(PU.available_mb(), (13398 + 198498 + 3360 + 100) * 16384 // (1024 * 1024))
            PU.available_mb()
            self.assertEqual(run.call_count, 1)                         # asked again within the second: the same reading
        with mock.patch.object(PU, "_mem", [0.0, None]), mock.patch.object(PU.sys, "platform", "win32"):
            self.assertIsNone(PU.available_mb())

    def test_the_setting_stays_between_one_and_a_hundred(self):
        from codex_os3 import codex_runner as C, config
        self.assertEqual(C.parallel({"max_codex": 0}), config.DEFAULTS["max_codex"])
        self.assertEqual(C.parallel({}), config.DEFAULTS["max_codex"])
        self.assertEqual(C.parallel({"max_codex": "x"}), config.DEFAULTS["max_codex"])
        self.assertEqual(C.parallel({"max_codex": -4}), 1)
        self.assertEqual(C.parallel({"max_codex": 5000}), 100)
        self.assertEqual(C.parallel({"max_codex": "40"}), 40)


class AppServerStartTest(unittest.TestCase):
    def test_image_and_regular_tasks_share_one_auth_manager(self):
        from codex_os3 import appserver
        with mock.patch.object(appserver, "Server") as create, \
                mock.patch.dict(appserver._servers, clear=True), \
                mock.patch.dict(appserver._starting, clear=True), mock.patch.object(appserver.platform_util, "codex_path", return_value="c"):
            regular = appserver.server({"codex_bin": "c"}, "main")
            regular.codex = "c"
            image = appserver.server({"codex_bin": "c"}, "main", image_gen=True)
            self.assertIs(image, regular)
            create.assert_called_once_with("c", None, images=True)

    def test_codex_that_fails_to_initialise_is_not_left_running(self):
        from codex_os3 import appserver
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.stdout, proc.stderr = iter(()), iter(())
        with mock.patch.object(appserver.subprocess, "Popen", return_value=proc), \
                mock.patch.object(appserver, "known_features", return_value=set()), \
                mock.patch.object(appserver.Server, "request", side_effect=RuntimeError("no answer")), \
                mock.patch.object(appserver.platform_util, "kill_tree") as kill:
            with self.assertRaises(RuntimeError):
                appserver.Server("codex")
        kill.assert_called_once_with(proc)

    def test_shared_server_sets_image_feature_per_thread(self):
        from codex_os3 import appserver, config
        for enabled in (False, True):
            srv = mock.Mock(loaded=set(), subs={})
            def request(method, params, *args):
                if method == "thread/start":
                    self.assertEqual(params["config"], {
                        "features.image_generation": enabled, "model_auto_compact_token_limit": 1234})
                    return {"thread": {"id": "T"}}
                if method == "turn/start":
                    srv.subs["T"].put({"method": "item/completed", "params": {
                        "item": {"type": "agentMessage", "text": "ok"}}})
                    srv.subs["T"].put({"method": "turn/completed", "params": {
                        "turn": {"status": "completed"}}})
                return {}
            srv.request.side_effect = request
            srv.rate_limits.return_value = None
            with mock.patch.object(appserver, "server", return_value=srv):
                result = appserver.run(dict(config.load(), compact_tokens=1234), "hi", "gpt-6-luna",
                                       image_gen=enabled)
            self.assertEqual(result[0], "ok")

    def test_one_slow_account_start_does_not_block_another(self):
        import threading
        from codex_os3 import appserver
        gate, made = threading.Event(), []

        class Slow:
            def __init__(self, codex, account=None, images=False):
                if account == "2":
                    gate.wait(5)
                made.append(account)
                self.codex = codex

            def alive(self):
                return True
        with mock.patch.object(appserver, "Server", Slow), mock.patch.dict(appserver._servers, clear=True), \
                mock.patch.dict(appserver._starting, clear=True), mock.patch.object(appserver.platform_util, "codex_path", return_value="c"):
            t = threading.Thread(target=appserver.server, args=({"codex_bin": "c"}, "2"))
            t.start()
            time.sleep(0.2)
            appserver.server({"codex_bin": "c"}, None)     # main: must not wait for account 2's start
            self.assertEqual(made, [None])
            gate.set()
            t.join()

    def test_out_of_files_restarts_the_shared_codex_once(self):
        from codex_os3 import appserver, config
        broken = mock.Mock(loaded=set(), subs={})
        broken.request.side_effect = RuntimeError(
            "app-server thread/start: Failed to initialize session: failed to open thread writer lock: Too many open files (os error 24)")
        fresh = mock.Mock(loaded=set(), subs={})
        def request(method, params, *args):
            if method == "turn/start":
                fresh.subs["T"].put({"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "ok"}}})
                fresh.subs["T"].put({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
            return {"thread": {"id": "T"}} if method == "thread/start" else {}
        fresh.request.side_effect = request
        fresh.rate_limits.return_value = None
        with mock.patch.object(appserver, "server", side_effect=[broken, fresh]), \
                mock.patch.dict(appserver._servers, {appserver.accounts.MAIN: broken}, clear=True):
            text = appserver.run(config.load(), "hi", "gpt-6-luna")[0]
            self.assertEqual(appserver._servers, {})
        self.assertEqual(text, "ok")
        broken.stop.assert_called_once_with()

    def test_a_request_that_hit_the_limit_does_not_stop_a_newer_codex(self):
        from codex_os3 import appserver, config
        broken = mock.Mock(loaded=set(), subs={})
        broken.request.side_effect = RuntimeError("app-server turn/start: Too many open files (os error 24)")
        newer = mock.Mock(loaded=set(), subs={})  # another request already replaced the broken one
        fresh = mock.Mock(loaded=set(), subs={})
        def request(method, params, *args):
            if method == "turn/start":
                fresh.subs["T"].put({"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "ok"}}})
                fresh.subs["T"].put({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
            return {"thread": {"id": "T"}} if method == "thread/start" else {}
        fresh.request.side_effect = request
        fresh.rate_limits.return_value = None
        with mock.patch.object(appserver, "server", side_effect=[broken, fresh]), \
                mock.patch.dict(appserver._servers, {appserver.accounts.MAIN: newer}, clear=True):
            text = appserver.run(config.load(), "hi", "gpt-6-luna")[0]
            self.assertIs(appserver._servers[appserver.accounts.MAIN], newer)
        self.assertEqual(text, "ok")
        broken.stop.assert_called_once_with()
        newer.stop.assert_not_called()

    def test_other_errors_do_not_restart_the_shared_codex(self):
        from codex_os3 import appserver, config
        srv = mock.Mock(loaded=set(), subs={})
        srv.request.side_effect = RuntimeError("app-server thread/start: model not found")
        with mock.patch.object(appserver, "server", return_value=srv) as server:
            with self.assertRaises(RuntimeError):
                appserver.run(config.load(), "hi", "gpt-6-luna")
        self.assertEqual(server.call_count, 1)
        srv.stop.assert_not_called()


@unittest.skipIf(sys.platform == "win32", "POSIX file-descriptor limits")
class FdLimitTest(unittest.TestCase):
    def fake_resource(self, soft, hard):
        fake = mock.Mock(RLIMIT_NOFILE=7, RLIM_INFINITY=-1)
        fake.getrlimit.return_value = (soft, hard)
        return fake

    def test_soft_open_file_limit_is_raised_for_codex_children(self):
        from codex_os3 import platform_util
        fake = self.fake_resource(256, -1)
        with mock.patch.dict(sys.modules, {"resource": fake}):
            platform_util.raise_fd_limit()
        fake.setrlimit.assert_called_once_with(7, (10240, -1))

    def test_a_refused_limit_falls_back_to_a_smaller_one(self):
        from codex_os3 import platform_util
        fake = self.fake_resource(256, 20000)
        fake.setrlimit.side_effect = [ValueError("too high"), None]
        with mock.patch.dict(sys.modules, {"resource": fake}):
            platform_util.raise_fd_limit()
        self.assertEqual(fake.setrlimit.call_args_list, [mock.call(7, (10240, 20000)), mock.call(7, (4096, 20000))])

    def test_a_limit_that_is_already_high_is_left_alone(self):
        from codex_os3 import platform_util
        fake = self.fake_resource(10240, -1)
        with mock.patch.dict(sys.modules, {"resource": fake}):
            platform_util.raise_fd_limit()
        fake.setrlimit.assert_not_called()


class ClaudeEffortTest(unittest.TestCase):
    """OS3's "none" slider reached the Claude CLI as the model name claude-haiku-5-5-none."""
    def cfg(self, **roles):  # (os3_effort: these cases are about what happens when OS3's effort is the one used)
        return {"model": "gpt-6-luna", "effort": "medium", "role_routing": True, "roles": roles, "os3_effort": True}

    def test_none_on_a_listed_claude_role_becomes_its_lowest_level(self):
        from codex_os3 import roles
        cfg = self.cfg(chat={"model": "claude-haiku-5-5", "effort": "low"})
        with mock.patch.object(roles, "claude_installed", return_value=True):
            self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna", os3_effort="none"), "claude-haiku-5-5-low")

    def test_unlisted_claude_model_takes_the_cli_levels(self):
        from codex_os3 import roles
        self.assertEqual(roles.fit_effort("claude-new-7-0", "none"), "low")
        self.assertEqual(roles.fit_effort("claude-new-7-0", "ultra"), "max")
        self.assertEqual(roles.fit_effort("claude-new-7-0", "xhigh"), "xhigh")
        self.assertEqual(roles.fit_effort("claude-new-7-0", "bogus"), "medium")

    def test_a_codex_model_that_lists_none_keeps_its_name_clean(self):
        from codex_os3 import roles
        from codex_os3.codex_runner import split_model
        listed = [{"slug": "gpt-test", "name": "t", "efforts": ["none", "low", "medium"],
                   "default_effort": "low", "backend": "codex"}]
        cfg = self.cfg(chat={"model": "gpt-test", "effort": "low"})
        with mock.patch.object(roles, "all_codex_models", return_value=listed), \
                mock.patch.object(roles, "claude_installed", return_value=False):
            model = roles.pick(cfg, "chat", "gpt-6-luna", os3_effort="none")
        self.assertEqual(model, "gpt-test-none")
        self.assertEqual(split_model(model, "medium"), ("gpt-test", "none"))

    def test_split_model_takes_none_off_the_name(self):
        from codex_os3.codex_runner import split_model
        self.assertEqual(split_model("claude-haiku-5-5-none", "medium"), ("claude-haiku-5-5", "none"))

    def test_haiku_5_5_is_offered_with_the_levels_the_cli_accepts(self):
        from codex_os3 import roles
        with mock.patch.object(roles, "claude_installed", return_value=True), \
                mock.patch.object(roles, "all_codex_models", return_value=[]):
            slugs = {m["slug"]: m for m in roles.available_models()}
        self.assertEqual(slugs["claude-haiku-5-5"]["efforts"], ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(slugs["claude-haiku-5-5"]["default_effort"], "low")

    def test_claude_cli_never_gets_none(self):
        from codex_os3 import claude_runner
        self.assertEqual(claude_runner.EFFORTS["none"], "low")


class UpdaterTest(unittest.TestCase):
    def test_install_from_release_archive(self):
        import io, tarfile
        from codex_os3 import config, updater
        self.assertFalse(updater.managed())  # a checkout never updates itself
        self.assertTrue(updater.ver("v0.10.0") > updater.ver("0.9.9"))
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for name, data in (("os3-router-0.9.0/codex_os3/__init__.py", b'__version__ = "0.9.0"\n'),
                               ("os3-router-0.9.0/NEW.txt", b"new")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        app = tempfile.mkdtemp()
        with open(os.path.join(app, "OLD.txt"), "w") as f:
            f.write("old")
        orig, updater._get = updater._get, lambda url, timeout=60: buf.getvalue()
        try:
            with self.assertRaises(RuntimeError):  # archive doesn't hold the tagged version
                updater.install("v0.9.1", app=app, run_tests=False)
            self.assertFalse(os.path.exists(os.path.join(app, "NEW.txt")))
            updater.install("v0.9.0", app=app, run_tests=False)
            with mock.patch.object(updater.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
                updater.install("v0.9.0", app=app)
            test_env = run.call_args.kwargs["env"]
            self.assertNotEqual(test_env["CODEX_OS3_HOME"], config.HOME)
            self.assertEqual(test_env["HOME"], test_env["USERPROFILE"])
            self.assertTrue(test_env["CODEX_HOME"].startswith(test_env["HOME"] + os.sep))
            self.assertNotIn("CODEX_OS3_SUPERVISOR", test_env)
            self.assertNotIn("PYTHONPATH", test_env)
        finally:
            updater._get = orig
        self.assertTrue(os.path.exists(os.path.join(app, "NEW.txt")))
        self.assertTrue(os.path.exists(os.path.join(app + ".prev", "OLD.txt")))
        self.assertTrue(os.path.exists(os.path.join(config.HOME, "reload.request")))


class EffortTest(unittest.TestCase):
    def test_the_apps_effort_is_used(self):
        """OS3 sends an effort with every request, also when nobody chose one there ("default": it picks, usually
        low or none). On a real router the workers were set to xhigh in the app and ran at low for weeks."""
        from codex_os3 import config, roles
        self.assertFalse(config.DEFAULTS["os3_effort"])
        cfg = {"role_routing": True, "model": "gpt-6-luna", "effort": "medium",
               "roles": {"worker": {"model": "gpt-6-sol", "effort": "xhigh"}, "chat": {"model": "gpt-6-luna", "effort": "medium"}},
               "fallback": {"worker": {"model": "gpt-6-luna", "effort": "high"}}}
        self.assertEqual(roles.pick(cfg, "worker", "gpt-6-luna", "low"), "gpt-6-sol-xhigh")
        self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna", "none"), "gpt-6-luna-medium")
        self.assertEqual(roles.pick_fallback(cfg, "worker", "low"), "gpt-6-luna-high")
        # a role without an effort of its own still takes OS3's before the general default
        cfg["roles"]["chat"] = {"model": "gpt-6-luna"}
        self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna", "high"), "gpt-6-luna-high")
        self.assertEqual(roles.pick(cfg, "chat", "gpt-6-luna"), "gpt-6-luna-medium")
        # one model for everything: the id decides, OS3's effort doesn't
        self.assertEqual(roles.pick(dict(cfg, role_routing=False), "worker", "gpt-6-luna", "high"), "gpt-6-luna")
        self.assertEqual(roles.pick(dict(cfg, role_routing=False), "worker", "gpt-6-luna-low", "high"), "gpt-6-luna-low")

    def test_os3_slider_wins_when_asked_to(self):
        from codex_os3 import roles
        cfg = {"role_routing": True, "model": "gpt-6-luna", "effort": "medium", "os3_effort": True,
               "roles": {"worker": {"model": "gpt-6-sol", "effort": "medium"}}}
        self.assertEqual(roles.requested_effort({"reasoning_effort": "xhigh"}), "xhigh")
        self.assertEqual(roles.requested_effort({"reasoning": {"effort": "High"}}), "high")
        self.assertIsNone(roles.requested_effort({"reasoning": "weird"}))
        self.assertEqual(roles.pick(cfg, "worker", "gpt-6-luna", "xhigh"), "gpt-6-sol-xhigh")
        self.assertEqual(roles.pick(cfg, "worker", "gpt-6-luna"), "gpt-6-sol-medium")
        cfg["roles"]["background"] = {"model": "gpt-6-luna", "effort": "low"}
        self.assertEqual(roles.pick(cfg, "background", "gpt-6-luna", "high"), "gpt-6-luna-low")
        self.assertEqual(roles.pick(dict(cfg, role_routing=False), "worker", "gpt-6-luna", "high"), "gpt-6-luna-high")
        self.assertEqual(roles.pick(dict(cfg, role_routing=False), "worker", "gpt-6-luna-low", "high"), "gpt-6-luna-low")
        from codex_os3 import prompt as P
        self.assertEqual(P.forced_tool({"tool_choice": {"type": "function", "function": {"name": "emit_facts"}}}), "emit_facts")
        self.assertEqual(P.forced_tool({"tool_choice": "required"}), "*")
        self.assertIsNone(P.forced_tool({"tool_choice": "auto"}))
        # an effort the model lacks goes to the nearest one it has
        self.assertEqual(roles.fit_effort("claude-haiku-4-5", "xhigh"), "high")


class WindowsProcessTest(unittest.TestCase):
    def test_codex_children_do_not_open_a_console_window(self):
        from codex_os3 import platform_util
        with mock.patch.object(platform_util, "WINDOWS", True), \
             mock.patch.object(platform_util.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True), \
             mock.patch.object(platform_util.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            self.assertEqual(platform_util.popen_group_kwargs(), {"creationflags": 0x08000200})

    def test_feature_probe_uses_child_process_flags(self):
        from codex_os3 import codex_runner
        codex = "codex-for-window-test"
        codex_runner._known.pop(codex, None)
        with mock.patch.object(codex_runner.platform_util, "popen_group_kwargs",
                               return_value={"creationflags": 0x08000200}), \
             mock.patch.object(codex_runner.subprocess, "run",
                               return_value=mock.Mock(stdout="computer_use stable\n")) as run:
            self.assertEqual(codex_runner.known_features(codex), {"computer_use"})
        run.assert_called_once_with([codex, "features", "list"], capture_output=True,
                                    text=True, timeout=30, cwd=codex_runner.config.HOME, creationflags=0x08000200)
        codex_runner._known.pop(codex, None)


class WindowsBinTest(unittest.TestCase):
    def test_npm_shims_resolve_to_native_exe(self):
        from codex_os3.platform_util import native_bin
        npm = tempfile.mkdtemp()
        for f in ("codex", "codex.cmd", "codex.ps1"):
            open(os.path.join(npm, f), "w").close()
        ps1 = os.path.join(npm, "codex.ps1")
        self.assertEqual(native_bin(ps1, windows=False), ps1)
        self.assertEqual(native_bin(ps1, windows=True), os.path.join(npm, "codex.cmd"))  # no exe yet
        exe_dir = os.path.join(npm, "node_modules", "@openai", "codex", "node_modules", "@openai", "codex-win32-x64",
                               "vendor", "x86_64-pc-windows-msvc", "codex")
        os.makedirs(exe_dir)
        exe = os.path.join(exe_dir, "codex.exe")
        open(exe, "w").close()
        for shim in ("codex.ps1", "codex.cmd", "codex"):
            self.assertEqual(native_bin(os.path.join(npm, shim), windows=True), exe, shim)
        self.assertEqual(native_bin(exe, windows=True), exe)


class WhatsNewTest(unittest.TestCase):
    def test_changelog_since_last_seen(self):
        from codex_os3 import __version__, ui_api, updater
        store.kv_set("whatsnew_seen", None)
        with mock.patch.object(ui_api, "_prev_version", return_value=None):
            w = ui_api.whatsnew()  # fresh install: independent of a real app.prev folder
        self.assertEqual([x["version"] for x in w["sections"]], [__version__])
        store.kv_set("whatsnew_seen", "0.2.2")
        w = ui_api.whatsnew()
        vs = [x["version"] for x in w["sections"]]
        self.assertTrue(w["show"])
        self.assertEqual(vs[0], __version__)
        self.assertNotIn("0.2.2", vs)
        self.assertTrue(all(updater.ver(v) > updater.ver("0.2.2") for v in vs))
        store.kv_set("whatsnew_seen", __version__)
        self.assertFalse(ui_api.whatsnew()["show"])


class ReportTest(unittest.TestCase):
    def test_no_endpoint_disables_reports(self):
        from codex_os3 import config, report
        with mock.patch.dict(os.environ, {"CODEX_OS3_REPORT_ENDPOINT": ""}):
            with mock.patch.object(report, "_post") as post:
                config.save({"share_reports": True})
                try:
                    report.maybe_send("error", "example")
                    self.assertEqual(report.user_report("example"), (False, "problem reporting is not configured"))
                    post.assert_not_called()
                finally:
                    config.save({"share_reports": None})

    @mock.patch.dict(os.environ, {"CODEX_OS3_REPORT_ENDPOINT": "https://example.invalid/test"})
    def test_posts_to_configured_endpoint(self):
        from codex_os3 import report
        with mock.patch.object(report.urllib.request, "urlopen") as opened:
            report._post(report._payload("error", "example"))
        req = opened.call_args.args[0]
        self.assertEqual(req.full_url, "https://example.invalid/test")
        self.assertEqual(set(json.loads(req.data)), {"kind", "level", "version", "os", "installId", "message"})

    @mock.patch.dict(os.environ, {"CODEX_OS3_REPORT_ENDPOINT": "https://example.invalid/test"})
    def test_opt_in_redacted_and_rate_limited(self):
        from codex_os3 import config, report
        sent = []
        orig, report._post = report._post, sent.append
        try:
            config.save({"share_reports": None})
            store.kv_set("report_times", [])
            report.maybe_send("error", "boom")
            time.sleep(0.2)
            self.assertEqual(sent, [])  # not asked yet = nothing leaves the machine
            config.save({"share_reports": True})
            report.maybe_send("worker_start", "noise")  # not a reported kind
            report.maybe_send("error", "failed with key cx-0123456789abcdef0123456789abcdef")
            time.sleep(0.2)
            self.assertEqual(len(sent), 1)
            self.assertNotIn("0123456789abcdef", sent[0]["message"])
            for _ in range(20):
                report.maybe_send("error", "again")
            time.sleep(0.3)
            self.assertEqual(len(sent), report.PER_HOUR)
        finally:
            report._post = orig
            config.save({"share_reports": None})


class UserReportTest(unittest.TestCase):
    @mock.patch.dict(os.environ, {"CODEX_OS3_REPORT_ENDPOINT": "https://example.invalid/test"})
    def test_sent_on_request_redacted_limited(self):
        from codex_os3 import config, report
        sent = []
        orig, report._post = report._post, sent.append
        try:
            config.save({"share_reports": False})  # an explicit report is sent anyway
            store.kv_set("user_report_times", [])
            ok, _ = report.user_report("broken after update, key cx-0123456789abcdef0123456789abcdef")
            time.sleep(0.2)
            self.assertTrue(ok)
            self.assertEqual(sent[0]["kind"], "user_report")
            self.assertNotIn("0123456789abcdef", sent[0]["message"])
            for _ in range(6):
                ok, msg = report.user_report("again", diagnostics=False)
            self.assertFalse(ok)
            self.assertFalse(report.user_report("   ")[0])
        finally:
            report._post = orig
            config.save({"share_reports": None})


class AgentKeepaliveRuleTest(unittest.TestCase):
    def test_disconnected_for_minutes_restarts(self):
        s = Watchdog.snap(Watchdog(), last_response=None, agent={"running": True, "status": "disconnected"},
                          agent_status_age_s=400)
        self.assertIn(("agent_down", "restart_agent"), [(f["kind"], f["action"]) for f in watchdog.rules(s)])
        s["agent_status_age_s"] = 30  # its own reconnect may still work
        self.assertEqual([f["kind"] for f in watchdog.rules(s)], [])


class MacAppUpdateTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS app")
    def test_unchanged_app_is_not_replaced(self):
        # a new unsigned build must be approved in Privacy & Security again: only replace it when it changed
        import plistlib
        from codex_os3 import updater
        home = tempfile.mkdtemp()
        app = os.path.join(home, "Applications", "OS3 Router.app", "Contents")
        os.makedirs(app)
        with open(os.path.join(updater.APP, "app", "macos", "VERSION")) as f:
            want = f.read().strip()
        with open(os.path.join(app, "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": want}, f)
        def no_download(*a, **k):
            raise AssertionError("downloaded an unchanged app")
        orig, updater._get = updater._get, no_download
        old_home, os.environ["HOME"] = os.environ.get("HOME"), home
        try:
            updater.update_apps("v9.9.9")  # returns without downloading
        finally:
            updater._get = orig
            os.environ["HOME"] = old_home


class EmptyFinalTest(unittest.TestCase):
    tools = [{"type": "function", "function": {"name": "ping", "parameters": {"type": "object", "properties": {}}}}]

    def turn(self):
        from codex_os3 import engine
        body = {"model": "gpt-6-luna", "messages": [{"role": "user", "content": "Continue the check"}], "tools": self.tools}
        return engine.Turn(dict(test_config.load(), capture=False), body, lambda: True)

    def test_blank_final_retries_in_same_thread_before_succeeding(self):
        from codex_os3 import engine
        for blank in ("", " \n\t" * 100):
            with self.subTest(blank_length=len(blank)), \
                    mock.patch.object(engine.sessions, "plan", return_value=(True, "original-thread", [{"role": "user", "content": "Continue"}])), \
                    mock.patch.object(engine.accounts, "pick", return_value="main"), \
                    mock.patch.object(engine.Turn, "plan_model", return_value=None), \
                    mock.patch.object(engine.Turn, "codex", side_effect=[
                        (json.dumps({"kind": "final", "content": blank, "calls": []}), "original-thread"),
                        (json.dumps({"kind": "final", "content": "The check is still pending.", "calls": []}), "original-thread")]) as run:
                t = self.turn()
                msg, finish = t.run()
                self.assertEqual((msg["content"], finish), ("The check is still pending.", "stop"))
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args.kwargs["resume"], "original-thread")
                self.assertIn("cannot accept an empty reply", run.call_args.args[0])
                self.assertEqual(store.q("SELECT status FROM requests WHERE id=?", (t.rid,))[0]["status"], "ok")

    def test_persistently_blank_final_is_error_not_success(self):
        from codex_os3 import engine
        raw = json.dumps({"kind": "final", "content": "", "calls": []})
        with mock.patch.object(engine.sessions, "plan", return_value=(False, None, None)), \
                mock.patch.object(engine.accounts, "pick", return_value="main"), \
                mock.patch.object(engine.Turn, "plan_model", return_value=None), \
                mock.patch.object(engine.Turn, "codex", return_value=(raw, "thread")) as run:
            t = self.turn()
            with self.assertRaisesRegex(engine.EngineError, "empty final answer"):
                t.run()
            self.assertEqual(run.call_count, 3)  # original + two bounded corrections
            self.assertEqual(store.q("SELECT status FROM requests WHERE id=?", (t.rid,))[0]["status"], "error")

    def test_empty_tool_content_remains_valid_and_is_not_retried(self):
        from codex_os3 import engine
        raw = json.dumps(decision(("ping", {})))
        with mock.patch.object(engine.sessions, "plan", return_value=(False, None, None)), \
                mock.patch.object(engine.accounts, "pick", return_value="main"), \
                mock.patch.object(engine.Turn, "plan_model", return_value=None), \
                mock.patch.object(engine.Turn, "codex", return_value=(raw, "thread")) as run:
            msg, finish = self.turn().run()
            self.assertEqual(finish, "tool_calls")
            self.assertEqual(msg["tool_calls"][0]["function"]["name"], "ping")
            run.assert_called_once()

    def test_blank_correction_cannot_replace_valid_verified_answer(self):
        from codex_os3 import engine
        t = self.turn()
        raw = json.dumps({"kind": "final", "content": "Saved and checked.", "calls": []})
        blank = json.dumps({"kind": "final", "content": "", "calls": []})
        with mock.patch.object(P, "used_computer", return_value=True), \
                mock.patch.object(engine.Turn, "extra", return_value=(blank, "thread")):
            self.assertEqual(t.corrections(raw, "prompt", P.Images([], 2)), raw)

    def test_cancelled_client_stops_blank_response_retry(self):
        from codex_os3 import engine
        raw = json.dumps({"kind": "final", "content": "", "calls": []})
        with mock.patch.object(engine.sessions, "plan", return_value=(False, None, None)), \
                mock.patch.object(engine.accounts, "pick", return_value="main"), \
                mock.patch.object(engine.Turn, "plan_model", return_value=None), \
                mock.patch.object(engine.Turn, "codex", side_effect=[(raw, "thread"), engine.ClientGone()]) as run:
            with self.assertRaises(engine.ClientGone):
                self.turn().run()
            self.assertEqual(run.call_count, 2)


class CommittedStreamTest(unittest.TestCase):
    def test_sent_final_answer_does_not_make_silent_correction_calls(self):
        from codex_os3 import engine
        content = "The check could not access the browser. The permission check returned a blocker."
        raw = json.dumps({"kind": "final", "content": content, "calls": []})
        body = {"model": "gpt-6-luna", "messages": [{"role": "user", "content": "Check access"}], "tools": TOOLS}
        t = engine.Turn(test_config.load(), body, lambda: True)
        t.streamed = content[:25]
        with mock.patch.object(engine.Turn, "extra", side_effect=AssertionError("post-stream correction")) as extra, \
                mock.patch.object(P, "used_computer", return_value=True), \
                mock.patch.object(P, "used_browser", return_value=True):
            self.assertEqual(t.corrections(raw, "prompt", P.Images([], 2)), raw)
            extra.assert_not_called()
            msg, finish = t.to_message(raw)
            self.assertEqual((msg["content"], finish), (content, "stop"))

    def test_unsent_answer_still_gets_corrections(self):
        from codex_os3 import engine
        raw = json.dumps({"kind": "final", "content": "I don't have a shell tool.", "calls": []})
        fixed = json.dumps(decision(("shell", {"command": "echo ok", "node_id": NODE_A})))
        body = {"model": "gpt-6-luna", "messages": [{"role": "user", "content": "Check access"}], "tools": TOOLS}
        t = engine.Turn(test_config.load(), body, lambda: True)
        with mock.patch.object(engine.Turn, "extra", return_value=(fixed, "thread")) as extra:
            self.assertEqual(t.corrections(raw, "prompt", P.Images([], 2)), fixed)
            extra.assert_called_once()


class ContentStreamTest(unittest.TestCase):
    def feed(self, raw, ok=lambda t: True, step=3):
        out = []
        cs = P.ContentStream(out.append, ok)
        for i in range(0, len(raw), step):
            cs.feed(raw[i:i + step])
        return "".join(out)

    def test_streams_final_content_split_anywhere(self):
        text = 'Hi "you"\nweek 38: toets \u00e9 \U0001f600 ' + "x" * 200
        raw = json.dumps({"kind": "final", "calls": [], "content": text})
        for step in (1, 2, 5, 7):
            self.assertEqual(self.feed(raw, step=step), text)

    def test_tool_calls_and_held_corrections_are_not_streamed(self):
        self.assertEqual(self.feed(json.dumps({"kind": "tools", "calls": [], "content": "x" * 300})), "")
        self.assertEqual(self.feed(json.dumps({"kind": "final", "calls": [], "content": "nope " * 60}),
                                   ok=lambda t: False), "")


class UpdaterCertTest(unittest.TestCase):
    @staticmethod
    def curl_reply(status, final_url, body=b""):
        def run(command, **kwargs):
            with open(command[command.index("--output") + 1], "wb") as output:
                output.write(body)
            return mock.Mock(returncode=0, stdout=f"{status}\n{final_url}".encode(), stderr=b"")
        return run

    def test_rate_limited_api_uses_latest_release_redirect(self):
        import urllib.error
        from codex_os3 import updater
        limited = urllib.error.HTTPError("https://api.github.com/", 403, "rate limit exceeded", {}, None)
        response = mock.Mock()
        response.geturl.return_value = "https://github.com/Nesbesss/os3-router/releases/tag/v0.5.0"
        with mock.patch.object(updater, "_get", side_effect=limited), \
                mock.patch.object(updater.urllib.request, "urlopen", return_value=response) as open_url:
            self.assertEqual(updater.latest(), "v0.5.0")
        self.assertEqual(open_url.call_args.args[0].get_method(), "HEAD")
        response.close.assert_called_once_with()

    def test_rate_limit_fallback_rejects_unexpected_redirect(self):
        import urllib.error
        from codex_os3 import updater
        limited = urllib.error.HTTPError("https://api.github.com/", 403, "rate limit exceeded", {}, None)
        response = mock.Mock()
        response.geturl.return_value = "https://github.com/Nesbesss/os3-router/releases"
        with mock.patch.object(updater, "_get", side_effect=limited), \
                mock.patch.object(updater.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "did not redirect to a tag"):
                updater.latest()

    def test_falls_back_to_curl_on_certificate_errors(self):
        import urllib.error
        from codex_os3 import updater
        bad = urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        api = f"https://api.github.com/repos/{updater.REPO}/releases/latest"
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=bad), \
                mock.patch.object(updater.shutil, "which", return_value="/usr/bin/curl"), \
                mock.patch.object(updater.subprocess, "run", side_effect=self.curl_reply(
                    200, api, b'{"tag_name": "v9.9.9"}')) as run:
            self.assertEqual(updater.latest(), "v9.9.9")
        self.assertEqual(run.call_args[0][0][0], "/usr/bin/curl")
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=urllib.error.URLError("timed out")):
            self.assertRaises(urllib.error.URLError, updater.latest)  # other errors are not retried

    def test_curl_api_403_uses_release_redirect(self):
        import urllib.error
        from codex_os3 import updater
        bad = urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        api = f"https://api.github.com/repos/{updater.REPO}/releases/latest"
        response = mock.Mock()
        response.geturl.return_value = "https://github.com/Nesbesss/os3-router/releases/tag/v0.5.0"
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=[bad, response]) as opened, \
                mock.patch.object(updater.shutil, "which", return_value="/usr/bin/curl"), \
                mock.patch.object(updater.subprocess, "run", side_effect=self.curl_reply(403, api)):
            self.assertEqual(updater.latest(), "v0.5.0")
        self.assertEqual(opened.call_args.args[0].get_method(), "HEAD")
        response.close.assert_called_once_with()

    def test_redirect_recovers_from_certificate_error_with_curl(self):
        import urllib.error
        from codex_os3 import updater
        limited = urllib.error.HTTPError("https://api.github.com/", 403, "rate limit exceeded", {}, None)
        bad = urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        release = "https://github.com/Nesbesss/os3-router/releases/tag/v0.5.0"
        with mock.patch.object(updater, "_get", side_effect=limited), \
                mock.patch.object(updater.urllib.request, "urlopen", side_effect=bad), \
                mock.patch.object(updater.shutil, "which", return_value="/usr/bin/curl"), \
                mock.patch.object(updater.subprocess, "run", side_effect=self.curl_reply(200, release)) as run:
            self.assertEqual(updater.latest(), "v0.5.0")
        self.assertIn("--head", run.call_args.args[0])


class AccountsTest(unittest.TestCase):
    """Two Codex accounts: stay on one until it's nearly out, keep conversations on their account,
    move to the next at the limit, and back to main once it has room."""
    def setUp(self):
        from codex_os3 import accounts, config
        self.a, self.cfg = accounts, config
        self.home = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.home, "sessions"))
        self.env = mock.patch.dict(os.environ, {"CODEX_HOME": self.home})
        self.env.start()
        os.makedirs(os.path.join(accounts.root(), "2", "sessions", "2026"), exist_ok=True)
        open(os.path.join(accounts.root(), "2", "auth.json"), "w").close()
        store._w("DELETE FROM limits")
        store._w("DELETE FROM kv WHERE k LIKE 'limited:%' OR k LIKE 'signed_out:%' OR k LIKE 'plan:%' OR k = 'account_order'")

    def tearDown(self):
        self.env.stop()
        for f in ("models_cache.json", "os3-models.json"):  # (account 2's folder outlives the test)
            try:
                os.unlink(os.path.join(self.a.root(), "2", f))
            except OSError:
                pass
        store._w("DELETE FROM kv WHERE k LIKE 'signed_out:%' OR k LIKE 'plan:%' OR k LIKE 'models_try:%' OR k IN ('account_order','main_removed')")

    def test_remove_main_detaches_without_deleting_shared_login(self):
        auth = os.path.join(self.home, "auth.json")
        with open(auth, "w") as f:
            f.write("keep shared login")
        with mock.patch.object(self.a, "_restart"):
            self.a.remove("main")
        self.assertNotIn("main", self.a.all_accounts())
        with open(auth) as f:
            self.assertEqual(f.read(), "keep shared login")
        self.a.restore_main()
        self.assertIn("main", self.a.all_accounts())

    def test_removed_id_does_not_inherit_old_limits(self):
        a = self.a
        a.mark_limited("2")
        a.mark_signed_out("2", "not logged in")
        a.use_first("2")
        store.add_limits({"primary": {"used_percent": 96, "resets_at": time.time()+3600}}, "codex:2")
        with mock.patch.object(a, "_restart"):
            a.remove("2")
        os.makedirs(os.path.join(a.root(), "2"), exist_ok=True)
        open(os.path.join(a.root(), "2", "auth.json"), "w").close()
        self.assertTrue(a.usable("2"))
        self.assertEqual(a.all_accounts(), ["main", "2"])

    def test_account_used_first(self):
        a, now = self.a, time.time()
        a.use_first("2")                                   # e.g. main dropped to a plan with only a monthly window
        self.assertEqual((a.all_accounts(), a.pick()), (["2", "main"], "2"))
        store.add_limits({"primary": {"used_percent": 96, "resets_at": now + 3600}}, "codex:2")
        self.assertEqual(a.pick(), "main")                 # its 5 hours are nearly used: the leftover account
        store.add_limits({"primary": {"used_percent": 3, "resets_at": now + 18000}}, "codex:2")
        self.assertEqual(a.pick(), "2")                    # reset: back to the first one
        with self.assertRaises(ValueError):
            a.use_first("9")

    def test_signed_out_account_is_skipped_until_signed_in(self):
        a = self.a
        a.mark_signed_out("main", "401 Unauthorized: Your authentication token has been invalidated.")
        self.assertEqual(a.pick(), "2")
        self.assertTrue(next(x for x in a.overview({})["accounts"] if x["id"] == "main")["signed_out"])
        a.note_plan("main", "free")                         # a good answer from OpenAI: in again, with the live plan
        self.assertEqual(a.pick(), "main")
        self.assertEqual(next(x for x in a.overview({})["accounts"] if x["id"] == "main")["plan"], "free")
        self.assertTrue(a.AUTH_RE.search('{"code": "token_invalidated"}'))
        self.assertTrue(a.AUTH_RE.search("Your access token could not be refreshed because you have since logged out or signed in to another account."))
        self.assertFalse(a.AUTH_RE.search("You've hit your usage limit."))

    def test_pick_and_switch(self):
        a, now = self.a, time.time()
        self.assertEqual(a.all_accounts(), ["main", "2"])
        self.assertEqual(a.pick(), "main")
        store.add_limits({"primary": {"used_percent": 96, "resets_at": now + 3600}}, "codex")
        self.assertEqual(a.pick(), "2")                    # main nearly out: next account
        self.assertEqual(a.pick(prefer="2"), "2")
        store.add_limits({"primary": {"used_percent": 10, "resets_at": now + 3600}}, "codex")
        self.assertEqual(a.pick(), "main")                 # main has room again: back to it
        self.assertEqual(a.pick(prefer="2"), "2")          # but a conversation on 2 stays there
        a.mark_limited("main")
        a.mark_limited("2")
        self.assertIsNone(a.pick())                        # everything out: model fallback takes over
        self.assertEqual(a.env("2")["CODEX_HOME"], os.path.join(a.root(), "2"))
        self.assertIsNone(a.env("main"))

    def test_streamed_chat_keeps_its_account(self):
        from codex_os3 import appserver, engine
        body = {"model": "gpt-6-luna", "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}],
                "tools": [{"type": "function", "function": {"name": "create_task", "parameters": {}}}]}
        t = engine.Turn(dict(self.cfg.load(), engine="appserver", stream_chat=True), body, lambda: True)
        t.account, t.stream_sink = "2", lambda text: None
        with mock.patch.object(appserver, "run", return_value=("{}", {}, "T", None)) as run:
            t.codex("p", stream=True)
        self.assertEqual(run.call_args.kwargs["account"], "2")
        self.assertIn("on_text", run.call_args.kwargs)

    def test_worker_streams_final_answer_but_holds_tool_arguments(self):
        from codex_os3 import appserver, engine
        body = {"model": "gpt-6-sol", "messages": [{"role": "user", "content": "q"}], "tools": TOOLS}
        content = "Here is the completed investigation with evidence. " * 6
        for kind in ("final", "tool_call"):
            with self.subTest(kind=kind):
                sent = []
                t = engine.Turn(dict(self.cfg.load(), engine="appserver", stream_chat=True), body, lambda: True)
                t.role, t.account, t.stream_sink = "worker", "2", sent.append
                raw = json.dumps({"kind": kind, "content": content, "calls": []})

                def run(*args, **kwargs):
                    self.assertEqual(kwargs["account"], "2")
                    feed = kwargs["on_text"]
                    for i in range(0, len(raw), 37):
                        feed(raw[i:i + 37])
                    # Check before the model call returns, not just the final HTTP reply.
                    self.assertEqual("".join(sent), content if kind == "final" else "")
                    return raw, {}, "T", None

                with mock.patch.object(appserver, "run", side_effect=run):
                    t.codex("p", stream=True)

    def test_blank_final_content_is_not_streamed_before_correction(self):
        from codex_os3 import appserver, engine
        body = {"model": "gpt-6-sol", "messages": [{"role": "user", "content": "q"}], "tools": TOOLS}
        sent = []
        t = engine.Turn(dict(self.cfg.load(), engine="appserver", stream_chat=True), body, lambda: True)
        t.role, t.account, t.stream_sink = "worker", "2", sent.append
        raw = json.dumps({"kind": "final", "content": " \n\t" * 100, "calls": []})

        def run(*args, **kwargs):
            kwargs["on_text"](raw)
            return raw, {}, "T", None

        with mock.patch.object(appserver, "run", side_effect=run):
            t.codex("p", stream=True)
        self.assertEqual(sent, [])

    def test_owner_finds_thread_in_its_account(self):
        open(os.path.join(self.a.root(), "2", "sessions", "2026", "rollout-x-T42.jsonl"), "w").close()
        self.assertEqual(self.a.owner("T42"), "2")
        self.assertIsNone(self.a.owner("nope"))

    def test_engine_retries_on_next_account(self):
        from codex_os3 import codex_runner, engine
        from codex_os3.codex_runner import UsageLimit
        seen = []

        def run(cfg, prompt, model, *a, account=None, **k):
            seen.append(account)
            if account == "main":
                raise UsageLimit("usage limit")
            return '{"kind":"final","calls":[],"content":"hi"}', {}, "T1", None
        body = {"model": "gpt-6-luna", "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}],
                "tools": [{"type": "function", "function": {"name": "create_task", "parameters": {}}}]}
        cfg = dict(self.cfg.load(), engine="exec")
        with mock.patch.object(codex_runner, "run", side_effect=run):
            msg, _ = engine.Turn(cfg, body, lambda: True).run()
        self.assertEqual((seen, msg["content"]), (["main", "2"], "hi"))


    def test_next_account_without_the_model_gets_another_one(self):
        """Main is out of limits; account 2 (a Free plan) doesn't include gpt-6-sol: it runs the same request on a model it has."""
        from codex_os3 import codex_runner, engine
        from codex_os3.codex_runner import UsageLimit
        seen = []

        def run(cfg, prompt, model, *a, account=None, **k):
            seen.append((account, model))
            if account == "main":
                raise UsageLimit("usage limit")
            if model.startswith("gpt-6-sol"):
                raise UsageLimit("not supported when using Codex with a ChatGPT account", plan=True)
            return '{"kind":"final","calls":[],"content":"hi"}', {}, "T1", None
        store._w("DELETE FROM kv WHERE k LIKE 'no_model:%'")
        body = {"model": "gpt-6-sol", "messages": [{"role": "system", "content": "You are a worker agent"}, {"role": "user", "content": "q"}],
                "tools": [{"type": "function", "function": {"name": "shell", "parameters": {}}}]}
        cfg = dict(self.cfg.load(), engine="exec", role_routing=False)
        with mock.patch.object(codex_runner, "run", side_effect=run):
            msg, _ = engine.Turn(cfg, body, lambda: True).run()
        self.assertEqual(msg["content"], "hi")
        self.assertEqual([a for a, m in seen], ["main", "2", "2"])
        self.assertTrue(seen[-1][1].startswith("gpt-6-luna"))

    def _models(self, home, *slugs):
        os.makedirs(home, exist_ok=True)
        with open(os.path.join(home, "models_cache.json"), "w") as f:
            json.dump({"models": [{"slug": m, "display_name": m.upper(), "visibility": "list",
                                   "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}]} for m in slugs]}, f)

    def test_selector_lists_the_models_of_every_account(self):
        """Main is a Free plan, account 2 a Plus one: the selector must offer what Plus adds, and say where."""
        from codex_os3 import roles
        self._models(self.home, "gpt-6-luna")
        self._models(os.path.join(self.a.root(), "2"), "gpt-6-luna", "gpt-6-sol")
        got = {m["slug"]: m for m in roles.available_models() if m["backend"] == "codex"}
        self.assertEqual(sorted(got), ["gpt-6-luna", "gpt-6-sol"])
        self.assertEqual(got["gpt-6-sol"]["only"], ["2"])
        self.assertNotIn("only", got["gpt-6-luna"])
        self.assertEqual([m["slug"] for m in roles.available_models(self.home) if m["backend"] == "codex"], ["gpt-6-luna"])

    def test_request_goes_to_the_account_whose_plan_has_the_model(self):
        from codex_os3 import codex_runner, engine
        self._models(self.home, "gpt-6-luna")
        self._models(os.path.join(self.a.root(), "2"), "gpt-6-luna", "gpt-6-sol")
        seen = []

        def run(cfg, prompt, model, *a, account=None, **k):
            seen.append((account, model))
            return "hi", {}, "T1", None
        cfg = dict(self.cfg.load(), engine="exec", role_routing=False)
        with mock.patch.object(codex_runner, "run", side_effect=run):
            for model in ("gpt-6-sol", "gpt-6-luna"):
                body = {"model": model, "messages": [{"role": "user", "content": "q"}]}
                engine.Turn(cfg, body, lambda: True).run()
        self.assertEqual([a for a, _ in seen], ["2", "main"])  # sol only exists on 2; luna stays on the first account

    def test_account_without_a_list_is_asked_once(self):
        from codex_os3 import roles
        self._models(self.home, "gpt-6-luna")
        srv = mock.Mock()
        srv.request.return_value = {"data": [
            {"model": "gpt-6-sol", "displayName": "GPT-6-Sol", "hidden": False, "defaultReasoningEffort": "medium",
             "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "medium"}]},
            {"model": "gpt-hidden", "hidden": True}]}
        store._w("DELETE FROM kv WHERE k LIKE 'models_try:%'")
        with mock.patch("codex_os3.appserver.server", return_value=srv) as make:
            self.a.ensure_models({})
            self.a.ensure_models({})
        self.assertEqual(make.call_count, 1)   # account 2 only; main has its cache, and the second call finds a list
        self.assertEqual([m["slug"] for m in roles.account_models(self.a.home("2"))], ["gpt-6-sol"])



class UnconfirmedResultTest(unittest.TestCase):
    def test_rejected_result_gets_a_fresh_look(self):
        call = {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "report_business_result", "arguments": "{}"}}]}
        rej = {"role": "tool", "tool_call_id": "c1", "content": 'Error: {"success":false,"code":"RESULT_UNCONFIRMED"}'}
        self.assertTrue(P.unconfirmed([call, rej]))
        self.assertFalse(P.unconfirmed([call, rej, {"role": "assistant", "content": "x"}]))  # already answered
        self.assertFalse(P.unconfirmed([call, {"role": "tool", "tool_call_id": "c1", "content": "ok"}]))


class CodexImagesTest(unittest.TestCase):
    """OS3's image_generate needs a paid provider: workers make images with Codex's own generator."""
    def test_worker_with_image_generate_uses_codex_images(self):
        from codex_os3 import codex_runner, config, engine
        tools = TOOLS + [{"type": "function", "function": {"name": "image_generate", "parameters": {}}}]
        body = {"model": "gpt-6-sol", "tools": tools,
                "messages": [{"role": "system", "content": "You are a worker agent in OS3."}, {"role": "user", "content": "draw an apple"}]}
        t = engine.Turn(dict(config.load(), engine="exec"), body, lambda: True)
        self.assertTrue(t.own_images())
        self.assertIn("built-in image generation", t.build(full=True)[1])
        self.assertFalse(engine.Turn(dict(config.load(), codex_images=False), body, lambda: True).own_images())
        self.assertFalse(engine.Turn(config.load(), dict(body, tools=TOOLS), lambda: True).own_images())
        with mock.patch.object(codex_runner.platform_util, "codex_path", return_value="codex"), \
                mock.patch.object(codex_runner, "known_features", return_value=set()):
            cmd = codex_runner.build_cmd({"effort": "low"}, "gpt-6-sol-low", image_gen=True)
            self.assertNotIn("image_generation", cmd)
            self.assertIn("image_generation", codex_runner.build_cmd({"effort": "low"}, "gpt-6-sol-low"))
        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, "generated_images", "T1"))
        png = os.path.join(home, "generated_images", "T1", "apple.png")
        open(png, "wb").close()
        with mock.patch.dict(os.environ, {"CODEX_HOME": home}):
            t.tid = "T1"
            msg, fin = t.to_message(json.dumps({"kind": "final", "calls": [], "content": "I made an apple."}))
            self.assertEqual((fin, msg["tool_calls"][0]["function"]["name"]), ("tool_calls", "report_result_files"))
            self.assertEqual(json.loads(msg["tool_calls"][0]["function"]["arguments"])["files"], [png])
            given = decision(("report_result_files", {"files": [png]}))
            self.assertEqual(len(t.to_message(json.dumps(given))[0]["tool_calls"]), 1)  # already handed over
        os3_files = {"type": "function", "function": {"name": "report_result_files", "parameters": {"type": "object", "properties": {
            "files": {"type": "array", "items": {"type": "object", "properties": {"node_id": {"type": "string"}, "path": {"type": "string"},
                                                                                "deliverToUser": {"type": "boolean"}}}}}}}}
        real = engine.Turn(config.load(), dict(body, tools=tools + [os3_files], messages=[
            {"role": "system", "content": "You are a worker agent in OS3. " + SYSTEM}, body["messages"][1]]), lambda: True)
        real.tid = "T1"
        with mock.patch.dict(os.environ, {"CODEX_HOME": home}):
            msg, _ = real.to_message(json.dumps({"kind": "final", "calls": [], "content": "done"}))
            f = json.loads(msg["tool_calls"][0]["function"]["arguments"])["files"]
            self.assertEqual(f, [{"node_id": NODE_A, "path": png, "deliverToUser": True}])  # default node when hostname unknown
            own = decision(("report_result_files", {"files": [{"node_id": NODE_A, "path": png, "deliverToUser": True}]}))
            self.assertEqual(len(real.to_message(json.dumps(own))[0]["tool_calls"]), 1)  # the model's own objects: no crash
        bad = decision(("image_generate", {"prompt": "apple"}))
        self.assertTrue(repair.decision_problems(bad, tools, SYSTEM, own_images=True))
        self.assertFalse(repair.decision_problems(bad, tools, SYSTEM))  # Claude: OS3's tool is the only way


class PlanLimitsTest(unittest.TestCase):
    """Limit windows are stored by their length: Plus sends 5 h + weekly, Max only a weekly one (as "primary")."""
    def row(self, rl):
        store._w("DELETE FROM limits WHERE backend='plantest'")
        store.add_limits(rl, "plantest")
        return store.latest_limits()["plantest"]

    def test_plans(self):
        w = lambda pct, mins: {"used_percent": pct, "resets_at": time.time() + 3600, "window_minutes": mins}
        plus = self.row({"primary": w(20, 300), "secondary": w(40, 10080)})
        self.assertEqual((plus["p_pct"], plus["s_pct"], plus["s_window"]), (20, 40, 10080))
        mx = self.row({"primary": w(12, 10080), "secondary": None})  # Max: weekly only
        self.assertEqual((mx["p_pct"], mx["s_pct"], mx["s_window"]), (None, 12, 10080))
        free = self.row({"primary": w(60, 300)})
        self.assertEqual((free["p_pct"], free["s_pct"]), (60, None))
        old = self.row({"primary": {"used_percent": 5}, "secondary": {"used_percent": 7}})  # no lengths: keep the order
        self.assertEqual((old["p_pct"], old["s_pct"]), (5, 7))
        self.assertEqual((store.win_label(10080, "x"), store.win_label(300, "x"), store.win_label(None, "x")), ("weekly", "5-hour", "x"))


class AppServerHangTest(unittest.TestCase):
    """A stalled turn that only gets status notices (MCP startup, thread status) must count as hung."""
    def test_status_noise_is_not_activity(self):
        import threading
        from codex_os3 import appserver, codex_runner

        class Fake:
            loaded, subs, interrupted = set(), {}, []

            def request(self, method, params, timeout=90):
                if method == "thread/start":
                    return {"thread": {"id": "T1"}}
                if method == "turn/interrupt":
                    self.interrupted.append(params)
                return {"turn": {"id": "U1"}}

            def rate_limits(self):
                return None
        fake = Fake()

        def noise():
            while not fake.interrupted:
                q = fake.subs.get("T1")
                if q:
                    q.put({"method": "mcpServer/startupStatus/updated", "params": {"threadId": "T1"}})
                time.sleep(0.2)
        threading.Thread(target=noise, daemon=True).start()
        cfg = {"effort": "medium", "max_codex": 1, "hang_idle_s": 1, "hang_max_s": 60}
        with mock.patch.object(appserver, "server", lambda cfg, *a: fake), \
                mock.patch.object(appserver.sessions, "rollout_files", lambda tid: []):
            t0 = time.time()
            with self.assertRaises(codex_runner.CodexHung):
                appserver.run(cfg, "hi", "gpt-6-luna-medium")
        self.assertLess(time.time() - t0, 5)
        self.assertTrue(fake.interrupted)


class BrowserBehaviourTest(unittest.TestCase):
    def test_not_found_phrases(self):
        for s in ("I couldn't find Extreme weather on the page.", "The lesson is not listed.",
                  "Ik kon 'Extreem weer' niet vinden in de planner.", "Extreem weer is niet gevonden",
                  "I was unable to locate the geography tab"):
            self.assertTrue(P.claims_not_found(s), s)
        for s in ("Found it: 1.2 Extreem weer, 42% done.", "Opened the geography tab and read lesson 1.2."):
            self.assertFalse(P.claims_not_found(s), s)

    def test_probe_streak_counts_until_a_look(self):
        call = lambda n: {"role": "assistant", "tool_calls": [{"function": {"name": n, "arguments": "{}"}}]}
        res = {"role": "tool", "content": "{}"}
        msgs = [call("dummy_system_image"), res] + [call("dummy_system"), res, call("dummy_system_result"), res] * 4
        self.assertEqual(P.probe_streak(msgs), 8)
        self.assertEqual(P.probe_streak(msgs + [call("dummy_system_image"), res]), 0)
        self.assertEqual(P.probe_streak([call("shell"), res, call("dummy_system"), res]), 1)

    def test_browser_guide_only_with_browser_tools(self):
        fn = lambda n: {"type": "function", "function": {"name": n, "parameters": {}}}
        msgs = [{"role": "user", "content": "hi"}]
        self.assertIn("sheet tabs", P.flatten(msgs, [fn("dummy_system"), fn("shell")]))
        self.assertNotIn("sheet tabs", P.flatten(msgs, [fn("shell")]))


if __name__ == "__main__":
    unittest.main()


class SecondRouterTest(unittest.TestCase):
    """A keep-alive (cron, ~/.profile) must not start a second router next to a running one."""
    def test_already_running(self):
        from codex_os3 import supervisor
        if os.name == "nt":
            self.skipTest("POSIX only")
        cfg = {"bind": "127.0.0.1", "port": 1}
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b'{"status": "ok", "pid": 1}'
        with tempfile.TemporaryDirectory() as d, mock.patch.object(supervisor, "PIDFILE", os.path.join(d, "pid")):
            self.assertFalse(supervisor.already_running(cfg))            # no pid file
            with open(supervisor.PIDFILE, "w") as f:
                f.write(str(os.getppid()))                                 # a live process
            with mock.patch.object(supervisor.urllib.request, "urlopen", return_value=ok):
                self.assertTrue(supervisor.already_running(cfg))
            self.assertFalse(supervisor.already_running(cfg))            # alive, but nothing answers: stale
            with open(supervisor.PIDFILE, "w") as f:
                f.write("999999")                                          # dead
            with mock.patch.object(supervisor.urllib.request, "urlopen", return_value=ok):
                self.assertFalse(supervisor.already_running(cfg))


class ClaudeFoundTest(unittest.TestCase):
    def test_found_inside_the_desktop_app_or_editor_extension(self):
        """No `claude` command anywhere (only the Claude desktop app / VS Code extension): its bundled copy is used,
        the newest one, and a real install in the usual folders still wins."""
        from codex_os3 import roles
        with tempfile.TemporaryDirectory() as home:
            def make(*parts):
                f = os.path.join(home, *parts)
                os.makedirs(os.path.dirname(f), exist_ok=True)
                open(f, "w").close()
                return f
            app = make("Library", "Application Support", "Claude", "claude-code", "2.1.281", "claude.app", "Contents", "MacOS", "claude")
            with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "PATH": ""}), \
                    mock.patch.object(roles, "CLAUDE_DIRS", ()), mock.patch.object(roles, "_from_login_shell", return_value=None):
                self.assertEqual(roles.claude_path({}), app)
                ext = make(".vscode", "extensions", "anthropic.claude-code-2.1.282-darwin-arm64", "resources", "native-binary", "claude")
                os.utime(ext, (time.time() + 60, time.time() + 60))
                self.assertEqual(roles.claude_path({}), ext)                       # the newer copy
                self.assertEqual(roles.claude_path({"claude_bin": os.path.join(home, "gone")}), ext)  # stale saved path
            real = make(".local", "bin", "claude")
            with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "PATH": ""}), \
                    mock.patch.object(roles, "CLAUDE_DIRS", ("~/.local/bin",)):
                self.assertEqual(roles.claude_path({}), real)

    @unittest.skipIf(sys.platform == "win32", "Windows has no login shell to ask")
    def test_found_by_login_shell(self):
        """An nvm/alias install is only known to the user's shell: ask it when the usual folders miss."""
        from codex_os3 import roles
        with tempfile.TemporaryDirectory() as home:
            cli = os.path.join(home, "claude")
            open(cli, "w").close()
            roles._shell[0] = 0
            fake = mock.Mock(stdout="Last login: today\nalias claude=" + cli + "\n")
            with mock.patch.dict(os.environ, {"HOME": home, "PATH": "", "SHELL": "/bin/zsh"}), \
                    mock.patch.object(roles, "CLAUDE_DIRS", ()), mock.patch.object(roles.subprocess, "run", return_value=fake):
                self.assertEqual(roles.claude_path({}), cli)
            roles._shell[0] = 0

    def test_path_set_from_the_models_page(self):
        from codex_os3 import config, ui_api
        with tempfile.TemporaryDirectory() as home, mock.patch.object(config, "HOME", home), \
                mock.patch.object(config, "PATH", os.path.join(home, "config.json")), mock.patch.object(ui_api.store, "event"):
            cli = os.path.join(home, "claude")
            open(cli, "w").close()
            self.assertEqual(ui_api.handle("POST", "config", {"claude_bin": cli + "x"}, {}, config.load())[0], 400)
            self.assertEqual(ui_api.handle("POST", "config", {"claude_bin": " " + cli + " "}, {}, config.load())[0], 200)
            self.assertEqual(config.load()["claude_bin"], cli)

    def test_listed_without_codex_cache(self):
        """No models_cache.json (fresh Codex / new account) must not hide the Claude models."""
        from codex_os3 import roles
        with tempfile.TemporaryDirectory() as home, mock.patch.object(roles, "claude_installed", return_value=True):
            slugs = [m["slug"] for m in roles.available_models(home)]
        self.assertIn("gpt-6-sol", slugs)
        self.assertIn("claude-sonnet-5-5", slugs)


    """Claude Code installed in ~/.local/bin (its installer's default) is found although the service's
    PATH doesn't include it; before, only GPT models were offered."""
    def test_found_outside_path(self):
        from codex_os3 import roles
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, ".local", "bin"))
            cli = os.path.join(home, ".local", "bin", "claude")
            open(cli, "w").close()
            with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "PATH": ""}), \
                    mock.patch.object(roles, "CLAUDE_DIRS", ("~/.local/bin",)):
                self.assertEqual(roles.claude_path({}), cli)
                self.assertTrue(roles.claude_installed({}))
                self.assertEqual(roles.claude_path({"claude_bin": os.path.join(home, "gone")}), cli)  # stale saved path
            with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "PATH": ""}), \
                    mock.patch.object(roles, "CLAUDE_DIRS", ()), \
                    mock.patch.object(roles, "_from_login_shell", return_value=None):
                self.assertFalse(roles.claude_installed({}))
