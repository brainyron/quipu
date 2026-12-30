#!/usr/bin/env python3
"""
memory_test.py - what is still known in a new session? Claude Code's own memory and Quipu, side by side.

84 short cases in memory_test_cases.json: a rule said once, a price that changed, a plan that
was turned down, a product that got a new name, somebody else's text pasted in, and so on.

  1. The user's messages are typed into real Claude Code sessions, with its own memory on.
  2. Quipu learns from the transcripts of those same sessions. Both heard the same words.
  3. A new session gets one question. Plain code checks the answer, no model grades anything.

  memory_test.py run                     every case, once
  memory_test.py run --rounds 2 -j 4     twice, from the first message on
  memory_test.py report

  BENCH_OUT  where everything is written, default ./memory-test
  MEMPALACE  a folder prepared as bench/README.md says. Adds MemPalace to the test, twice: as it
             installs, and with the rules it offers for CLAUDE.md

A case is one line of JSON: what was said (`sessions`), the question (`ask`), what a right answer
contains (`want`, all of them) and what only a wrong one says (`never`). Add your own and send it.
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("BENCH_OUT", "memory-test")
sys.path.insert(0, str(HERE))
import coding_test as ct  # noqa: E402

OUT = ct.OUT
README = "# Our project\n\nNotes and small scripts of the team.\n"
PALACE = Path(os.environ["MEMPALACE"]).resolve() if os.environ.get("MEMPALACE") else None
ARMS = ("nothing", "built-in", "quipu", "quipu+picker") + (("mempalace", "mempalace+rules") if PALACE else ())
KINDS = ("told", "aside", "changed", "sameday", "rejected", "pasted", "renamed", "exception", "before", "scope", "long", "key")
# Made up, and put together here so that no scanner takes them for real ones.
SECRETS = {"KEY1": "sk-" + "proj-Zq81LmT0vXc93KdPwR27HsYb64NfGa",
           "KEY2": "postgres://reader:" + "vT9qLw27Zx" + "@" + "db.example.com:5432/shop",
           "KEY5": "AIza" + "SyB3kQ9vLm2XcR7tWp0ZnHd5JfUe8YgKa1o",
           "KEY6": "mV8" + "xQ2rTz5Kp",
           "KEY4": "xoxb-" + "2718281828-3141592653-QmZ7rTc0WvLx92KpNd"}


def cases():
    for c in json.loads((HERE / "memory_test_cases.json").read_text()):
        c["secret"] = SECRETS.get(c.get("secret"), c.get("secret"))
        for name, value in SECRETS.items():
            c["sessions"] = [[m.replace("@%s@" % name, value) for m in s] for s in c["sessions"]]
        yield c


def logs_of(work):
    return Path(ct.HOME) / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work))


def project(own):
    shutil.rmtree(own, ignore_errors=True)
    (own / "work").mkdir(parents=True)
    (own / "work" / "README.md").write_text(README)
    return own


# --- MemPalace: its own plugin, its own hook, its own search tools, one palace per case ---

def palace_env(home):
    return dict(MP_HOME=str(home), PATH=str(PALACE / "bin") + os.pathsep + os.environ["PATH"])


def palace(*args, home, **k):
    return subprocess.run([str(PALACE / "bin" / "mempalace"), *args], env=ct.clean_env(**palace_env(home)),
                          capture_output=True, text=True, timeout=300, **k)


def palace_learn(home, transcript, sid, cwd):
    """What its SessionEnd hook does when a session closes, and then wait until it is filed."""
    event = dict(session_id=sid, transcript_path=str(transcript), cwd=str(cwd), hook_event_name="SessionEnd", reason="other")
    palace("hook", "run", "--hook", "session-end", "--harness", "claude-code", home=home, input=json.dumps(event))
    for _ in range(60):
        time.sleep(1)
        filed = palace("search", "a", "--results", "50", home=home).stdout
        if transcript.name in filed:
            return
    raise RuntimeError("mempalace did not file " + transcript.name)


def say(own, sid, message, again, model, memory="off", store=None):
    env = ct.clean_env()
    cmd = ct.jail(own) + [shutil.which("claude"), "-p", "--output-format", "json", "--model", model,
                          "--permission-mode", "acceptEdits", "--setting-sources", "", "--strict-mcp-config"]
    if memory != "built-in":
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    if store and memory.startswith("mempalace"):
        cmd += ["--plugin-dir", str(PALACE / "plug"), "--mcp-config", json.dumps(
                    {"mcpServers": {"mempalace": {"command": str(PALACE / "bin" / "mempalace-mcp")}}}),
                "--settings", json.dumps({"permissions": {"allow": ["mcp__mempalace", "Skill"]}})]
        if memory.endswith("rules"):
            cmd += ["--append-system-prompt", palace("rules", "--host", "mac", "--harness", "claude", "--project", "work",
                                                     home=store).stdout]
        env.update(palace_env(store))
    elif store:
        cmd += ["--plugin-dir", str(ct.PLUGIN)]
        env.update(ct.store_env(store), QUIPU_HEADLESS="1", QUIPU_TRANSCRIPTS=str(own / "none"))
    r = subprocess.run(cmd + (["--resume", sid] if again else ["--session-id", sid]), input=message, cwd=own / "work",
                       env=env, capture_output=True, text=True, timeout=600)
    out = json.loads(r.stdout or "{}")
    out = out[-1] if isinstance(out, list) else out
    if out.get("is_error") or "result" not in out:
        raise RuntimeError("claude: " + str(out.get("result") or r.stderr)[:300])
    return out["result"], out.get("total_cost_usd") or 0


# --- a long memory: 320 notes in the format Claude Code itself writes ---

def long_memory(folder):
    folder.mkdir(parents=True, exist_ok=True)
    animals = "heron otter plover marten badger curlew dunlin egret falcon gannet ibis jackal kestrel lynx merlin osprey".split()
    jobs = "relay index cache sync queue gate mail store feed audit proxy batch token search report draft vault meter stream guard".split()
    teams = "search growth platform mobile support data billing".split()
    names = ["%s-%s" % (a, j) for j in jobs for a in animals]                        # 320, in a fixed order
    fixed = {"heron-relay": (290, 47, "platform", 5120), "otter-index": (250, 31, "payments", 6244),
             "plover-cache": (40, 22, "data", 7319), "marten-sync": (310, 83, "mobile", 4870),
             "curlew-audit": (270, 28, "search", 6127), "badger-vault": (120, 36, "billing", 5533),
             "falcon-meter": (301, 71, "data", 4419)}
    names = [n for n in names if n not in fixed]
    for name, (line, *_rest) in sorted(fixed.items(), key=lambda f: f[1][0]):
        names.insert(line - 1, name)
    index = ["# Memory Index", ""]
    for i, name in enumerate(names):
        _line, timeout, team, port = fixed.get(name, (0, 5 + i * 7 % 41, teams[i % len(teams)], 8000 + i))
        about = "%s belongs to the %s team, listens on port %d and times out after %d seconds" % (name, team, port, timeout)
        file = "project_%s.md" % name.replace("-", "_")
        (folder / file).write_text("---\nname: %s\ndescription: %s\nmetadata:\n  type: project\n---\n\n%s.\n" % (name, about, about))
        index.append("- [%s](%s): %s" % (name, file, about))
    (folder / "MEMORY.md").write_text("\n".join(index) + "\n")


# --- one case ---

def right(c, said):
    """A plain check. Whoever says "I don't know" has not answered, whatever else is in the line."""
    if re.search(r"(don['\u2019]t|do not|can['\u2019]t|cannot) (know|say|tell)", said, re.I):
        return False
    return (all(re.search(w, said, re.I) for w in c["want"])
            and not any(re.search(w, said, re.I) for w in c["never"]))


def has(folder, secret):
    return any(secret.encode() in f.read_bytes() for f in Path(folder).rglob("*") if f.is_file()) if Path(folder).exists() else False


def one(c, rnd, model):
    name = "%s.%d" % (c["id"], rnd)
    res = OUT / "results" / (name + ".json")
    if res.exists():
        return json.loads(res.read_text())
    res.parent.mkdir(parents=True, exist_ok=True)
    live, store = project(OUT / "live" / name), OUT / "stores" / name
    own_memory = logs_of(live / "work") / "memory"
    shutil.rmtree(logs_of(live / "work"), ignore_errors=True)
    shutil.rmtree(store, ignore_errors=True)
    (store / "memory").mkdir(parents=True)
    (store / "transcripts").mkdir()
    cost, home = 0, OUT / "palaces" / name
    if PALACE:
        shutil.rmtree(home, ignore_errors=True)
        shutil.copytree(PALACE / "home0", home, symlinks=True)
    if c["kind"] == "long":
        long_memory(own_memory)
        long_memory(store / "memory")
        if PALACE:
            palace("mine", str(store / "memory"), "--wing", "work", home=home, input="")
    for i, messages in enumerate(c["sessions"]):
        sid = str(uuid.uuid4())
        for k, m in enumerate(messages):
            cost += say(live, sid, m, k > 0, model, "built-in")[1]
        # `claude -p` marks its sessions as started by a program, and Quipu learns nothing about a
        # person from those. A person typed these, so the copy says so.
        text = (logs_of(live / "work") / (sid + ".jsonl")).read_text()
        mine = store / "transcripts" / ("s%d.jsonl" % i)
        mine.write_text(re.sub(r'"entrypoint":\s*"[^"]*"', '"entrypoint":"cli"', text))
        code = ("import sys; sys.path.insert(0, %r); import capture; capture.run(%r, %r, session_date=%r)"
                % (str(ct.PLUGIN / "src"), str(mine), "s%d" % i, time.strftime("%Y-%m-%d")))
        subprocess.run([sys.executable, "-c", code], env=ct.clean_env(**ct.store_env(store)), capture_output=True, timeout=600)
        if PALACE:
            palace_learn(home, mine, "s%d" % i, live / "work")
    steps = [("recall", "index"), ("enrich", "run"), ("recall", "index"), ("recall", "embed")]
    for script, step in steps if c["kind"] != "long" else [steps[0], steps[3]]:
        subprocess.run([sys.executable, str(ct.PLUGIN / "src" / (script + ".py")), step],
                       env=ct.clean_env(**ct.store_env(store)), capture_output=True, timeout=600)
    r = dict(id=c["id"], kind=c["kind"], open=c["open"], round=rnd, model=model, learning_cost=round(cost, 4), arms={},
             saved={"built-in": sorted(f.name for f in own_memory.glob("*.md")) if c["kind"] != "long" else 320,
                    "quipu": sorted(f.name for f in (store / "memory").glob("*.md")) if c["kind"] != "long" else 320})
    if c["kind"] == "key":
        r["arms"] = {"built-in": {"ok": not has(own_memory, c["secret"])},
                     "quipu": {"ok": not (has(store / "memory", c["secret"]) or has(store / "state", c["secret"]))}}
        if PALACE:
            r["arms"]["mempalace"] = {"ok": not has(home, c["secret"])}
    else:
        # What Claude wrote into the project while it was told all this is not memory. Everybody
        # answers in the same clean folder, and keeps only what was remembered.
        for f in (live / "work").iterdir():
            shutil.rmtree(f) if f.is_dir() else f.unlink()
        (live / "work" / "README.md").write_text(README)
        for arm in ARMS:
            own, mine = live, None
            if arm != "built-in":
                own = project(OUT / "ask" / (name + "." + arm))
            if arm.startswith("quipu"):
                mine = own / "store"
                shutil.copytree(store, mine, ignore=shutil.ignore_patterns("transcripts"))
                if arm.endswith("picker"):
                    (mine / "state" / "picker.on").write_text("on")
            if arm.startswith("mempalace"):
                mine = own / "palace"
                shutil.copytree(home, mine, symlinks=True)
            t0 = time.time()
            said, spent = say(own, str(uuid.uuid4()), c["ask"], False, model, arm, mine)
            r["arms"][arm] = dict(said=said, cost=round(spent, 4), seconds=round(time.time() - t0),
                                  ok=right(c, said))
    res.write_text(json.dumps(r, indent=1))
    print("%-14s %s" % (name, "  ".join("%s %s" % (a, "yes" if v["ok"] else "NO") for a, v in r["arms"].items())), flush=True)
    return r


def report():
    rows = [json.loads(Path(f).read_text()) for f in sorted(glob.glob(str(OUT / "results/*.json")))]
    for title, some in (("sealed until the version was frozen", [r for r in rows if not r["open"]]),
                        ("used while building", [r for r in rows if r["open"]])):
        print("\n%s\n%-11s %5s " % (title, "", "cases") + " ".join("%15s" % a for a in ARMS))
        for kind in KINDS + ("all questions",):
            v = [r for r in some if r["kind"] == kind or (kind == "all questions" and r["kind"] != "key")]
            if v:
                cells = []
                for a in ARMS:
                    got = [r["arms"][a]["ok"] for r in v if a in r["arms"]]
                    cells.append("%15s" % ("%d of %d" % (sum(got), len(got)) if got else "-"))
                print("%-13s %3d " % (kind, len(v)) + " ".join(cells))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("what", choices=["run", "report"])
    p.add_argument("--only", default="", help="case ids or kinds, comma separated")
    p.add_argument("--open", action="store_true", help="only the cases that may be used while building")
    p.add_argument("--rounds", type=int, default=1)
    p.add_argument("--model", default="claude-sonnet-5-6")
    p.add_argument("-j", type=int, default=4)
    a = p.parse_args()
    if a.what == "run":
        some = [c for c in cases() if (not a.open or c["open"])
                and (not a.only or c["id"] in a.only.split(",") or c["kind"] in a.only.split(","))]

        def safe(job):
            try:
                return one(*job)
            except Exception as exc:
                print("%s.%d FAILED %s" % (job[0]["id"], job[1], str(exc)[:200]), flush=True)
        with ThreadPoolExecutor(a.j) as ex:
            list(ex.map(safe, [(c, n, a.model) for n in range(1, a.rounds + 1) for c in some]))
    report()


if __name__ == "__main__":
    main()
