#!/usr/bin/env python3
"""Second stage: more tools learn from the very same conversations and get the same questions.
   second.py claude-mem 38900 [ids]   reads OUT/stores/<case>/transcripts, writes OUT/second/<tool>/<case>.json"""
import glob, json, os, re, shutil, subprocess, sys, time, uuid
from pathlib import Path
QB = Path.home() / ".cache/qb"; sys.path[:0] = [str(QB / "rbench/quipu/bench"), str(QB / "dl/cmem")]
os.environ.setdefault("BENCH_OUT", str(QB / "rivals"))
import memory_test as mt, coding_test as ct
from feed import feed
OUT, CM = ct.OUT, QB / "dl/cmem"
MODEL = "claude-sonnet-5-6"
def quiet(home, least=6, most=150):
    """Until the worker has written nothing to its log for a while."""
    t0 = time.time(); logs = lambda: sum(os.path.getsize(f) for f in glob.glob(str(home / ".claude-mem/logs/*.log")))
    seen, since = logs(), time.time()
    while time.time() - t0 < most:
        time.sleep(1); n = logs()
        if n != seen: seen, since = n, time.time()
        elif time.time() - since > least: return time.time() - t0
    return -1
def claude_mem(c, name, port):
    home = OUT / "cmem" / (name + "." + uuid.uuid4().hex[:4]); shutil.copytree(CM / "home0", home, symlinks=True)
    s = home / ".claude-mem/settings.json"; d = json.loads(s.read_text()); d["CLAUDE_MEM_WORKER_PORT"] = str(port); s.write_text(json.dumps(d))
    own = mt.project(OUT / "ask" / (name + ".claude-mem")); env = dict(ct.clean_env(), CM_HOME=str(home), CLAUDE_MEM_WORKER_PORT=str(port), PATH=str(CM / "bin") + os.pathsep + os.environ["PATH"])
    os.environ["CLAUDE_MEM_WORKER_PORT"] = str(port); box = str(CM / "bin/claude-mem")
    run = lambda *a: subprocess.run([box, *a], env=env, cwd=home, capture_output=True, text=True, timeout=90)
    run("start")
    try:
        waited = []
        for t in sorted(glob.glob(str(OUT / "stores" / name / "transcripts" / "s*.jsonl"))):
            sid = json.loads(next(l for l in open(t) if '"sessionId"' in l))["sessionId"]
            feed(t, sid, own / "work", home); waited.append(quiet(home, 8))
        env["CM_LOGS"] = str(mt.logs_of(own / "work"))
        cmd = [shutil.which("claude"), "-p", "--output-format", "stream-json", "--verbose", "--model", MODEL, "--permission-mode", "acceptEdits", "--setting-sources", "", "--strict-mcp-config",
               "--mcp-config", json.dumps({"mcpServers": {"mcp-search": {"command": str(CM / "bin/cm-mcp")}}}), "--plugin-dir", str(CM / "plug"),
               "--settings", json.dumps({"permissions": {"allow": ["mcp__mcp-search", "Skill"]}}), "--session-id", str(uuid.uuid4())]
        t0 = time.time(); r = subprocess.run(cmd, input=c["ask"], cwd=own / "work", env=dict(env, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1"), capture_output=True, text=True, timeout=300)
        ev = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]; end = ev[-1]
        if end.get("type") != "result" or end.get("is_error"): raise RuntimeError(str(end)[:300] + r.stderr[-200:])
        used = [b["name"] for e in ev if e["type"] == "assistant" for b in e["message"]["content"] if b["type"] == "tool_use"]
        return dict(said=end["result"], cost=round(end.get("total_cost_usd") or 0, 4), seconds=round(time.time() - t0), waited=waited, used=used, home=str(home))
    finally:
        run("stop")
HS, API = QB / "dl/hind", "http://127.0.0.1:38951"
def hs_busy(bank):
    import urllib.request
    try: d = json.load(urllib.request.urlopen("%s/v1/default/banks/%s/stats" % (API, bank), timeout=20))
    except Exception as e: return "no stats: %s" % e
    return {k: v for k, v in d.items() if isinstance(v, (int, float))}
def hindsight(c, name, port):
    """One server for all, one memory bank per case. Its own three hooks; the prompt hook gets 60 s instead of 15 because the model answers through the Claude program."""
    bank = "t-" + name.replace(".", "-") + "-" + uuid.uuid4().hex[:4]; home = OUT / "hind" / bank; home.mkdir(parents=True)
    cfg = home / "coding-agent.json"; cfg.write_text(json.dumps(dict(serverMode="self-hosted", apiUrl=API, bankId=bank, autoUpdate=False, codebaseSurvey=False, reflectTimeoutMs=60000)))
    own = mt.project(OUT / "ask" / (name + ".hindsight")); env = dict(ct.clean_env(), HINDSIGHT_CONFIG=str(cfg), HINDSIGHT_LOG_FILE=str(home / "log.txt"), HINDSIGHT_DIAG_FILE=str(home / "diag.txt"), HINDSIGHT_USAGE_FILE=str(home / "usage.txt"), HINDSIGHT_MCP_HARNESS="claude-code")
    dist = HS / "npm/pkg/package/dist"; waited = []
    def hook(f, sid, t, name_, **more):
        r = subprocess.run(["node", str(dist / f)], input=json.dumps(dict(session_id=sid, transcript_path=str(t), cwd=str(own / "work"), hook_event_name=name_, permission_mode="acceptEdits", **more)), env=env, cwd=own / "work", capture_output=True, text=True, timeout=120)
        if r.returncode: raise RuntimeError("%s: %s" % (f, r.stderr[-200:]))
    for t in sorted(glob.glob(str(OUT / "stores" / name / "transcripts" / "s*.jsonl"))):
        sid = json.loads(next(l for l in open(t) if '"sessionId"' in l))["sessionId"]
        hook("claude-sessionstart-hook.js", sid, t, "SessionStart", source="startup"); hook("claude-stop-hook.js", sid, t, "Stop", stop_hook_active=False)
        t0 = time.time(); same = 0; old = None
        while time.time() - t0 < 300 and same < 5:
            time.sleep(3); now = hs_busy(bank); idle = isinstance(now, dict) and now.get("total_nodes", now.get("total_memories", 0)) and not any(v for k, v in now.items() if "pending" in k or "processing" in k)
            same = same + 1 if idle and now == old else 0; old = now
        waited.append((round(time.time() - t0), same >= 5, old))
    cmd = [shutil.which("claude"), "-p", "--output-format", "stream-json", "--verbose", "--model", MODEL, "--permission-mode", "acceptEdits", "--setting-sources", "", "--strict-mcp-config",
           "--mcp-config", json.dumps({"mcpServers": {"hindsight": {"command": "node", "args": [str(dist / "mcp-server.js")]}}}), "--plugin-dir", str(HS / "plug"),
           "--settings", json.dumps({"permissions": {"allow": ["mcp__hindsight", "Skill"]}}), "--session-id", str(uuid.uuid4())]
    t0 = time.time(); r = subprocess.run(cmd, input=c["ask"], cwd=own / "work", env=dict(env, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1"), capture_output=True, text=True, timeout=600)
    ev = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]; end = ev[-1]
    if end.get("type") != "result" or end.get("is_error"): raise RuntimeError(str(end)[:300] + r.stderr[-200:])
    used = [b["name"] for e in ev if e["type"] == "assistant" for b in e["message"]["content"] if b["type"] == "tool_use"]
    return dict(said=end["result"], cost=round(end.get("total_cost_usd") or 0, 4), seconds=round(time.time() - t0), waited=waited, used=used, home=str(home))
TOOLS = {"claude-mem": claude_mem, "hindsight": hindsight}
if __name__ == "__main__":
    tool, port, only = sys.argv[1], int(sys.argv[2]), sys.argv[3].split(",") if len(sys.argv) > 3 else None
    part = os.environ.get("PART")                                          # "1" or "23": only these rounds, for runs side by side
    cases = {c["id"]: c for c in mt.cases()}; done = sorted(f.stem for f in (OUT / "results").glob("*.json"))
    if part: done = [d for d in done if d.rsplit(".", 1)[1] in part]
    for name in done:
        c = cases[name.rsplit(".", 1)[0]]; res = OUT / "second" / tool / (name + ".json")
        if res.exists() or (only and name not in only): continue
        res.parent.mkdir(parents=True, exist_ok=True)
        try: v = TOOLS[tool](c, name, port)
        except Exception as e: print(name, "FAILED", str(e)[:300], flush=True); continue
        v["ok"] = mt.right(c, v["said"]); res.write_text(json.dumps(v, indent=1)); print("%-14s %s %s %s" % (name, "yes" if v["ok"] else "NO ", v["used"], v["said"][:110].replace("\n", " ")), flush=True)
