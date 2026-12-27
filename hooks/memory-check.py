#!/usr/bin/env python3
"""
Stop and PreToolUse hook: a last look at an answer, or at a message about to be
sent, for a price or an address that is not in use any more. See src/expired.py.
It speaks once: the second time round the answer goes out as it is, because a
memory can be wrong too. Any error is swallowed.
"""

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")
READS = re.compile(r"(?i)(?:\w+_)?(?:read|get|list|search|fetch|find|delete|resolve)_")
SENDS = re.compile(r"(?i)send|draft|reply|post|publish|comment")


def strings(x):
    """Every text inside a tool's input, however deep."""
    if isinstance(x, str):
        return [x]
    return [s for v in (x.values() if isinstance(x, dict) else x if isinstance(x, list) else []) for s in strings(v)]


def last_answer(path, tail=400_000):
    """The answer just given, for a version that does not hand it over."""
    import said
    try:
        turns = said.turns_in(path, max(0, os.path.getsize(path) - tail))
    except (OSError, TypeError):
        return ""
    return turns[-1].text if turns and turns[-1].who == said.ASSISTANT else ""


def main():
    headless = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk") and not os.environ.get("QUIPU_HEADLESS")
    if os.environ.get("QUIPU_CHILD") or headless:
        return
    sys.path.insert(0, SRC)
    import hosts
    payload = hosts.read_event()
    if payload.get("host") != "claude" or payload.get("agent_id") or payload.get("stop_hook_active"):
        return
    hosts.project_dir(payload)
    event = payload.get("hook_event_name") or "Stop"
    if event == "PreToolUse":
        tool = payload.get("tool_name") or ""
        if not tool.startswith("mcp__") or not SENDS.search(tool.split("__")[-1]) or READS.match(tool.split("__")[-1]):
            return
        text = "\n".join(strings(payload.get("tool_input")))
    else:
        text = payload.get("last_assistant_message") or last_answer(payload.get("transcript_path"))
    import expired
    found = expired.check(text)
    if not found:
        return
    import memlib
    mark = os.path.join(memlib.STATE_ROOT, "sessions", "checked-%s" % re.sub(r"[^\w-]", "", str(payload.get("session_id")))[:60])
    one = lambda f: memlib.hashlib.sha1(json.dumps(f[1:3]).encode("utf-8")).hexdigest()[:16]
    try:
        with open(mark, encoding="utf-8") as fh:
            told = set(fh.read().split())
    except OSError:
        told = set()
    found = [f for f in found if one(f) not in told]     # each value is mentioned once per session
    if not found:
        return
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    with open(mark, "a", encoding="utf-8") as fh:
        fh.write("".join(one(f) + "\n" for f in found))
    why = ("Memory check: this text uses a value that ended.\n%s\nCheck the live source, then correct it if it is "
           "wrong. If it is right as written, go on as before." % memlib.inert(expired.report(found)))
    if event == "PreToolUse":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                                 "permissionDecisionReason": why}}))
    else:
        print(json.dumps({"decision": "block", "reason": why}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
