"""Unit tests for the Google Antigravity (`agy`) CLI backend."""
import os, sys, tempfile, unittest
from unittest import mock

from codex_os3 import agy_runner, codex_runner, config, onboarding, roles, sessions, ui_api


FAKE_AGY_PY = os.path.join(os.path.dirname(__file__), "fake_agy", "agy.py")


def _fake_agy_bin(tmp_dir):
    if sys.platform != "win32":
        return FAKE_AGY_PY
    shim = os.path.join(tmp_dir, "agy.cmd")
    with open(shim, "w") as f:
        f.write(f'@echo off\r\n"{sys.executable}" "{FAKE_AGY_PY}" %*\r\n')
    return shim


class AgyBackendTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fake_agy = _fake_agy_bin(self._tmp.name)

    def test_backend_classification(self):
        self.assertEqual(roles.backend("gemini-helium"), "agy")
        self.assertEqual(roles.backend("gemini-helium-xhigh"), "agy")
        self.assertEqual(roles.backend("gemini-4-neon-high"), "agy")
        self.assertEqual(roles.backend("agy-claude-opus-5-5-high"), "agy")
        self.assertEqual(roles.backend("claude-opus-5-6-high"), "claude")
        self.assertEqual(roles.backend("gpt-6-luna-medium"), "codex")

    def test_fit_effort_and_cli_model(self):
        self.assertEqual(roles.fit_effort("gemini-helium", "xhigh"), "xhigh")
        self.assertEqual(roles.fit_effort("gemini-helium", "max"), "xhigh")
        self.assertEqual(roles.fit_effort("gemini-helium", "none"), "low")
        self.assertEqual(roles.fit_effort("gemini-4-carbon", "xhigh"), "high")
        self.assertEqual(agy_runner.cli_model("gemini-helium-xhigh"), "gemini-helium-xhigh")
        self.assertEqual(agy_runner.cli_model("agy-claude-opus-5-5-high"), "claude-opus-5-5-high")

    def test_pick_all_roles_helium_xhigh(self):
        cfg = dict(config.DEFAULTS, agy_bin=self.fake_agy, role_routing=True, roles={
            "chat": {"model": "gemini-helium", "effort": "xhigh"},
            "worker": {"model": "gemini-helium", "effort": "xhigh"},
            "background": {"model": "gemini-helium", "effort": "xhigh"},
        })
        for role in roles.ROLES:
            self.assertEqual(roles.pick(cfg, role, "os3-router"), "gemini-helium-xhigh")

    def test_run_usage_resume_cleanup_and_images(self):
        conv_dir = os.path.join(self._tmp.name, "conversations")
        cfg = dict(config.DEFAULTS, agy_bin=self.fake_agy)
        with mock.patch.object(roles, "agy_home", return_value=self._tmp.name), \
             mock.patch.dict(os.environ, {"FAKE_AGY_CONV_DIR": conv_dir, "FAKE_AGY_MODE": "ok"}):
            text, usage, tid, rl = agy_runner.run(cfg, "hello", "gemini-helium-xhigh", keep=True, role="chat")
            self.assertEqual(tid, "agy-conv-1234")
            self.assertIsNone(rl)
            self.assertEqual(usage, {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50, "reasoning_output_tokens": 30})
            self.assertIn("model=gemini-helium-xhigh", text)
            self.assertTrue(sessions.is_agy(tid))
            self.assertEqual(sessions.thread_backend(tid), "agy")

            text2, _, tid2, _ = agy_runner.run(cfg, "next", "gemini-helium-xhigh", resume=tid, keep=True, role="chat")
            self.assertEqual(tid2, tid)
            self.assertIn("resume=agy-conv-1234", text2)

            os.unlink(os.path.join(conv_dir, f"{tid}.db"))
            agy_runner.run(cfg, "one-off", "gemini-helium-xhigh", keep=False, role="background")
            self.assertFalse(os.path.exists(os.path.join(conv_dir, f"{tid}.db")))

        with mock.patch.dict(os.environ, {"FAKE_AGY_MODE": "check_img"}):
            text3, _, _, _ = agy_runner.run(cfg, "look", "gemini-helium-xhigh", images=[("png", b"\x89PNGfake")], role="worker")
            self.assertIn("img_exists=True", text3)

    def test_error_mapping(self):
        cfg = dict(config.DEFAULTS, agy_bin=self.fake_agy)
        with mock.patch.dict(os.environ, {"FAKE_AGY_MODE": "auth_err"}):
            with self.assertRaises(codex_runner.SignedOut):
                agy_runner.run(cfg, "hi", "gemini-helium-xhigh")
        with mock.patch.dict(os.environ, {"FAKE_AGY_MODE": "limit_err"}):
            with self.assertRaises(codex_runner.UsageLimit) as ctx:
                agy_runner.run(cfg, "hi", "gemini-helium-xhigh")
            self.assertFalse(ctx.exception.plan)
        with mock.patch.dict(os.environ, {"FAKE_AGY_MODE": "plan_err"}):
            with self.assertRaises(codex_runner.UsageLimit) as ctx:
                agy_runner.run(cfg, "hi", "gemini-helium-xhigh")
            self.assertTrue(ctx.exception.plan)

    def test_ui_api_and_onboarding(self):
        cfg = dict(config.DEFAULTS, agy_bin=self.fake_agy, role_routing=True, roles={
            "chat": {"model": "gemini-helium", "effort": "xhigh"},
            "worker": {"model": "gemini-helium", "effort": "xhigh"},
            "background": {"model": "gemini-helium", "effort": "xhigh"},
        })
        info = ui_api.agy_info(cfg, fresh=True)
        self.assertTrue(info["logged_in"])
        self.assertEqual(info["email"], "test@example.com")
        step = onboarding.engine_step(cfg)
        self.assertEqual(step["state"], "ok")
        self.assertIn("Antigravity", step["detail"])

    def test_trim_prompt_preserves_head_and_tail(self):
        small = "HEAD\nshort body\nTAIL"
        self.assertEqual(agy_runner.trim_prompt(small, limit=1000), small)
        huge = "SYSTEM_AND_TOOLS\n\n" + ("middle history line\n" * 15000) + "\nLATEST_USER_MSG_AND_FORMAT"
        trimmed = agy_runner.trim_prompt(huge, limit=20000)
        self.assertLessEqual(len(trimmed.encode("utf-8")), 20000)
        self.assertTrue(trimmed.startswith("SYSTEM_AND_TOOLS"))
        self.assertTrue(trimmed.endswith("LATEST_USER_MSG_AND_FORMAT"))
        self.assertIn("omitted to fit agy single-turn limit", trimmed)


if __name__ == "__main__":
    unittest.main()
