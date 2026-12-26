"""rabbit OS3 specifics on this machine: the rabbit-agent's status, logs and restart.

The agent comes in two forms, and both keep their files in ~/.rabbit-agent:
  legacy      rabbit's install command: a scheduler job runs ~/.rabbit-agent/install.sh, which starts the agent
  app-owned   the rabbit OS3 desktop app runs the agent itself, as its own background service (it leaves
              ~/.rabbit-agent/legacy-migrated.json behind when it takes over an install-command agent)"""
import calendar, glob, json, os, platform, subprocess, time
from datetime import datetime

from .platform_util import WINDOWS, no_window_kwargs, pid_alive, terminate

AGENT_DIR = os.path.expanduser("~/.rabbit-agent")
STATUS = os.path.join(AGENT_DIR, "runtime", "rabbit-agent.status.json")
LOG = os.path.join(AGENT_DIR, "logs", "agent.log")
MAC_JOB = "com.rabbit.rabbit-agent"
APP_MARKER = os.path.join(AGENT_DIR, "legacy-migrated.json")
APP_MAC_JOB = "tech.rabbit.os3.agent"
APP_LINUX_UNIT = "rabbit-os3-agent.service"
APP_WIN_RUN = "rabbit OS3"  # the value under HKCU\...\Run that starts the app's agent at logon
WIN_RUN_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"


def installed():
    return os.path.isdir(AGENT_DIR)


def app_owned():
    """Does the rabbit OS3 desktop app run the agent (instead of rabbit's install command)?"""
    return os.path.exists(APP_MARKER)


def _status_file():
    """The agent's status file. The desktop app's agent may write it under another name: like the app
    itself, take the newest *.status.json when the usual one isn't there."""
    if os.path.exists(STATUS):
        return STATUS
    others = [f for f in glob.glob(os.path.join(os.path.dirname(STATUS), "*.status.json")) if os.path.isfile(f)]
    return max(others, key=os.path.getmtime) if others else STATUS


def status():
    """{'status': 'connected', 'pid': .., 'version': .., 'nodeId': .., 'running': ..} or {} if unknown.
    'needs_relink': the agent says this computer is no longer linked to the OS3 account."""
    try:
        with open(_status_file()) as f:
            s = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(s, dict):
        return {}
    pid = s.get("pid")
    s["running"] = pid_alive(pid)
    err = s.get("error") if isinstance(s.get("error"), dict) else {}
    if err.get("code") == "NEEDS_RELINK":
        s["needs_relink"] = True
    return s


def node_id():
    """This computer's device id in OS3 (it changes when the agent is registered again), or None."""
    n = status().get("nodeId")
    if not n:
        try:
            with open(os.path.join(AGENT_DIR, "connection.json")) as f:
                n = json.load(f).get("nodeId")
        except (OSError, ValueError, AttributeError):
            n = None
    return n if isinstance(n, str) and n else None


def status_age():
    """Seconds in this status. Rabbit also rewrites the file during heartbeats."""
    path = _status_file()
    try:
        changed = os.path.getmtime(path)
    except OSError:
        return 0
    try:
        with open(path) as f:
            updated = json.load(f).get("updatedAt")
        if isinstance(updated, str):
            stamp = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                changed = stamp.timestamp()
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        pass  # older or unreadable status files retain the mtime fallback
    return max(0, time.time() - changed)


def _tail(path, max_bytes):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - max_bytes))
            return f.read().decode(errors="ignore").splitlines()
    except OSError:
        return []


def log_tail(since_ts=0, max_bytes=300_000, components=None):
    """Parsed agent log entries newer than since_ts (unix seconds). Reads the rotated
    agent.1.log too when the current file starts after since_ts."""
    lines = _tail(LOG, max_bytes)
    first = next((_ts(json.loads(x).get("timestamp", "")) for x in lines[1:2] if x.startswith("{")), 0)
    if since_ts and first > since_ts:
        lines = _tail(LOG.replace("agent.log", "agent.1.log"), max_bytes) + lines
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        ts = _ts(e.get("timestamp", ""))
        if ts < since_ts or (components and e.get("component") not in components):
            continue
        e["ts"] = ts
        out.append(e)
    return out


def _ts(iso):
    """agent.log timestamps are UTC ('2026-09-23T18:09:23.000Z')."""
    try:
        return calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return 0


def _run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def _said(r):
    return (r.stderr or r.stdout or "").strip()[-300:]


def _win_app_agent():
    """Windows, app-owned: the command the desktop app registered to start its agent at logon
    ('"C:\\...\\rabbit OS3.exe" run --app-owned'), or None."""
    r = _run(["reg", "query", WIN_RUN_KEY, "/v", APP_WIN_RUN])
    for line in (r.stdout or "").splitlines():
        if "REG_SZ" in line:
            return line.split("REG_SZ", 1)[1].strip() or None
    return None


def _restart_app_owned(pid):
    """The desktop app's agent: its own background service restarts it. -> error text, or None when asked."""
    if platform.system() == "Darwin":
        # -k: stop the running one first; the service keeps the app's identity, so macOS keeps its permissions
        r = _run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{APP_MAC_JOB}"])
        return None if r.returncode == 0 else f"launchctl kickstart failed: {_said(r)}"
    if WINDOWS:
        cmd = _win_app_agent()
        if not cmd:
            return "the rabbit OS3 app's agent isn't registered to start on this PC: open the rabbit OS3 app"
        if pid_alive(pid):
            terminate(pid)
        try:  # the same command Windows runs at logon
            subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200)  # detached, in its own process group
        except OSError as e:
            return f"could not start the rabbit OS3 app's agent: {e}"
        return None
    r = _run(["systemctl", "--user", "restart", APP_LINUX_UNIT])
    return None if r.returncode == 0 else f"systemctl restart failed: {_said(r)}"


def _restart_legacy(pid):
    """rabbit's install command set up a scheduler job that (re)starts the agent. -> error text, or None."""
    if pid_alive(pid):
        terminate(pid)
        for _ in range(30):
            if not pid_alive(pid):
                break
            time.sleep(1)
    if platform.system() == "Darwin":
        r = _run(["launchctl", "kickstart", f"gui/{os.getuid()}/{MAC_JOB}"])
        return None if r.returncode == 0 else f"launchctl kickstart failed: {_said(r)}"
    if WINDOWS:  # best effort: rabbit's Windows scheduler task, else its installer
        r = _run(["schtasks", "/Run", "/TN", "rabbit-agent"])
        ps1 = os.path.join(AGENT_DIR, "install.ps1")
        if r.returncode != 0 and os.path.exists(ps1):
            r = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1], timeout=300)
        return None if r.returncode == 0 else "could not restart the rabbit-agent on Windows: " + _said(r)[-200:]
    # Linux: rabbit's installer (run by its cron job) (re)starts the agent
    r = _run(["bash", os.path.join(AGENT_DIR, "install.sh")], timeout=300)
    return None if r.returncode == 0 else f"install.sh failed: {_said(r)}"


def restart_agent():
    """Restart the rabbit-agent through whatever starts it (the desktop app's service, or rabbit's own
    scheduler job), so it keeps its identity and, on macOS, its Accessibility/Screen Recording grants
    (a process started by us or over SSH would lose them). Returns (ok, message)."""
    s = status()
    if not installed():
        return False, "rabbit-agent not installed"
    if s.get("needs_relink"):
        return False, ("this computer is no longer linked to your OS3 account: open the rabbit OS3 app and sign in, "
                       "or register it again in OS3 (settings → devices → rabbit agents)")
    ways = [_restart_app_owned, _restart_legacy] if app_owned() else [_restart_legacy]
    problem = None
    for way in ways:  # an app-owned agent whose service is gone (app removed) may still have the old job
        problem = way(s.get("pid"))
        if problem is None:
            break
    if problem:
        return False, problem
    for _ in range(120):  # a slow reconnect (Windows, after sleep) took more than 60 s and then succeeded
        n = status()
        if n.get("running") and n.get("pid") != s.get("pid") and n.get("status") == "connected":
            return True, f"rabbit-agent restarted (pid {n['pid']})"
        time.sleep(1)
    return False, "rabbit-agent did not come back as connected within 120s"
