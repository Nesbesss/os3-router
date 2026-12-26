"""One persistent codex session per OS3 task, so the model keeps its own reasoning across
turns instead of re-reading a flattened transcript from scratch. A task is keyed by its
first two messages (system + task) and tool set; a turn resumes only if the request's
history starts with exactly the messages already sent. OS3 sometimes compacts history,
which breaks that and falls back to a fresh session. State is kept in SQLite so a worker
reload doesn't forget running tasks.
OS3 ends a chat request with a volatile user message (current time + state snapshot) that the
next request replaces; a trailing user message may therefore be dropped, and the thread
continues with the new one. Without that, every chat turn started fresh and nothing was cached."""
import difflib, glob, hashlib, json, os, threading

from . import store

TTL = 3 * 3600


def h(obj):
    return hashlib.sha1(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def key(messages, tools):
    names = sorted(t.get("function", t).get("name", "") for t in tools)
    return h([messages[:2], names])[:16]


_busy = set()
_lock = threading.Lock()
VIA = {}  # task -> "anchor" when the last plan() continued a conversation by finding our own last reply


def _text(content):
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content.strip() if isinstance(content, str) else ""


def anchor_of(reply):
    """How to find our own last reply in OS3's next request: the ids of the tool calls we made (random, so unique
    everywhere), or, for a plain answer, a hash of its text."""
    if not isinstance(reply, dict):
        return None
    ids = [c.get("id") for c in reply.get("tool_calls") or [] if c.get("id")]
    if ids:
        return {"ids": ids}
    text = _text(reply.get("content"))
    return {"text": h(text)} if text else None


def os3_own(m):
    """An assistant message OS3 wrote itself, not a model: a tool call with an `os3_…` id and no words. OS3's workers
    end every request with one (and its "result", the current state of the user's computers) and replace it in
    the next request."""
    calls = m.get("tool_calls") or []
    return bool(calls) and all(str(c.get("id") or "").startswith("os3_") for c in calls) and not _text(m.get("content"))


def find_anchor(messages, anchor):
    """Index of the newest answer a model gave if it is our last reply, else None. Everything before it is what the
    session already holds, whatever OS3 has since done to those older messages (shortened a result, dropped an
    image, changed its context notes): the only thing that has to be true is that our own answer is still the
    newest one, followed by something new. Assistant messages OS3 wrote itself (see os3_own) don't count as
    answers: with them, no worker step ever found its session again, and every step sent the whole task anew."""
    if not anchor:
        return None
    for i in range(len(messages) - 1, 1, -1):  # 0 and 1 are the system prompt and the task: the key already covers them
        m = messages[i]
        if m.get("role") != "assistant" or os3_own(m):
            continue
        if "ids" in anchor:
            have = {c.get("id") for c in m.get("tool_calls") or []}
            ok = bool(have) and set(anchor["ids"]) <= have
        else:
            ok = h(_text(m.get("content"))) == anchor.get("text")
        return i if ok and i + 1 < len(messages) else None
    return None


def _note_miss(k, s, known, hashes, messages):
    """Why a follow-up could not continue its session: only sizes and roles, never content."""
    prior = [x.removeprefix("u:") for x in known]
    p = next((i for i, (a, b) in enumerate(zip(prior, hashes)) if a != b), min(len(prior), len(hashes)))
    store.event("session_miss", f"kept {len(prior)} messages, now {len(hashes)}; the same for the first {p}", task=k, source="sessions",
                data={"kept": len(prior), "now": len(hashes), "same_prefix": p, "had_anchor": bool(s.get("anchor")),
                      "role_at_change": messages[p].get("role") if p < len(messages) else None})


def plan(k, messages, tools=None):
    """(tracked, thread, new_messages). thread is None for a fresh start. A tracked task is
    marked busy and the caller must call done(); an untracked one (parallel retry of a busy
    task) runs standalone and must not touch the session. With `tools` (chat and worker steps), a conversation
    whose key changed is found again by our own last reply (see _rescue); NOTE then holds what changed."""
    hashes = [h(m) for m in messages]
    with _lock:
        if k in _busy:
            return False, None, None
        _busy.add(k)
    NOTE.pop(k, None), WHY.pop(k, None), VIA.pop(k, None)
    s = store.session_get(k)
    reason = None
    if s and s["thread"]:
        known = json.loads(s["hashes"])
        if len(hashes) > len(known) and hashes[:len(known)] == [x.removeprefix("u:") for x in known]:
            return True, s["thread"], messages[len(known):]
        if known and known[-1].startswith("u:") and len(hashes) >= len(known) and hashes[:len(known) - 1] == known[:-1]:
            return True, s["thread"], messages[len(known) - 1:]  # the old trailing user message was replaced
        a = find_anchor(messages, json.loads(s["anchor"]) if s.get("anchor") else None)
        if a is not None:  # OS3 changed something in the older messages, but our last reply is right where we left it
            VIA[k] = "anchor"
            return True, s["thread"], messages[a:]
        _note_miss(k, s, known, hashes, messages)
        reason = "history_rewritten"
    if not reason:
        reason = store.session_gone(k) or ("new_key" if _newest_answer(messages) is not None else "new_conversation")
    why_not = None
    if tools is not None:
        row, a, why_not = _rescue(k, messages, hashes)
        if row:
            meta, now = json.loads(row["meta"]), meta_of(messages, tools)
            note = changes(meta, row["sys"], messages, tools)
            VIA[k], MOVED[k] = "rekey", row["key"]
            if note:
                NOTE[k] = note
            WHY[k] = {"was": reason, "from": row["key"], "sys_changed": now["sys"] != meta.get("sys"),
                      "first_changed": _first_changed(meta, now), "tools_changed": now["tools"] != meta.get("tools"),
                      "note_chars": len(note or ""), "new_messages": len(messages) - a}
            return True, row["thread"], messages[a:]
    WHY[k] = {"reason": reason, "rescue": why_not}
    return True, None, None


NOTE = {}   # task -> what a continued session must be told about its changed instructions (see changes)
WHY = {}    # task -> why the last plan() started fresh, or where it continued from: sizes, hashes and names only
MOVED = {}  # task -> the key of the session this task continues; it moves to the task's own key in done()


def sys_text(messages):
    from .prompt import text_of
    return "\n\n".join(text_of(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))


def first_text(messages):
    from .prompt import text_of
    return text_of(messages[1].get("content")) if len(messages) > 1 else None


def meta_of(messages, tools):
    """What a session starts from, as hashes: the system message, the first message, each tool by name."""
    return {"sys": h(sys_text(messages)), "task": h(messages[1]) if len(messages) > 1 else None,
            "first": h(first_text(messages)),
            "tools": {t.get("function", t).get("name", ""): h(t.get("function", t)) for t in tools}}


def _first_changed(meta, now):
    """By its text: OS3 also changes fields around it that the model never sees. (A session recorded before the text
    was: by the whole message.)"""
    return now["first"] != meta["first"] if "first" in meta else now["task"] != meta.get("task")


def _has_image(m):
    c = m.get("content")
    return isinstance(c, list) and any(isinstance(p, dict) and p.get("type") not in (None, "text") for p in c)


SYS_CHANGED = ("The application's system message changed since your last reply. Lines marked \"- \" no longer apply; "
               "lines marked \"+ \" are new or replace them; every other line is unchanged:")
SYS_REPLACED = "The application's system message changed since your last reply. It now reads, in full, and replaces the earlier one:"
FIRST_CHANGED = "The conversation's first message changed since your last reply. It now reads:"
FIRST_LINES = ("The conversation's first message changed since your last reply. Lines marked \"- \" no longer apply; "
               "lines marked \"+ \" are new or replace them; every other line is unchanged:")
TOOLS_CHANGED = "The application's tool list changed since your last reply. New or changed tools:"
TOOLS_GONE = "These tools are no longer available: {names}."


def changes(meta, old_sys, messages, tools):
    """What a continued session must be told so that it works from the same instructions a fresh start would get:
    the changed lines of the system message (all of it when the change is large or the old text is unknown), a changed
    first message, new or changed tools and removed ones. Changed text is passed on word for word. None: no change."""
    from .prompt import tool_line
    out, now = [], meta_of(messages, tools)
    if now["sys"] != meta.get("sys"):
        out.append(_changed_text(old_sys, meta.get("sys"), sys_text(messages), SYS_CHANGED, SYS_REPLACED))
    if len(messages) > 1 and _first_changed(meta, now) and messages[1].get("role") not in ("system", "developer"):
        out.append(_changed_text(meta.get("first_text"), meta.get("first"), first_text(messages), FIRST_LINES,
                                 FIRST_CHANGED + f"\n[{messages[1].get('role', 'user')}]"))
    old_tools = meta.get("tools") or {}
    changed = [t for t in tools if old_tools.get(t.get("function", t).get("name", "")) != h(t.get("function", t))]
    gone = sorted(n for n in old_tools if n not in now["tools"])
    if changed:
        out.append(TOOLS_CHANGED + "\n" + "\n".join(tool_line(t) for t in changed))
    if gone:
        out.append(TOOLS_GONE.format(names=", ".join(gone)))
    return "\n\n".join(out) or None


def _changed_text(old, old_hash, new, lines_label, full_label):
    """A changed text as its changed lines when the old text is known and the change is small, else in full."""
    text = None
    if old is not None and h(old) == old_hash:
        a, b, diff = old.split("\n"), new.split("\n"), []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag != "equal":
                diff += ["- " + x for x in a[i1:i2]] + ["+ " + x for x in b[j1:j2]]
        text = "\n".join(diff)
    return lines_label + "\n" + text if text is not None and len(text) < len(new) // 2 else full_label + "\n" + new


def _newest_answer(messages):
    for i in range(len(messages) - 1, 1, -1):
        m = messages[i]
        if m.get("role") == "assistant" and not os3_own(m):
            return i
    return None


def _rescue(k, messages, hashes):
    """The session, kept under any key, whose last reply is our newest answer here -> (row, index, None), or
    (None, None, why not). OS3 rewrites a chat's system message between the user's turns (and sometimes its first
    message), and the key hashes both: the conversation is the same, its key is not. Proof that the new history
    follows from the session: our own last reply is the newest answer, with something new after it. Tool-call ids
    are random, so unique; a plain-text reply (two chats can get the same short answer) must also share an earlier
    message with the session."""
    a = _newest_answer(messages)
    if a is None or a + 1 >= len(messages):
        return None, None, "no_answer_to_follow"
    if _has_image(messages[1]):
        return None, None, "first_message_has_images"
    m, text, why = messages[a], None, "no_session_has_it"
    ids = {c.get("id") for c in m.get("tool_calls") or [] if c.get("id")}
    for row in store.sessions_anchored():
        if row["key"] == k or not row["thread"]:
            continue
        try:
            anchor = json.loads(row["anchor"]) or {}
        except ValueError:
            continue
        if "ids" in anchor:
            if not (ids and set(anchor["ids"]) <= ids):
                continue
        else:
            if text is None:
                text = h(_text(m.get("content")))
            if m.get("tool_calls") or anchor.get("text") != text:
                continue
            known = {x.removeprefix("u:") for x in json.loads(row["hashes"])}
            if not any(x in known for x in hashes[1:a]):
                why = "text_reply_without_shared_history"
                continue
        if not row["meta"]:
            why = "session_from_older_version"
            continue
        with _lock:
            if row["key"] in _busy:
                return None, None, "its_session_is_busy"
            _busy.add(row["key"])
        return row, a, None
    return None, None, why


def done(k, thread, messages, ok, reply=None, tools=None):
    with _lock:
        _busy.discard(k)
        old = MOVED.pop(k, None)
        if old:
            _busy.discard(old)
    if ok and thread:
        hashes = [h(m) for m in messages]
        if messages and messages[-1].get("role") == "user":
            hashes[-1] = "u:" + hashes[-1]
        store.session_put(k, thread, hashes, anchor_of(reply))
        if tools is not None:
            store.session_meta_put(k, dict(meta_of(messages, tools), first_text=first_text(messages)), sys_text(messages))
        if old and old != k:
            store.session_drop(old)  # the conversation goes on under its new key (its transcript stays)
    elif not ok:
        store.session_drop(k, why="dropped_after_failure")
        if old and old != k:
            store.session_drop(old, why="dropped_after_failure")


def rollout_files(thread):
    """A session's transcript files: codex rollouts, Claude Code session logs, or Antigravity conversation DBs."""
    from . import accounts, roles
    claude = roles.claude_home()
    agy = os.path.join(roles.agy_home(), "conversations", f"{thread}.db")
    return ([f for a in accounts.all_accounts() for f in
             glob.glob(os.path.join(accounts.home(a), "sessions", "**", f"rollout-*{thread}.jsonl"), recursive=True)]
            + glob.glob(os.path.join(claude, "projects", "*", f"{thread}.jsonl"))
            + ([agy] if os.path.isfile(agy) else []))


def is_claude(thread):
    """True when this thread is a Claude Code session."""
    from . import roles
    return bool(glob.glob(os.path.join(roles.claude_home(), "projects", "*", f"{thread}.jsonl")))


def is_agy(thread):
    """True when this thread is an Antigravity (`agy`) conversation."""
    from . import roles
    return os.path.isfile(os.path.join(roles.agy_home(), "conversations", f"{thread}.db"))


def thread_backend(thread):
    """Which backend owns `thread` on disk ("claude", "agy", "codex"), or None if unknown."""
    from . import accounts
    if is_claude(thread):
        return "claude"
    if is_agy(thread):
        return "agy"
    if accounts.owner(thread):
        return "codex"
    return None


def sweep():
    """Drop idle sessions and delete their rollout files (they hold every screenshot)."""
    for s in store.sessions_stale(TTL):
        with _lock:
            if s["key"] in _busy:
                continue
        store.session_drop(s["key"], why="swept_idle")
        for f in rollout_files(s["thread"] or "-"):
            try:
                os.unlink(f)
            except OSError:
                pass
