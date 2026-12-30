#!/usr/bin/env python3
"""All tools, only the questions every tool has answered. table.py [-v] prints wrong answers too."""
import json, glob, os, sys, collections
sys.path.insert(0, os.path.expanduser("~/.cache/qb/rbench/quipu/bench")); import memory_test as mt
R = os.path.expanduser("~/.cache/qb/rivals/"); C = {c["id"]: c for c in mt.cases()}
rows = {}
for f in glob.glob(R + "results/*.json"):
    d = json.load(open(f)); rows[os.path.basename(f)[:-5]] = {a: v for a, v in d["arms"].items()}
for t in ("claude-mem", "hindsight"):
    for f in glob.glob(R + "second/%s/*.json" % t): rows[os.path.basename(f)[:-5]][t] = json.load(open(f))
arms = ["nothing", "built-in", "quipu", "quipu+picker", "mempalace", "mempalace+rules", "claude-mem", "hindsight"]
for a in arms:
    have = [(n, r[a]) for n, r in rows.items() if a in r]; ok = sum(mt.right(C[n.rsplit(".", 1)[0]], v["said"]) for n, v in have); m = max(1, len(have))
    print("%-16s %3d of %3d  %3d%%  $%.3f  %4.0f s" % (a, ok, len(have), 100 * ok / m, sum(v["cost"] for _, v in have) / m, sum(v["seconds"] for _, v in have) / m))
k = collections.defaultdict(lambda: collections.Counter())
for n, r in rows.items():
    for a, v in r.items(): c = C[n.rsplit(".", 1)[0]]; k[c["kind"]][a] += mt.right(c, v["said"]); k[c["kind"]][a + "#"] += 1
print("%-10s" % "", *["%9s" % a[:9] for a in arms])
for x in sorted(k): print("%-10s" % x, *["%9s" % ("%d/%d" % (k[x][a], k[x][a + "#"])) for a in arms])
if "-v" in sys.argv:
    for n, r in sorted(rows.items()):
        c = C[n.rsplit(".", 1)[0]]
        for a in arms[2:]:
            if a in r and not mt.right(c, r[a]["said"]): print("%s %-15s want %s never %s | %s" % (n, a, c.get("want"), c.get("never"), r[a]["said"][:230].replace("\n", " ")))
