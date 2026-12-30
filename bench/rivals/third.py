#!/usr/bin/env python3
"""third.py approved            first test again for Quipu with its command approved (same stores)
   third.py learn TOOL ROUND    all conversations of a round into ONE memory
   third.py ask TOOL ROUND      the 30 questions against a copy of that memory"""
import glob, json, os, shutil, subprocess, sys, time, uuid
sys.path.insert(0, os.path.expanduser("~/.cache/qb/dl"))
import second as s2
from second import mt, ct, OUT, CM, HS, API, QB, MODEL, quiet, feed, hs_busy
os.environ.setdefault("MEMPALACE", str(QB / "dl/mpal")); mt.PALACE = QB / "dl/mpal"
CASES = [c for c in mt.cases() if not c["open"]]
MEM = str(ct.PLUGIN / "src/mem")
def claude(ask, own, env, *more, allow=()):
    cmd = [shutil.which("claude"), "-p", "--output-format", "stream-json", "--verbose", "--model", MODEL, "--permission-mode", "acceptEdits", "--setting-sources", "", "--strict-mcp-config", *more,
           "--settings", json.dumps({"permissions": {"allow": list(allow)}}), "--session-id", str(uuid.uuid4())]
    t0 = time.time(); r = subprocess.run(cmd, input=ask, cwd=own / "work", env=dict(env, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1"), capture_output=True, text=True, timeout=600)
    ev = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]; end = ev[-1] if ev else {}
    if end.get("type") != "result" or end.get("is_error"): raise RuntimeError(str(end)[:300] + r.stderr[-200:])
    used = [(b["name"], json.dumps(b["input"])[:160]) for e in ev if e["type"] == "assistant" for b in e["message"]["content"] if b["type"] == "tool_use"]
    return dict(said=end["result"], cost=round(end.get("total_cost_usd") or 0, 4), seconds=round(time.time() - t0), used=used)
def quipu(c, own, store, approved, sessions=()):
    """approved: its command may run, and the past sessions are where Claude Code keeps them, as in normal use."""
    shutil.copytree(store, own / "store", ignore=shutil.ignore_patterns("transcripts"))
    if approved:
        (own / "sessions").mkdir()
        for t in sessions: shutil.copy2(t, own / "sessions" / (sid_of(t) + ".jsonl"))
        for step in (["index", "--since", "2"], ["embed"]):                 # what its session-end hook and its upkeep run
            r = subprocess.run([sys.executable, str(ct.PLUGIN / "src/sessions.py"), *step], env=ct.clean_env(QUIPU_TRANSCRIPTS=str(own / "sessions"), **ct.store_env(own / "store")), capture_output=True, text=True, timeout=300)
            if r.returncode: raise RuntimeError("sessions.py: " + r.stderr[-200:])
    env = ct.clean_env(); env.update(ct.store_env(own / "store"), QUIPU_HEADLESS="1", QUIPU_TRANSCRIPTS=str(own / ("sessions" if approved else "none")))
    return claude(c["ask"], own, env, "--plugin-dir", str(ct.PLUGIN), allow=["Bash(%s *)" % MEM, "Bash(echo *)"] if approved else [])
sid_of = lambda t: json.loads(next(l for l in open(t) if '"sessionId"' in l))["sessionId"]
def transcripts(rnd):
    out = []
    for c in CASES: out += [(c["id"], t) for t in sorted(glob.glob(str(OUT / "stores" / ("%s.%s" % (c["id"], rnd)) / "transcripts" / "s*.jsonl")))]
    assert len(out) == sum(len(c["sessions"]) for c in CASES), "round %s is not complete: %d" % (rnd, len(out))
    d = OUT / "one" / rnd / "transcripts"; d.mkdir(parents=True, exist_ok=True); named = []
    for n, t in out:                                                       # named after the session, as Claude Code names them: s0.jsonl exists thirty times
        f = d / (sid_of(t) + ".jsonl")
        if not f.exists(): tmp = d / (uuid.uuid4().hex + ".tmp"); shutil.copy2(t, tmp); tmp.rename(f)
        named.append((n, str(f)))
    return named
def cm_env(home, port): 
    s = home / ".claude-mem/settings.json"; d = json.loads(s.read_text()); d["CLAUDE_MEM_WORKER_PORT"] = str(port); s.write_text(json.dumps(d)); os.environ["CLAUDE_MEM_WORKER_PORT"] = str(port)
    env = dict(ct.clean_env(), CM_HOME=str(home), CLAUDE_MEM_WORKER_PORT=str(port), PATH=str(CM / "bin") + os.pathsep + os.environ["PATH"])
    return env, lambda *a: subprocess.run([str(CM / "bin/claude-mem"), *a], env=env, cwd=home, capture_output=True, text=True, timeout=90)
def hs_cfg(home, bank, **more):
    f = home / ("ask.json" if more else "learn.json"); f.write_text(json.dumps(dict(serverMode="self-hosted", apiUrl=API, bankId=bank, autoUpdate=False, codebaseSurvey=False, reflectTimeoutMs=60000, **more)))
    return dict(ct.clean_env(), HINDSIGHT_CONFIG=str(f), HINDSIGHT_LOG_FILE=str(home / "log.txt"), HINDSIGHT_DIAG_FILE=str(home / "diag.txt"), HINDSIGHT_USAGE_FILE=str(home / "usage.txt"), HINDSIGHT_MCP_HARNESS="claude-code")
def palace_learn(home, t, sid, cwd):
    """The same SessionEnd hook as memory_test.py. "Filed?" is asked of its database: a search shows 50 results at most, and this store is bigger."""
    import sqlite3
    mt.palace("hook", "run", "--hook", "session-end", "--harness", "claude-code", home=home, input=json.dumps(dict(session_id=sid, transcript_path=str(t), cwd=str(cwd), hook_event_name="SessionEnd", reason="other")))
    for _ in range(90):
        time.sleep(1); db = home / ".config/mempalace/palace/chroma.sqlite3"
        if db.exists():
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=20)
            try: n = con.execute("select count(*) from embedding_metadata where key='source_file' and string_value like ?", ("%" + t.name,)).fetchone()[0]
            except sqlite3.OperationalError: n = 0
            finally: con.close()
            if n: return
    raise RuntimeError("mempalace did not file " + t.name)
def learn(tool, rnd):
    home = OUT / "one" / rnd / tool; done = home / "LEARNED"
    if done.exists(): return
    if home.exists(): home.rename(home.with_name(tool + ".broken-" + uuid.uuid4().hex[:4]))
    home.parent.mkdir(parents=True, exist_ok=True); ts = transcripts(rnd); t0 = time.time()
    if tool == "quipu":
        (home / "memory").mkdir(parents=True); env = ct.clean_env(**ct.store_env(home))
        (home / "transcripts").mkdir()
        for i, (n, t) in enumerate(ts):
            t = str(shutil.copy2(t, home / "transcripts" / (sid_of(t) + ".jsonl")))   # Quipu knows a session by its file name, and s0.jsonl exists thirty times
            code = "import sys; sys.path.insert(0, %r); import capture; capture.run(%r, %r, session_date=%r)" % (str(ct.PLUGIN / "src"), t, "%s-%d" % (n, i), "2026-12-28")
            subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=600)
        for a in (("recall", "index"), ("enrich", "run"), ("recall", "index"), ("recall", "embed")): subprocess.run([sys.executable, str(ct.PLUGIN / "src" / (a[0] + ".py")), a[1]], env=env, capture_output=True, timeout=600)
    elif tool == "mempalace":
        shutil.copytree(mt.PALACE / "home0", home, symlinks=True)
        for i, (n, t) in enumerate(ts): palace_learn(home, mt.Path(t), sid_of(t), OUT / "live" / ("%s.%s" % (n, rnd)) / "work")
    elif tool == "claude-mem":
        shutil.copytree(CM / "home0", home, symlinks=True); env, run = cm_env(home, 38910 + int(rnd)); run("start"); own = mt.project(OUT / "ask" / ("one.%s.claude-mem" % rnd))
        try:
            for n, t in ts: feed(t, sid_of(t), own / "work", home); print(n, round(quiet(home, 8)), flush=True)
            quiet(home, 20)
        finally: run("stop")
    elif tool == "hindsight":
        home.mkdir()  # own TMPDIR: the connector keeps there what it sent already, and the first test sent the same sessions
        bank = "one-%s-%s" % (rnd, uuid.uuid4().hex[:4]); (home / "bank").write_text(bank); env = hs_cfg(home, bank); (home / "tmp").mkdir(); env["TMPDIR"] = str(home / "tmp"); own = mt.project(OUT / "ask" / ("one.%s.hindsight" % rnd)); dist = HS / "npm/pkg/package/dist"
        for n, t in ts:
            for f, e, more in (("claude-sessionstart-hook.js", "SessionStart", dict(source="startup")), ("claude-stop-hook.js", "Stop", dict(stop_hook_active=False))):
                r = subprocess.run(["node", str(dist / f)], input=json.dumps(dict(session_id=sid_of(t), transcript_path=t, cwd=str(own / "work"), hook_event_name=e, **more)), env=env, cwd=own / "work", capture_output=True, text=True, timeout=120)
                if r.returncode: raise RuntimeError(r.stderr[-300:])
            time.sleep(8)                                                   # saved in the order they were typed
        same = 0; old = None; t1 = time.time()
        while same < 8 and time.time() - t1 < 1500:
            time.sleep(5); now = hs_busy(bank); idle = isinstance(now, dict) and not any(v for k, v in now.items() if "pending" in k); same = same + 1 if idle and now == old else 0; old = now
        print("settled" if same >= 8 else "NOT SETTLED", old, flush=True)
        if same < 8: raise RuntimeError("Hindsight never became quiet")
        if old.get("total_documents") != len(ts): raise RuntimeError("only %s of %d conversations arrived" % (old.get("total_documents"), len(ts)))
    done.write_text("%d conversations, %d s\n" % (len(ts), time.time() - t0)); print(tool, rnd, done.read_text(), flush=True)
def ask(tool, rnd):
    base = OUT / "one" / rnd / tool.replace("-approved", ""); assert (base / "LEARNED").exists(), base
    for c in CASES:
        name = "%s.%s" % (c["id"], rnd); res = OUT / "second-one" / tool / (name + ".json")
        if res.exists(): continue
        res.parent.mkdir(parents=True, exist_ok=True); own = mt.project(OUT / "ask" / ("one.%s.%s" % (name, tool)))
        try:
            if tool.startswith("quipu"): v = quipu(c, own, base, tool.endswith("approved"), [t for _, t in transcripts(rnd)])
            elif tool == "mempalace":
                shutil.copytree(base, own / "palace", symlinks=True); env = ct.clean_env(); env.update(mt.palace_env(own / "palace"))
                v = claude(c["ask"], own, env, "--plugin-dir", str(mt.PALACE / "plug"), "--mcp-config", json.dumps({"mcpServers": {"mempalace": {"command": str(mt.PALACE / "bin/mempalace-mcp")}}}), allow=["mcp__mempalace", "Skill"])
            elif tool == "claude-mem":
                home = OUT / "cmem" / ("one.%s.%s" % (name, uuid.uuid4().hex[:4])); shutil.copytree(base, home, symlinks=True, ignore=shutil.ignore_patterns("*.pid", "worker*.json", "logs")); (home / ".claude-mem/logs").mkdir(exist_ok=True)
                env, run = cm_env(home, 38920 + int(rnd)); env["CM_LOGS"] = str(mt.logs_of(own / "work")); run("start")
                try: v = claude(c["ask"], own, env, "--mcp-config", json.dumps({"mcpServers": {"mcp-search": {"command": str(CM / "bin/cm-mcp")}}}), "--plugin-dir", str(CM / "plug"), allow=["mcp__mcp-search", "Skill"])
                finally: run("stop")
            elif tool == "hindsight":
                env = hs_cfg(base, (base / "bank").read_text(), retainSessions=False)
                v = claude(c["ask"], own, env, "--mcp-config", json.dumps({"mcpServers": {"hindsight": {"command": "node", "args": [str(HS / "npm/pkg/package/dist/mcp-server.js")]}}}), "--plugin-dir", str(HS / "plug"), allow=["mcp__hindsight", "Skill"])
        except Exception as e: print(name, tool, "FAILED", str(e)[:300], flush=True); continue
        v["ok"] = mt.right(c, v["said"]); res.write_text(json.dumps(v, indent=1)); print("%-14s %-15s %s %s" % (name, tool, "yes" if v["ok"] else "NO ", v["said"][:110].replace("\n", " ")), flush=True)
if __name__ == "__main__":
    if sys.argv[1] == "approved":
        for f in sorted((OUT / "results").glob("*.json")):
            c = next(c for c in CASES if c["id"] == f.stem.rsplit(".", 1)[0]); res = OUT / "second/quipu-approved" / f.name
            if res.exists(): continue
            res.parent.mkdir(parents=True, exist_ok=True)
            try: v = quipu(c, mt.project(OUT / "ask" / (f.stem + ".quipu-approved")), OUT / "stores" / f.stem, True, sorted(glob.glob(str(OUT / "stores" / f.stem / "transcripts" / "s*.jsonl"))))
            except Exception as e: print(f.stem, "FAILED", str(e)[:300], flush=True); continue
            v["ok"] = mt.right(c, v["said"]); res.write_text(json.dumps(v, indent=1)); print("%-14s %s %s" % (f.stem, "yes" if v["ok"] else "NO ", v["said"][:130].replace("\n", " ")), flush=True)
    else: {"learn": learn, "ask": ask}[sys.argv[1]](sys.argv[2], sys.argv[3])
