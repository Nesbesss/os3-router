#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    print("Signed in as test@example.com (Google OAuth).")
    sys.exit(0)

# Parse flags
model = None
conv = None
for i, a in enumerate(args):
    if a == "--model" and i + 1 < len(args):
        model = args[i + 1]
    elif a == "--conversation" and i + 1 < len(args):
        conv = args[i + 1]

line = sys.stdin.readline().strip()
msg = json.loads(line) if line else {}
content = (msg.get("message") or {}).get("content", "")

mode = os.environ.get("FAKE_AGY_MODE", "ok")
cid = conv or "agy-conv-1234"
conv_dir = os.environ.get("FAKE_AGY_CONV_DIR")
if conv_dir:
    os.makedirs(conv_dir, exist_ok=True)
    with open(os.path.join(conv_dir, f"{cid}.db"), "w") as f:
        f.write("db")

print(json.dumps({"event": "init", "conversation_id": cid, "init": {"model": model}}), flush=True)

if mode == "auth_err":
    print(json.dumps({"event": "result", "result": {"conversation_id": cid, "status": "ERROR", "error": "authentication required: run agy login"}}), flush=True)
    sys.exit(1)
if mode == "limit_err":
    print(json.dumps({"event": "result", "result": {"conversation_id": cid, "status": "ERROR", "error": "RESOURCE_EXHAUSTED: quota limit reached"}}), flush=True)
    sys.exit(1)
if mode == "plan_err":
    print(json.dumps({"event": "result", "result": {"conversation_id": cid, "status": "ERROR", "error": "invalid model selection: not eligible for your plan"}}), flush=True)
    sys.exit(1)

if mode == "tool_call":
    resp = json.dumps({"kind": "tool_call", "content": "", "calls": [{"tool": "shell", "arguments_json": json.dumps({"command": "echo hi"})}]})
elif mode == "check_img":
    # Verify image path mentioned in prompt actually exists on disk while agy runs
    exists = False
    for tok in content.split():
        if tok.endswith(".png") and os.path.isfile(tok):
            exists = True
    resp = json.dumps({"kind": "final", "content": f"img_exists={exists} model={model}", "calls": []})
else:
    resp = json.dumps({"kind": "final", "content": f"ok model={model} resume={conv}", "calls": []})

# Emit per-step usage smaller than cumulative result usage to verify parse_usage uses step_update
print(json.dumps({
    "event": "step_update",
    "step_update": {
        "conversation_id": cid, "step_index": 1, "state": "DONE", "step_type": "agent_response",
        "text_delta": resp,
        "usage": {"input_tokens": 200, "output_tokens": 50, "thinking_tokens": 30, "cache_read_tokens": 800, "total_tokens": 250},
    },
}), flush=True)
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": cid, "status": "SUCCESS", "response": resp,
        "usage": {"input_tokens": 9999, "output_tokens": 999, "thinking_tokens": 500, "cache_read_tokens": 8888, "total_tokens": 10998},
    },
}), flush=True)
