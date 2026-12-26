"""Settings live in ~/.codex-os3/config.json; env vars override (CODEX_OS3_<KEY>)."""
import ipaddress, json, os, secrets, threading

HOME = os.path.expanduser(os.environ.get("CODEX_OS3_HOME", "~/.codex-os3"))
PATH = os.path.join(HOME, "config.json")

DEFAULTS = {
    "port": 11435,            # 11434 is Ollama's
    "bind": "127.0.0.1",      # rabbit relays via the local rabbit-agent; set 0.0.0.0 for remote use
    "lan_bind": "",           # a second address to listen on as well (e.g. 0.0.0.0), only while allow_from is set: the
                              # loopback "bind" stays as it is, so OS3's tunnel and reloads keep working unchanged
    "allow_from": [],         # networks (CIDRs, e.g. 192.168.1.0/24) besides this machine that may connect; both ends
                              # of a connection must be inside them, so other interfaces (VPNs) stay closed. [] = any
    "api_key": "",
    "model": "gpt-6-luna",
    "models": ["gpt-6-luna", "gpt-6-sol", "gpt-6-astra"],  # extra ids for /v1/models; the rest comes from Codex
    "effort": "medium",
    "role_routing": True,     # pick the model per OS3 role instead of the one OS3 sends
    "os3_effort": False,      # True: the reasoning effort OS3 sends decides for chat and workers; False: the app's own setting
    "roles": {
        "chat": {"model": "gpt-6-luna", "effort": "medium"},
        "worker": {"model": "gpt-6-sol", "effort": "medium"},
        "background": {"model": "gpt-6-luna", "effort": "low"},
    },
    "codex_bin": "",          # absolute path to codex (services often lack the user's PATH)
    "claude_bin": "",         # same for Claude Code (only needed when a role uses a Claude model)
    "claude_config_dir": "",  # which Claude Code profile (account) to use, e.g. ~/.claude-work; empty = Claude Code's default
    "agy_bin": "",            # absolute path to agy (Antigravity CLI, only needed when a role uses a Gemini/Antigravity model)
    "max_codex": 8,           # model calls at once (chats, workers and background together), 1-100: each one is a
                              # Claude Code process of about 250 MB, or a thread in the one long-running Codex
    "min_free_mb": 600,       # memory that must stay free before a 4th, 5th… model process starts (0 = don't look):
                              # many chats at once otherwise push the computer into swapping, or get programs killed
    "max_images": 2,          # newest screenshots attached per turn
    "tools_in_system": True,  # Claude: the tool list goes to a new session's system prompt (cached across sessions)
    "max_context": 200000,    # the largest context window /v1/models tells OS3 about (0 = each model's own, up to 1M):
                              # OS3 fills what it is given, and a fuller prompt is slower and eats the limits faster
    "hang_idle_s": 90,        # no codex output/rollout growth for this long = hung upstream
    "hang_max_s": 600,
    "captures": False,        # store full request/response bodies (contain screenshots + secrets)
    "retention_days": 7,
    "jev_key": "",            # optional TypeSafe key: smarter watchdog
    "webhook": "",            # optional ntfy/Telegram-style URL for watchdog alerts
    "watchdog": True,
    "restart_agent": True,    # watchdog may restart a stuck rabbit-agent
    "auto_update": True,      # install new releases from GitHub (tested first, zero downtime)
    "no_sleep": False,       # opt in to preventing idle system sleep while the router runs
    "codex_images": True,     # workers create images with Codex's own image generation (no paid image provider)
    "engine": "auto",         # "appserver": one long-running codex (faster); "exec": one per request; auto = appserver except on Windows
    "stream_chat": True,      # appserver only (Mac/Linux, Codex): the main chat's answer goes to OS3 as it's written, not when done
    "compact_tokens": 0,      # prototype: codex summarizes a task's history above this many tokens (0 = its default)
    "fallback": {},           # role -> {model, effort} used while the role's subscription is at its limit
    "model_aliases": {},      # extra model id -> {role: {model, effort}}: an OS3 agent set to that id gets these
                              # models for the roles listed; every other role (and every other id) keeps "roles"
    "share_reports": None,    # anonymous problem reports to the developer: None = not asked yet
    "agents_url": "https://os3.rabbit.tech",  # the OS3 server whose agents (rabbits) the Agents page manages
    "agents_token": "",       # the OS3 sign-in token the Agents page acts with; empty = the page is off. Never shown.
    "agents_source": "os3",   # what the Agents page shows: "os3" (agents_url), "bridge" (the user's own OS3 tab,
                              # bridge.py) or "demo" (agents_demo_url, when set)
    "agents_allow_writes": False,  # changes to real OS3 agents; off again after every Connect
    "agents_demo_url": "",    # a fake OS3 with demo agents (previews only); empty = no "Use demo data"
    "agents_demo_token": "",
    "agents_bridge_origin": "https://os3.rabbit.tech",  # where Connect via browser runs (tests/previews: a fake OS3 on
                              # this computer; anything else falls back to https://os3.rabbit.tech)
}

_lock = threading.Lock()


def load():
    with _lock:
        cfg = dict(DEFAULTS)
        try:
            with open(PATH) as f:
                cfg.update(json.load(f))
        except (OSError, ValueError):
            pass
        for k, v in DEFAULTS.items():
            env = os.environ.get("CODEX_OS3_" + k.upper())
            if env is not None:
                cfg[k] = type(v)(json.loads(env)) if isinstance(v, (bool, list)) else type(v)(env)
        return cfg


def save(updates):
    """Merge updates into the file (only known keys) and return the new config."""
    with _lock:
        cur = {}
        try:
            with open(PATH) as f:
                cur = json.load(f)
        except (OSError, ValueError):
            pass
        cur.update({k: v for k, v in updates.items() if k in DEFAULTS})
        os.makedirs(HOME, exist_ok=True)
        tmp = PATH + ".tmp"
        # 0600 from the first byte: the file holds the API key and the OS3 sign-in token
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(cur, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, PATH)
    return load()


def ensure_key():
    cfg = load()
    if not cfg["api_key"]:
        cfg = save({"api_key": new_key()})
    return cfg


def allowed_addr(cfg, addr):
    """May an address take part in a connection? This machine's loopback always; otherwise only inside allow_from
    (empty: anything, the old behaviour)."""
    nets = cfg.get("allow_from") or []
    try:
        ip = ipaddress.ip_address(str(addr).split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or not nets:
        return True
    for n in nets:
        try:
            if ip in ipaddress.ip_network(str(n), strict=False):
                return True
        except ValueError:
            continue
    return False


def new_key():
    return "cx-" + secrets.token_hex(16)
