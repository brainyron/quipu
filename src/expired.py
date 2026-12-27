#!/usr/bin/env python3
"""
expired.py - does this text say something that stopped being true?

Marking an old price as old does not help when it is still in the conversation and
goes out in the next answer. So a finished answer, and a message about to be sent,
is read once against the values that ended. No model, no network: a sentence is
reported only when it names the subject, uses a value that ended, does not give the
one in use, and does not talk about the past.

  expired.py "text to check"
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture  # noqa: E402
import memlib  # noqa: E402
import names  # noqa: E402

# Only values that are wrong wherever they stand: money, a percentage, an address.
VALUE = re.compile(r"[$\u20ac\u00a3]\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:%|usd|eur|gbp|chf)\b"
                   r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|io|app|dev|org|net|me|co|ai|sh|xyz)\b", re.I)
PAST = re.compile(r"(?i)\b(?:was|were|used to|previous(?:ly)?|before|earlier|old(?:er)?|former(?:ly)?|until|no longer|"
                  r"not|isn.t|instead|replaced?|changed?|moved|from|history|outdated|expired|wrong|now called|renamed)\b")
CODE = re.compile(r"```.*?```|`[^`]*`|\]\([^)]*\)|(?<!\S)[~/.][\w./-]+", re.S)


def values(text):
    return {re.sub(r"[\s,]", "", v).lower() for v in VALUE.findall(text or "")}


def kind(v):
    return "address" if re.search(r"[a-z]{2}$", v) and "." in v and not v[0].isdigit() and v[0] not in "$\u20ac\u00a3" else "amount"


def ended():
    """[(subject, attribute words, value that ended, value in use, note)], kept until a note changes."""
    import recall
    sig = "2" + recall.store_signature() + names.signature()
    con = memlib.connect()
    marks = dict(con.execute("SELECT rel, superseded_by FROM doc WHERE superseded_by<>''"))
    con.close()
    sig += memlib.hashlib.sha1(json.dumps(sorted(marks.items())).encode("utf-8")).hexdigest()
    cache = os.path.join(memlib.STATE_ROOT, "ended.json")
    try:
        with open(cache, encoding="utf-8") as fh:
            have = json.load(fh)
        if have["sig"] == sig:
            return have["rows"]
    except (OSError, ValueError, KeyError):
        pass
    facts, live = [], {}
    for path, rel, _m in memlib.walk_memory():
        base = os.path.basename(rel)
        if not base.startswith(capture.FACT_PREFIX) or "__" not in base:
            continue
        subject, attribute = base[5:-3].split("__", 1)
        subject = names.canonical(subject)
        cur, _d, history, _e = capture._read_fact(path)
        facts.append((subject, attribute, rel, cur, history))
        if rel not in marks:
            live.setdefault(subject, set()).update(values(cur))
    for subject, rel in names.load()["official"].items():
        try:
            live.setdefault(subject, set()).update(values(memlib.read_doc(os.path.join(memlib.MEM_ROOT, rel))[1]))
        except OSError:
            pass
    now, rows = {f[2]: f[3] for f in facts}, []
    for subject, attribute, rel, cur, history in facts:
        right = now.get(marks.get(rel, ""), "") if rel in marks else cur
        if not values(right):
            continue                     # nothing to put in its place, so nothing to say
        old = set().union(values(cur) if rel in marks else set(), *(values(v) for _d, v in history))
        for v in sorted(old - live.get(subject, set())):
            if kind(v) not in {kind(x) for x in values(right)}:
                continue                 # a price is answered with a price, an address with an address
            words = sorted(set(re.findall(r"[a-z]{4,}", attribute)) - {"current", "with", "each"})
            rows.append([subject, words, v, right, marks.get(rel) or rel])
    memlib.write_atomic(cache, json.dumps({"sig": sig, "rows": rows}, ensure_ascii=False))
    return rows


def check(text):
    """[(sentence, value that ended, value in use, note)] for one text."""
    plain = CODE.sub(" ", text or "")
    if not values(plain):
        return []
    found, seen, known = [], set(), names.load()
    rows = [r for r in ended() if names.mentions(plain, r[0], known)]
    for line in re.split(r"(?<=[.!?])\s+|\n+", plain):
        has = values(line)
        if not has or PAST.search(line):
            continue
        low = line.lower()
        for subject, words, old, right, rel in rows:
            if (old in has and not values(right) & has and any(w.rstrip("s") in low for w in words)
                    and names.mentions(line, subject, known) and (old, right) not in seen):
                seen.add((old, right))
                found.append((line.strip()[:160], old, right, rel))
    return found[:8]


def report(found):
    return "\n".join('- "%s": %s ended. In use now: %s (%s)' % f for f in found)


if __name__ == "__main__":
    got = check(" ".join(sys.argv[1:]) or sys.stdin.read())
    print(report(got) or "nothing in it has ended")
