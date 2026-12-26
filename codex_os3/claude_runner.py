"""Runs the official Claude Code CLI (`claude -p`, unmodified, signed in by the user with their
own account) as a decision backend, the same way codex_runner runs `codex exec`. Same
signature and return value as codex_runner.run."""
import base64, json, os, re, subprocess, time

from . import platform_util
from .codex_runner import WORKDIR, SignedOut, UsageLimit, _supervise, idle_limit, split_model, take

SYSTEM = ("You are the decision engine of an app. The app runs the tools listed in the prompt and "
          "sends you their results. Answer only through the structured output.")
MEDIA = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
# "Not logged in · Please run /login", "Invalid API key · Please run /login", an expired OAuth token
AUTH_RE = re.compile(r"not logged in|run /login|invalid api key|oauth token .{0,40}expired|authentication_error", re.I)
# Claude Code too old for the model, or no access to it: "There's an issue with the selected model (…). It may
# not exist or you may not have access to it."
MODEL_RE = re.compile(r"issue with the selected model|may not have access", re.I)
# bytes: Linux takes at most 128 KiB in one argument
APPEND_MAX = 100_000
EFFORTS = {"none": "low", "minimal": "low", "ultra": "max"}  # codex effort names without a Claude equivalent


def binary(cfg):
    from . import roles
    return platform_util.native_bin(roles.claude_path(cfg) or "claude")


# What a Claude Code session leaves in the environment of everything it starts. A router started from a
# terminal inside Claude Code (a developer, or Claude Code installing it) would hand them on, and the
# `claude` it runs would then behave like a child of that session instead of a run of its own.
SESSION_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
               "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
               "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_PID",
               "CLAUDE_EFFORT", "AI_AGENT")


def environ(bin_path, cfg=None):
    """npm/nvm installs are node scripts: services lack the user's PATH, so put the directory
    of claude (where nvm also keeps node) first. `claude_config_dir` picks the Claude Code profile
    (which account's login is used); without it Claude Code uses its default."""
    env = {k: v for k, v in os.environ.items() if k not in SESSION_ENV}
    env["PATH"] = os.path.dirname(os.path.realpath(bin_path)) + os.pathsep + os.path.dirname(bin_path) \
        + os.pathsep + env.get("PATH", "")
    home = (cfg or {}).get("claude_config_dir")
    if home:
        home = os.path.normpath(os.path.expanduser(home))
        if home == os.path.normpath(os.path.expanduser("~/.claude")):
            # the default profile is only the default while the variable is absent: with it set, even to this very
            # folder, Claude Code looks for its config and login elsewhere and says "not logged in"
            env.pop("CLAUDE_CONFIG_DIR", None)
        else:
            env["CLAUDE_CONFIG_DIR"] = home
    return env


_flags = {}  # claude binary -> the options its --help lists


def supports(bin_path, flag):
    """Does this Claude Code know a newer option? An unknown one is a hard error ("unknown option"), and
    people run very different versions: asked once per binary from its own --help."""
    if bin_path not in _flags:
        try:
            out = subprocess.run([bin_path, "--help"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                                 env=environ(bin_path), **platform_util.no_window_kwargs())
            _flags[bin_path] = set(re.findall(r"--[a-z][a-z-]+", out.stdout + out.stderr))
        except (OSError, subprocess.SubprocessError):
            return False  # not cached: a slow start must not switch the option off for good
    return flag in _flags[bin_path]


def build_cmd(cfg, model, schema=None, resume=None, keep=False, append=None):
    model, effort = split_model(model, cfg["effort"])
    # Claude Code's own tools, MCP servers, skills and user/project settings (incl. hooks) are
    # off: the app executes tools, Claude only decides.
    cmd = [binary(cfg), "-p", "--model", model, "--effort", EFFORTS.get(effort, effort),
           "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--include-partial-messages",  # streamed tokens = activity for hang detection
           "--tools", "", "--setting-sources", "project", "--strict-mcp-config",
           "--disable-slash-commands", "--system-prompt", SYSTEM]
    if append:  # the application's tools (prompt.preamble): fixed for a session, passed unchanged on every resume
        cmd += ["--append-system-prompt", append]
    if supports(cmd[0], "--safe-mode"):  # newer Claude Code: also no CLAUDE.md, plugins, memory or custom agents
        cmd.append("--safe-mode")
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    if resume:
        cmd += ["--resume", resume]
    elif not keep:
        cmd.append("--no-session-persistence")
    return cmd


def is_result(line):
    """The last event of a turn. (Not a substring test for one spelling: a Claude Code that prints the
    same JSON with other spacing or key order would never be seen to finish, and every call would hang.)"""
    if '"result"' not in line:
        return False
    try:
        return json.loads(line).get("type") == "result"
    except (ValueError, AttributeError):
        return False


def message(prompt, images=()):
    content = [{"type": "image", "source": {"type": "base64", "media_type": MEDIA.get(ext, "image/png"),
                                            "data": base64.b64encode(data).decode()}} for ext, data in images]
    content.append({"type": "text", "text": prompt})
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"


def limits(info):
    """rate_limit_event -> codex's rate_limits shape (primary = 5 h, secondary = weekly)."""
    w = info.get("unifiedWindows") or {}

    def win(k, minutes):
        x = w.get(k) or {}
        if x.get("utilization") is None:
            return None
        return {"used_percent": round(x["utilization"] * 100, 1), "resets_at": x.get("resetsAt"),
                "window_minutes": minutes}
    rl = {"primary": win("five_hour", 300), "secondary": win("seven_day", 10080)}
    return rl if rl["primary"] or rl["secondary"] else None


def run(cfg, prompt, model, schema=None, alive=lambda: True, images=(), resume=None, keep=False, role=None, append=None):
    """-> (text, usage, session_id, rate_limits). Raises ClientGone, CodexHung, UsageLimit,
    RuntimeError."""
    os.makedirs(WORKDIR, exist_ok=True)
    cmd = build_cmd(cfg, model, schema, resume, keep, append)
    release = take(cfg, role, alive)
    try:
        idle = idle_limit(cfg, split_model(model, cfg["effort"])[1], role)
        out, err, thread = _supervise(dict(cfg, hang_idle_s=idle), cmd, message(prompt, images), alive, resume,
                                      cwd=WORKDIR, final=is_result, env=environ(cmd[0], cfg))
    finally:
        release()

    result, rl, info = None, None, {}
    for line in out:
        if '"stream_event"' in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "result":
            result = e
        elif e.get("type") == "rate_limit_event":
            info = e.get("rate_limit_info") or {}
            rl = limits(info) or rl

    u = (result or {}).get("usage") or {}
    cached = u.get("cache_read_input_tokens", 0)
    usage = {"input_tokens": u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + cached,
             "cached_input_tokens": cached, "output_tokens": u.get("output_tokens", 0),
             "reasoning_output_tokens": (u.get("output_tokens_details") or {}).get("thinking_tokens", 0)}
    if result and not result.get("is_error"):
        so = result.get("structured_output")
        return (json.dumps(so) if so is not None else result.get("result") or ""), usage, thread, rl
    msg = ((result or {}).get("result") or " | ".join(map(str, (result or {}).get("errors") or []))
           or ("\n".join(err) or "no output from claude")[-600:])
    if "usage credits" in msg.lower() or "not available" in msg.lower() and "model" in msg.lower() or MODEL_RE.search(msg):
        raise UsageLimit(msg, plan=True)  # e.g. Fable on Pro: "requires usage credits"
    if AUTH_RE.search(msg):
        raise SignedOut(msg)
    if info.get("status") == "rejected" or "limit" in msg.lower() and ("usage" in msg.lower() or "reset" in msg.lower()):
        reset = info.get("resetsAt")
        raise UsageLimit(msg, time.strftime("%H:%M", time.localtime(reset)) if reset else "")
    raise RuntimeError(msg)
