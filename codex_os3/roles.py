"""Which OS3 role a request comes from, and which model/effort serves that role.

OS3 in "local" mode sends the same model id for everything, but the requests differ:
  chat        the orchestrator you talk to: create_task, notify_before_act, steer_task, …
  worker      background workers doing the job: "You are a worker agent", shell, computer_use, files
  background  small housekeeping calls: memory/fact extraction, reply review, titles (few or no tools)
"""
import glob, json, os, re, shutil, subprocess, sys, time

ROLES = ("chat", "worker", "background")
# Named after what the calls do, not after OS3's model tiers: OS3 renamed those ("small" is shown as
# "background" and "standard" as "main" since late 2026), and a Local model serves every tier anyway.
LABEL = {"chat": "Chat", "worker": "Workers", "background": "Background"}
# The model id to enter in OS3: a neutral name for "whatever the router's settings say". Any other id
# still works; it only decides the model when per-role models are switched off.
ROUTER_MODEL = "os3-router"
CHAT_TOOLS = {"create_task", "notify_before_act", "steer_task", "cancel_task", "report_task_on", "render_ui"}
WORKER_TOOLS = {"computer_use", "computer_use_prepare", "shell", "file_read", "file_write", "file_edit",
                "dummy_system", "feed_image"}


def classify(body):
    tools = {t.get("function", t).get("name", "") for t in body.get("tools") or []}
    system = ""
    for m in body.get("messages") or []:
        if m.get("role") == "system":
            c = m.get("content")
            system = c if isinstance(c, str) else " ".join(p.get("text", "") for p in c or [] if isinstance(p, dict))
            break
    if "worker agent" in system.lower() or (tools & WORKER_TOOLS and not tools & CHAT_TOOLS):
        return "worker"
    if tools & CHAT_TOOLS:
        return "chat"
    if tools & BACKGROUND_MARKERS:
        return "background"
    return "chat" if tools else "background"  # unknown tools (e.g. OS3's connection test) = main chat


# tools only OS3's housekeeping calls get: memory/fact extraction and the reply reviewer
BACKGROUND_MARKERS = {"emit_facts", "emit_merged_soul", "extract_file_signals", "report_missed_action",
                      "report_correction"}


EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]


def requested_effort(body):
    """The effort OS3's reasoning sliders send (OpenAI's two request shapes), or None."""
    r = body.get("reasoning")
    e = body.get("reasoning_effort") or (r.get("effort") if isinstance(r, dict) else None)
    return e.lower() if isinstance(e, str) and e.lower() in EFFORT_ORDER else None


CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]  # what `claude --effort` accepts
AGY_EFFORTS = ["low", "medium", "high", "xhigh"]  # what `agy --model <slug>-<effort>` accepts


def fit_effort(model, effort):
    """The nearest effort this model supports (e.g. OS3's "minimal" or "none" on a Claude model -> "low").
    A Claude/Antigravity model that isn't listed gets its CLI's levels, so no effort can reach its name."""
    m = next((x for x in all_codex_models() + CLAUDE + AGY if x["slug"] == model), None)
    efforts = m["efforts"] if m else (CLAUDE_EFFORTS if backend(model) == "claude" else AGY_EFFORTS if backend(model) == "agy" else None)
    if not efforts or effort in efforts:
        return effort
    if effort not in EFFORT_ORDER:  # a hand-edited config value
        return m["default_effort"] if m else "medium"
    i = EFFORT_ORDER.index(effort)
    return min(efforts, key=lambda e: abs(EFFORT_ORDER.index(e) - i) if e in EFFORT_ORDER else 99)


def runnable(cfg, model):
    """A Claude or Antigravity model can't run without its CLI (uninstalled since it was chosen, or settings
    copied from another machine): use the Codex default instead of failing every request of that role."""
    b = backend(model)
    if b == "claude" and not claude_installed(cfg):
        return cfg["model"] if backend(cfg["model"]) == "codex" else FALLBACK[0]["slug"]
    if b == "agy" and not agy_installed(cfg):
        return cfg["model"] if backend(cfg["model"]) == "codex" else FALLBACK[0]["slug"]
    return model


def _effort(cfg, role, own, os3_effort):
    """The effort a call runs at. The app's own setting decides. OS3 sends a reasoning effort with every
    request, whether or not you ever touched a slider there ("default" lets OS3 pick, usually low or
    none), and a Local model often has no effort slider at all: following it silently overrode what was
    set in the app. With `os3_effort` on, OS3's value wins for chat and workers again (never for
    background calls: those run often and OS3 has no setting for them)."""
    if cfg.get("os3_effort") and role != "background":
        return os3_effort or own or cfg["effort"]
    return own or os3_effort or cfg["effort"]


def pick(cfg, role, requested, os3_effort=None, images=False):
    """-> model string for the runners ("<slug>-<effort>"). The model comes from the role (or, with
    routing off, from the model id OS3 sends); the effort from the app's settings (see _effort)."""
    if requested == ROUTER_MODEL:  # the neutral id: no model of its own
        requested = None
    alias = (cfg.get("model_aliases") or {}).get(requested) if requested else None
    if isinstance(alias, dict):  # an agent's own id (e.g. os3-router-flux): its roles below, no model of its own
        requested = None
    if not cfg.get("role_routing", True):
        model = runnable(cfg, requested or cfg["model"])
        if codex_split(model)[1] is None:
            effort = os3_effort if cfg.get("os3_effort") else None
            return f"{model}-{fit_effort(model, effort)}" if effort else model
        return model
    r = (cfg.get("roles") or {}).get(role) or {}
    if isinstance(alias, dict) and isinstance(alias.get(role), dict) and alias[role].get("model"):
        r = alias[role]  # only the roles the alias names; the others keep the global role settings
    model = r.get("model") or requested or cfg["model"]
    if images and role == "background":  # e.g. OS3's image check (name 4 colour bands): the small model
        model = ((cfg.get("roles") or {}).get("worker") or {}).get("model") or model  # misread it, then OS3 asked for another provider
    model = runnable(cfg, model)
    return f"{model}-{fit_effort(model, _effort(cfg, role, r.get('effort'), os3_effort))}"


def pick_fallback(cfg, role, os3_effort=None):
    """The model this role switches to while its subscription is at its usage limit, or None."""
    f = (cfg.get("fallback") or {}).get(role) or {}
    if not f.get("model") or runnable(cfg, f["model"]) != f["model"]:
        return None
    return f"{f['model']}-{fit_effort(f['model'], _effort(cfg, role, f.get('effort'), os3_effort))}"


def codex_split(model):
    from .codex_runner import split_model
    return split_model(model, None)


def backend(model):
    """"agy" for Gemini/Antigravity models, "claude" for Claude Code models, else "codex"."""
    m = (model or "").lower()
    if m.startswith(("gemini-", "agy-")):
        return "agy"
    return "claude" if m.startswith("claude") or m.split("-")[0] in ("sonnet", "opus", "haiku", "fable") else "codex"


# -- the models on offer: this Codex account's list, plus Claude if Claude Code is installed --

FALLBACK = [
    {"slug": "gpt-6-luna", "name": "GPT-6-Luna", "description": "Fast and affordable model for easier tasks.",
     "efforts": ["low", "medium", "high", "xhigh", "max"], "default_effort": "medium", "backend": "codex", "context": 272000},
    {"slug": "gpt-6-sol", "name": "GPT-6-Sol", "description": "Workhorse model for coding and everyday work.",
     "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"], "default_effort": "medium", "backend": "codex", "context": 272000},
]


def available_models(home=None):
    """The Codex models plus Claude (when Claude Code is installed) and Antigravity (when agy is installed)."""
    return ((codex_models(home) if home else all_codex_models())
            + (CLAUDE if claude_installed() else [])
            + (AGY if agy_installed() else []))


def account_models(home):
    """One account's model list, or None when it has none yet: Codex's own cache (refreshed by every codex run of
    that account, so new models show up by themselves), else the one the router asked Codex for."""
    for name, raw in (("models_cache.json", True), ("os3-models.json", False)):
        try:
            with open(os.path.join(home, name)) as f:
                ms = json.load(f).get("models") or []
        except (OSError, ValueError):
            continue
        if raw:
            ms = [{"slug": m["slug"], "name": m.get("display_name") or m["slug"], "description": m.get("description") or "",
                   "efforts": [e["effort"] for e in m.get("supported_reasoning_levels") or []] or ["medium"],
                   "default_effort": m.get("default_reasoning_level") or "medium", "backend": "codex",
                   **({"context": m["context_window"]} if isinstance(m.get("context_window"), int) else {})}
                  for m in ms if m.get("slug") and m.get("visibility", "list") == "list"]
        if ms:
            return ms
    return None


def codex_models(home=None):
    """One account's models (default: the main one), the built-in list when it has none yet."""
    return account_models(home or os.path.expanduser(os.environ.get("CODEX_HOME", "~/.codex"))) or FALLBACK


def all_codex_models():
    """Every Codex account's models together. A model that only some accounts have carries "only": those accounts
    (shown in the model selector, and used to send a request to an account that can serve it)."""
    from . import accounts
    seen, known = {}, 0
    for a in accounts.all_accounts():
        ms = account_models(accounts.home(a))
        if ms is None:
            continue
        known += 1
        for m in ms:
            e = seen.setdefault(m["slug"], dict(m, efforts=list(m["efforts"]), accounts=[]))
            e["accounts"].append(a)
            e["efforts"] += [x for x in m["efforts"] if x not in e["efforts"]]
    if not seen:
        return FALLBACK
    for e in seen.values():
        e["efforts"].sort(key=lambda x: EFFORT_ORDER.index(x) if x in EFFORT_ORDER else 99)
        if known > 1 and len(e["accounts"]) < known:  # only when every account's list is known
            e["only"] = e["accounts"]
        del e["accounts"]
    return list(seen.values())


# where Claude Code's installers put the CLI: the service's PATH usually lacks these (~/.local/bin above
# all, the native installer's default), so a Claude Code installed after the router went unnoticed
CLAUDE_DIRS = ("~/.local/bin", "~/.claude/local", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin",
               "~/.bun/bin", "~/AppData/Roaming/npm", "~/AppData/Local/Programs/claude")


# Claude Code also travels inside other programs, with no `claude` command on PATH: the Claude desktop app
# (its Code tab) and the editor extension. Same program, same login; the newest copy wins.
CLAUDE_BUNDLED = ("~/Library/Application Support/Claude/claude-code/*/claude.app/Contents/MacOS/claude",
                  "~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude*",
                  "~/.vscode-insiders/extensions/anthropic.claude-code-*/resources/native-binary/claude*",
                  "~/.cursor/extensions/anthropic.claude-code-*/resources/native-binary/claude*",
                  "~/.windsurf/extensions/anthropic.claude-code-*/resources/native-binary/claude*")


def _bundled_claude():
    hits = [os.path.normpath(f) for pat in CLAUDE_BUNDLED for f in glob.glob(os.path.expanduser(pat)) if os.path.isfile(f)]  # (normpath: Windows mixes / and \\)
    return max(hits, key=os.path.getmtime) if hits else None


_shell = [0, None]  # [when asked, answer]


def _from_login_shell():
    """Last resort: ask the user's own shell where claude is. nvm/fnm/volta/asdf installs and aliases exist
    only in its startup files, never in the service's PATH. Misses are cached 5 min (it starts a shell)."""
    if sys.platform == "win32":
        return None
    if _shell[1] and os.path.isfile(_shell[1]):
        return _shell[1]
    if time.time() - _shell[0] < 300:  # a miss is re-checked rarely: it starts a shell
        return None
    found = None
    try:
        out = subprocess.run([os.environ.get("SHELL") or "/bin/zsh", "-ilc", "command -v claude"], capture_output=True,
                             text=True, timeout=8, stdin=subprocess.DEVNULL).stdout
        found = next((p for p in re.findall(r"/[^\s'\"=]+", out) if os.path.isfile(p)), None)
    except (OSError, subprocess.SubprocessError):
        pass
    _shell[:] = [time.time(), found]
    return found


def claude_path(cfg=None):
    """Claude Code's CLI: the saved path, else PATH, else its usual install folders. None = not installed."""
    if cfg is None:
        from . import config
        cfg = config.load()
    p = cfg.get("claude_bin")
    if p and os.path.exists(p):
        return p
    p = shutil.which("claude")
    if p:
        return p
    for d in CLAUDE_DIRS:
        for name in ("claude", "claude.exe", "claude.cmd"):
            f = os.path.normpath(os.path.join(os.path.expanduser(d), name))
            if os.path.isfile(f):
                return f
    p = _bundled_claude() or _from_login_shell()
    if p:
        return p
    return cfg.get("claude_bin") or None  # set but missing right now (e.g. a drive not mounted): keep it


def claude_installed(cfg=None):
    return bool(claude_path(cfg))


def claude_home(cfg=None):
    """The folder of the Claude Code profile the router uses: its login, settings and sessions. People with two
    Claude accounts keep one folder per account (CLAUDE_CONFIG_DIR): `claude_config_dir` picks which one the
    router runs on. Empty = Claude Code's own default (the service's CLAUDE_CONFIG_DIR, else ~/.claude)."""
    if cfg is None:
        from . import config
        cfg = config.load()
    return os.path.expanduser(cfg.get("claude_config_dir") or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")


def claude_homes(cfg=None):
    """Every Claude Code profile folder on this computer the router knows how to find: the default one, the
    chosen one, and siblings named ~/.claude* that hold a Claude Code config (how a second account is usually
    set up). Only folder names: who is signed in is asked from Claude Code itself (`claude auth status`)."""
    default = os.path.expanduser("~/.claude")
    found = [default, claude_home(cfg)]
    found += sorted(os.path.dirname(f) for f in glob.glob(os.path.expanduser("~/.claude*/.claude.json")))
    out = []
    for d in found:
        d = os.path.normpath(d)
        if d not in out and (os.path.isdir(d) or d == os.path.normpath(default)):
            out.append(d)
    return out


_E = ["low", "medium", "high", "xhigh", "max"]
# What Claude Code 2.1 runs (checked against the CLI: every id below is accepted by `claude --model`).
# context = the model's context window as Claude Code reports it.
CLAUDE = [
    {"slug": "claude-sonnet-5-6", "name": "Claude Sonnet 5.6", "description": "Claude Code · requires version 2.1.354 or later.",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-opus-5-6", "name": "Claude Opus 5.6", "description": "Claude Code · requires version 2.1.354 or later.",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5", "description": "Claude Code · fast and capable; the best balance.",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-haiku-5-5", "name": "Claude Haiku 5.5", "description": "Claude Code · fastest and lightest.",
     "efforts": _E, "default_effort": "low", "backend": "claude", "context": 1000000},
    {"slug": "claude-opus-5-5", "name": "Claude Opus 5.5", "description": "Claude Code · very capable; uses more of your limits.",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-fable-5-2", "name": "Claude Fable 5.2", "description": "Claude Code · the most capable; uses the most of your limits (not in every plan).",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-fable-5-1", "name": "Claude Fable 5.1", "description": "Claude Code · the previous Fable.",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-sonnet-5", "name": "Claude Sonnet 5", "description": "Claude Code · the previous Sonnet.",
     "efforts": _E, "default_effort": "medium", "backend": "claude", "context": 1000000},
    {"slug": "claude-haiku-4-5", "name": "Claude Haiku 4.5", "description": "Claude Code · the previous Haiku.",
     "efforts": ["low", "medium", "high"], "default_effort": "low", "backend": "claude", "context": 200000},
]


AGY_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.gemini/antigravity-cli/bin")


def agy_path(cfg=None):
    """Antigravity CLI (`agy`): saved path, else PATH, else usual install folders. None = not installed."""
    if cfg is None:
        from . import config
        cfg = config.load()
    p = cfg.get("agy_bin")
    if p and os.path.exists(p):
        return p
    p = shutil.which("agy")
    if p:
        return p
    for d in AGY_DIRS:
        for name in ("agy", "agy.exe"):
            f = os.path.normpath(os.path.join(os.path.expanduser(d), name))
            if os.path.isfile(f):
                return f
    return cfg.get("agy_bin") or None


def agy_installed(cfg=None):
    return bool(agy_path(cfg))


def agy_home():
    return os.path.expanduser("~/.gemini/antigravity-cli")


AGY = [
    {"slug": "gemini-helium", "name": "Gemini Helium", "description": "Google Antigravity · fast, high-efficiency Gemini model.",
     "efforts": ["low", "medium", "high", "xhigh"], "default_effort": "high", "backend": "agy", "context": 1000000},
    {"slug": "gemini-4-neon", "name": "Gemini Neon", "description": "Google Antigravity · flagship Gemini reasoning model (Pro/Ultra).",
     "efforts": ["low", "medium", "high", "xhigh"], "default_effort": "high", "backend": "agy", "context": 1000000},
    {"slug": "gemini-4-carbon", "name": "Gemini Carbon", "description": "Google Antigravity · frontier Gemini model (Pro/Ultra).",
     "efforts": ["low", "medium", "high"], "default_effort": "medium", "backend": "agy", "context": 1000000},
    {"slug": "gemini-4-hydrogen", "name": "Gemini Hydrogen", "description": "Google Antigravity · lightweight Gemini model.",
     "efforts": ["low", "medium", "high", "xhigh"], "default_effort": "high", "backend": "agy", "context": 1000000},
    {"slug": "agy-claude-opus-5-5", "name": "Claude Opus 5.5 (Antigravity)", "description": "Google Antigravity · Claude Opus 5.5 on your Google plan.",
     "efforts": ["low", "medium", "high"], "default_effort": "medium", "backend": "agy", "context": 1000000},
    {"slug": "agy-claude-sonnet-5-5", "name": "Claude Sonnet 5.5 (Antigravity)", "description": "Google Antigravity · Claude Sonnet 5.5 on your Google plan.",
     "efforts": ["low", "medium", "high"], "default_effort": "medium", "backend": "agy", "context": 1000000},
]


def context_window(cfg, model=None):
    """The context window to tell OS3 for a model id. With per-role models on, the id OS3 uses doesn't decide
    which model answers, so every id gets the smallest window among the models the roles (and their fallbacks)
    really use: OS3 must never plan for more room than the model that ends up serving the call has. Never more
    than `max_context`: today's models take up to a million tokens, and OS3 uses the room it is told about."""
    sizes = {m["slug"]: m["context"] for m in all_codex_models() + CLAUDE + AGY if m.get("context")}
    if cfg.get("role_routing", True):
        used = [(r or {}).get("model") for r in list((cfg.get("roles") or {}).values()) + list((cfg.get("fallback") or {}).values())]
        used += [r.get("model") for a in (cfg.get("model_aliases") or {}).values() if isinstance(a, dict)
                 for r in a.values() if isinstance(r, dict)]
        known = [sizes[m] for m in used if m in sizes]
        size = min(known) if known else None
    else:
        size = sizes.get(cfg["model"] if model in (None, ROUTER_MODEL) else model)
    cap = cfg.get("max_context") or 0
    return min(size, cap) if size and cap > 0 else size
