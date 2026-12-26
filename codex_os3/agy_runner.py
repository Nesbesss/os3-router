"""Runs the official Antigravity CLI (`agy`, unmodified, signed in by the user with their
own Google account) as a decision backend, matching claude_runner.run and codex_runner.run."""
import json, os, re, shutil, tempfile

from . import platform_util, sessions
from .codex_runner import WORKDIR, SignedOut, UsageLimit, _supervise, idle_limit, split_model, take, wait_exiting

AGENT_NAME = "os3-decision"
AGENT_MD = """---
name: os3-decision
description: Decision engine for os3-router
---
You are the decision engine of an app. The app executes the tools listed in the prompt and sends you their results.
NEVER call any of your own built-in tools (no run_command, write_file, replace_file_content, browser tools, search_web, subagents, workflows, or MCP tools), EXCEPT `read_file` ONLY when an attached image file path is explicitly listed in the prompt.
When the prompt defines application tools and asks for a JSON decision (`kind`, `calls`, `content`), respond ONLY with that single raw JSON object (no markdown fences, no commentary outside the JSON).
When the prompt does not ask for that JSON decision format, answer directly.
"""

# Safe headless settings: request-review prevents any unapproved writes/commands while allowing read_file inside WORKDIR for attached images.
SETTINGS_JSON = json.dumps({
    "toolPermission": "request-review",
    "allowNonWorkspaceAccess": False,
    "permissions": {
        "deny": [
            "run_command", "write_file", "replace_file_content", "multi_replace_file_content",
            "notebook_edit",
            "invoke_subagent", "define_subagent", "run_workflow", "schedule",
            "call_mcp_tool", "search_web", "read_url_content",
            "open_browser_url", "browser_subagent",
            "generate_image",
        ]
    },
})

EFFORTS = {"none": "low", "minimal": "low", "max": "xhigh", "ultra": "xhigh"}

AUTH_RE = re.compile(r"authentication required|not logged in|not signed in|sign in|unauthenticated|oauth.{0,40}expired|invalid_grant", re.I)
PLAN_RE = re.compile(r"invalid model|not recognized as a known model|not eligible|not available (?:on|in|for) your|upgrade your plan", re.I)
LIMIT_RE = re.compile(r"quota|rate.?limit|usage.?limit|resource_exhausted|too many requests|429|limit reached|exhausted", re.I)


def binary(cfg):
    from . import roles
    return platform_util.native_bin(roles.agy_path(cfg) or "agy")


def environ(bin_path, cfg=None):
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(os.path.realpath(bin_path)) + os.pathsep + os.path.dirname(bin_path)         + os.pathsep + env.get("PATH", "")
    return env


def ensure_agent(workdir=WORKDIR):
    """Ensure WORKDIR/.agents/agents/os3-decision/agent.md exists so agy runs with minimal system prompt."""
    path = os.path.join(workdir, ".agents", "agents", AGENT_NAME, "agent.md")
    try:
        with open(path) as f:
            if f.read() == AGENT_MD:
                return path
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(AGENT_MD)
    os.replace(tmp, path)
    return path


def cli_model(model, default_effort="high"):
    """Map router model string (e.g. 'gemini-helium-xhigh' or 'agy-claude-opus-5-5-high') to agy --model."""
    slug, effort = split_model(model, default_effort)
    if slug.startswith("agy-"):
        slug = slug[4:]
    eff = EFFORTS.get(effort, effort)
    return f"{slug}-{eff}" if eff else slug


def build_cmd(cfg, model, resume=None):
    m = cli_model(model, cfg.get("effort") or "high")
    cmd = [
        binary(cfg),
        "--agent", AGENT_NAME,
        "--model", m,
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--disable-slash-commands",
        "--no-server",
        "--settings", SETTINGS_JSON,
    ]
    if resume:
        cmd += ["--conversation", resume]
    return cmd


def is_result(line):
    if '"result"' not in line:
        return False
    try:
        return json.loads(line).get("event") == "result"
    except (ValueError, AttributeError):
        return False


# agy truncates a single user message around ~191.5 KB (cutting off the end, where the latest
# user message and response-format instructions sit). When a huge fresh conversation exceeds this
# cap, trim earlier middle history while preserving the head (system + tools) and tail (latest turns).
MAX_PROMPT_BYTES = 180_000


def _utf8_prefix(text, max_bytes):
    b = text.encode("utf-8")
    if len(b) <= max_bytes:
        return text
    return b[:max_bytes].decode("utf-8", errors="ignore")


def _utf8_suffix(text, max_bytes):
    b = text.encode("utf-8")
    if len(b) <= max_bytes:
        return text
    return b[-max_bytes:].decode("utf-8", errors="ignore")


def trim_prompt(prompt, limit=MAX_PROMPT_BYTES):
    raw = prompt.encode("utf-8")
    if len(raw) <= limit:
        return prompt
    marker_tpl = "\n\n[... {n:,} bytes of earlier conversation history omitted to fit agy single-turn limit ...]\n\n"
    reserve = 160
    budget = max(1024, limit - reserve)
    # Keep system + tool preamble at the head (up to 40% of budget), and give the rest to the newest tail.
    head_max = min(int(budget * 0.40), 75_000)
    # Prefer cutting right after a section boundary inside the head budget if available
    head_slice = _utf8_prefix(prompt, head_max)
    cut = head_slice.rfind("\n\n")
    if cut > head_max // 2:
        head = head_slice[:cut]
    else:
        head = head_slice
    head_bytes = len(head.encode("utf-8"))
    tail_budget = max(512, budget - head_bytes)
    tail_slice = _utf8_suffix(prompt, tail_budget)
    # Align tail to a clean line boundary
    nl = tail_slice.find("\n")
    if 0 <= nl < 2000:
        tail = tail_slice[nl + 1:]
    else:
        tail = tail_slice
    omitted = max(0, len(raw) - len(head.encode("utf-8")) - len(tail.encode("utf-8")))
    return head + marker_tpl.format(n=omitted) + tail


def message(prompt):
    return json.dumps({"event": "user", "message": {"content": trim_prompt(prompt)}}) + "\n"


def parse_usage(lines, result):
    """Sum per-step usage emitted in this turn (result.usage is cumulative across resumed turns)."""
    inp = cached = out_tok = think = 0
    saw_step = False
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "step_update":
            su = e.get("step_update") or {}
            u = su.get("usage")
            if su.get("state") == "DONE" and isinstance(u, dict):
                saw_step = True
                c = u.get("cache_read_tokens", 0) or 0
                inp += (u.get("input_tokens", 0) or 0) + c
                cached += c
                out_tok += u.get("output_tokens", 0) or 0
                think += u.get("thinking_tokens", 0) or 0
    if not saw_step:
        u = (result or {}).get("usage") or {}
        c = u.get("cache_read_tokens", 0) or 0
        inp = (u.get("input_tokens", 0) or 0) + c
        cached = c
        out_tok = u.get("output_tokens", 0) or 0
        think = u.get("thinking_tokens", 0) or 0
    return {
        "input_tokens": inp,
        "cached_input_tokens": cached,
        "output_tokens": out_tok,
        "reasoning_output_tokens": think,
    }


def _cleanup_conv(thread):
    for f in sessions.rollout_files(thread):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(f + suffix)
            except OSError:
                pass


def run(cfg, prompt, model, schema=None, alive=lambda: True, images=(), resume=None, keep=False, role=None):
    """-> (text, usage, session_id, rate_limits). Raises ClientGone, CodexHung, UsageLimit, RuntimeError."""
    os.makedirs(WORKDIR, exist_ok=True)
    ensure_agent(WORKDIR)
    img_dir = None
    try:
        if images:
            img_root = os.path.join(WORKDIR, "agy-images")
            os.makedirs(img_root, exist_ok=True)
            img_dir = tempfile.mkdtemp(prefix="img-", dir=img_root)
            notes = []
            for idx, (ext, data) in enumerate(images, 1):
                safe_ext = re.sub(r"[^a-z0-9]", "", (ext or "png").lower()) or "png"
                p = os.path.join(img_dir, f"image_{idx}.{safe_ext}")
                with open(p, "wb") as fh:
                    fh.write(data)
                notes.append(f"- image #{idx}: {p}")
            prompt = (prompt + "\n\n[Attached images are saved locally inside the workspace. "
                      "Call `read_file` on each path below to inspect them before producing your final JSON decision:\n"
                      + "\n".join(notes) + "\n]")

        cmd = build_cmd(cfg, model, resume)
        if resume:
            wait_exiting(resume)

        release = take(cfg, role, alive)
        try:
            idle = idle_limit(cfg, split_model(model, cfg["effort"])[1], role)
            out, err, thread = _supervise(
                dict(cfg, hang_idle_s=idle), cmd, message(prompt), alive, resume,
                cwd=WORKDIR, final=is_result, detach=bool(keep or resume), env=environ(cmd[0], cfg),
            )
        finally:
            release()
    finally:
        if img_dir:
            shutil.rmtree(img_dir, ignore_errors=True)

    result = None
    for line in out:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "init" and not thread:
            thread = e.get("conversation_id") or thread
        elif e.get("event") == "result":
            result = e.get("result") or {}
            thread = result.get("conversation_id") or e.get("conversation_id") or thread

    usage = parse_usage(out, result)
    if thread and not keep and not resume:
        _cleanup_conv(thread)

    if result and result.get("status") == "SUCCESS":
        so = result.get("structured_output")
        text = json.dumps(so) if so is not None else (result.get("response") or "")
        return text, usage, thread, None

    msg = ((result or {}).get("error") or (result or {}).get("response")
           or ("\n".join(err) or "no output from agy")[-600:])
    if PLAN_RE.search(msg):
        raise UsageLimit(msg, plan=True)
    if AUTH_RE.search(msg):
        raise SignedOut(msg)
    if LIMIT_RE.search(msg):
        raise UsageLimit(msg)
    raise RuntimeError(msg)
