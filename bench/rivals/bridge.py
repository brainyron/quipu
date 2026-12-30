#!/usr/bin/env python3
"""A model server on this Mac only, in the OpenAI format. Every question goes to `claude -p`, so a
tool under test gets the model it asks for by default (Haiku) and never sees a login or a key."""
import json, os, re, subprocess, tempfile, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOM, LOG = threading.Semaphore(4), open(os.path.expanduser("~/.cache/qb/dl/bridge/log.jsonl"), "a")
CWD = tempfile.mkdtemp()
def text(c):
    return c if isinstance(c, str) else "\n".join(p.get("text", "") for p in c or [] if isinstance(p, dict))
def ask(b):
    system = "\n\n".join(text(m["content"]) for m in b["messages"] if m["role"] in ("system", "developer"))
    rest = [m for m in b["messages"] if m["role"] not in ("system", "developer")]
    said = text(rest[-1]["content"]) if len(rest) == 1 else "\n\n".join(
        "<%s>\n%s\n</%s>" % (m["role"], text(m.get("content")), m["role"]) for m in rest) + "\n\nWrite the next assistant message, only its text."
    f = b.get("response_format") or {}
    if f.get("type") == "json_schema": system += "\n\nReply with one JSON object and nothing else. It has to match this schema:\n" + json.dumps(f["json_schema"].get("schema"))
    elif f.get("type") == "json_object": system += "\n\nReply with one JSON object and nothing else."
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "QUIPU"))}
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    with ROOM:
        r = subprocess.run(["claude", "-p", "--model", "haiku", "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
                            "--output-format", "json", "--system-prompt", system or "You are a helpful assistant."], input=said, capture_output=True, text=True, timeout=280, cwd=CWD, env=env)
    o = json.loads(r.stdout); o = o[-1] if isinstance(o, list) else o
    if o.get("is_error"): raise RuntimeError(str(o.get("result"))[:200])
    t = o["result"]
    if f: t = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", t)
    LOG.write(json.dumps(dict(at=time.time(), chars=len(system) + len(said), out=len(t), cost=o.get("total_cost_usd"), start=said[:160])) + "\n"); LOG.flush()
    return t
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, kind="application/json"):
        self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self): self.send(200, json.dumps({"object": "list", "data": [{"id": "haiku", "object": "model"}]}).encode())
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        try: t = ask(b)
        except Exception as e: return self.send(503, json.dumps({"error": {"message": str(e)[:300]}}).encode())
        base = {"id": "c-" + uuid.uuid4().hex, "created": int(time.time()), "model": b.get("model", "haiku")}
        if b.get("stream"):
            d = [dict(base, object="chat.completion.chunk", choices=[{"index": 0, "delta": {"role": "assistant", "content": t}, "finish_reason": None}]),
                 dict(base, object="chat.completion.chunk", choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])]
            return self.send(200, ("".join("data: %s\n\n" % json.dumps(x) for x in d) + "data: [DONE]\n\n").encode(), "text/event-stream")
        self.send(200, json.dumps(dict(base, object="chat.completion", choices=[{"index": 0, "message": {"role": "assistant", "content": t}, "finish_reason": "stop"}],
                                       usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})).encode())
ThreadingHTTPServer(("127.0.0.1", 8791), H).serve_forever()
