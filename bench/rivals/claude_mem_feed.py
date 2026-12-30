"""Plays one finished conversation to claude-mem through its own Claude Code hooks, in order."""
import json, os, subprocess, sys
def feed(transcript, sid, cwd, home, box=os.path.expanduser("~/.cache/qb/dl/cmem/bin/claude-mem")):
    env = dict(os.environ, CM_HOME=str(home), CM_LOGS=os.path.dirname(str(transcript)))
    base = dict(session_id=sid, transcript_path=str(transcript), cwd=str(cwd), permission_mode="acceptEdits")
    def hook(event, name, **more):
        r = subprocess.run([box, "hook", "claude-code", event], input=json.dumps(dict(base, hook_event_name=name, **more)), env=env, cwd=home, capture_output=True, text=True, timeout=120)
        if r.returncode or "rror" in r.stderr: print(event, r.returncode, r.stderr[-300:], file=sys.stderr)
        return r.stdout
    hook("context", "SessionStart", source="startup"); last, open_, tools = "", False, {}
    def stop():
        if open_: hook("summarize", "Stop", stop_hook_active=False, last_assistant_message=last)
    for e in map(json.loads, open(transcript)):
        m = e.get("message") or {}; c = m.get("content")
        if e.get("isMeta") or e.get("type") not in ("user", "assistant"): continue
        if isinstance(c, str): c = [{"type": "text", "text": c}]
        for b in c or []:
            if e["type"] == "user" and b.get("type") == "text":
                stop(); hook("session-init", "UserPromptSubmit", prompt=b["text"]); open_, last = True, ""
            elif b.get("type") == "text": last = b["text"]
            elif b.get("type") == "tool_use": tools[b["id"]] = b
            elif b.get("type") == "tool_result" and b["tool_use_id"] in tools:
                u = tools[b["tool_use_id"]]; hook("observation", "PostToolUse", tool_name=u["name"], tool_input=u["input"], tool_response=b.get("content"), tool_use_id=u["id"])
    stop(); hook("session-end", "SessionEnd", reason="other")
if __name__ == "__main__": feed(*sys.argv[1:5])
