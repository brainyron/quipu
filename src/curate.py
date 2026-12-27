#!/usr/bin/env python3
"""
curate.py - the control plane. The part that makes the store fix itself.

The recall plane (find the right memory) is the well-studied half. The control
plane (supersede, flag, retire) is where memory systems actually rot, and the
research is blunt about the split: deterministic rules handle lexical and
temporal cases but cannot canonicalize, an LLM canonicalizes but cannot be
trusted with deletion intent, and running BOTH at different points beats either
alone by a wide margin. So this file does exactly that.

Deterministic passes (cheap, exact, run every time):
  duplicates   byte-identical files
  staleness    a memory that names an absolute path which no longer exists
  orphans      enrichment rows for content that no longer exists

Model pass (offline, batched, through `claude -p`):
  contradictions   two memories that cannot both be true; the older one is
                   marked superseded, never deleted, and the decision is
                   written to the audit table with the reason

Nothing is ever deleted. Supersession is a ranking penalty plus a visible
[SUPERSEDED by ...] label on recall, so a wrong call is obvious and reversible.
Anything the model is not confident about goes to the review queue instead.

Usage:
  curate.py run [--limit N] [--model haiku] [--dry-run]
  curate.py stale                 deterministic passes only
  curate.py review [--all]        what is waiting for a human
  curate.py audit [--n 40]        what the curator has done
  curate.py undo <rel>            clear a supersession or stale flag
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import capture  # noqa: E402
import names  # noqa: E402
import recall  # noqa: E402
import said  # noqa: E402
import verify  # noqa: E402
from memlib import (  # noqa: E402
    MEMORY_MD, MEMORY_MD_MAX_BYTES, MEMORY_MD_MAX_LINES, MEM_ROOT,
    LLMError, MemoryLock, audit, claude_json, connect, get_meta, log_line, read_doc, set_meta,
    walk_memory, write_atomic,
)

SYSTEM = (
    "You audit an engineering memory store for contradictions. You are "
    "conservative: two notes about different things are not a contradiction, "
    "and a note that adds detail to another is not a contradiction. You output "
    "JSON only."
)

PROMPT = """Below are %d PAIRS of notes from one engineer's memory store.

For each pair decide whether the two notes CONTRADICT: they make claims that
cannot both be true right now about the same subject.

NOT a contradiction:
- different subjects that share vocabulary
- one note adding detail, scope or nuance to the other
- a general rule and a specific exception to it
- the same fact written twice in different words (that is a DUPLICATE)

IS a contradiction:
- opposite values for the same setting, path, owner, price, or status
- one says a thing is live and the other says it is dead or blocked
- one supersedes the other because the world changed

For each pair return an object with:
  "i"        the pair number as given
  "verdict"  one of "contradict", "duplicate", "independent"
  "current"  when "contradict" or "duplicate": which file is the one to keep,
             "a" or "b". Prefer the note that is dated later or describes the
             later state of the world. If you genuinely cannot tell, use "unsure".
  "scope"    "full" if the keeper covers EVERYTHING the other note claims, so
             nothing is lost by retiring it. "partial" if the other note also
             carries claims the keeper does not address. A note listing several
             open items, where the keeper resolves only one of them, is
             "partial". When in doubt say "partial".
  "why"      one sentence, under 160 characters, naming the specific conflict
  "confidence" 0.0 to 1.0

Output a JSON array, one object per pair, nothing else.

PAIRS:
"""

def subject_overlap(con, a, b):
    """How much two memories are actually about the same thing.

    A shared technology is not a shared subject. An early model pass retired
    a note about one service in favour of a release note about a different one,
    at 0.85 confidence, on the strength of one shared technology name.
    Real pairs share two or more topics AND several entities; that false one
    shared exactly one of each.
    """
    def sets(rel):
        row = con.execute(
            "SELECT COALESCE(e.topics,''), COALESCE(e.entities,'') FROM doc d "
            "LEFT JOIN enrich e ON e.hash=d.hash WHERE d.rel=?", (rel,)).fetchone()
        if not row:
            return set(), set()
        return set(row[0].lower().split()), set(row[1].lower().split())
    ta, ea = sets(a)
    tb, eb = sets(b)
    return len(ta & tb), len(ea & eb)


PATH_RE = re.compile(r"`((?:/Users|/home)/[^/`\s]+/[^`\s]{4,160})`")
MIN_SHARED_TOPICS = 2
MIN_SHARED_ENTITIES = 2
# A rule is not retired by an event. The first unguarded run retired standing
# rules in favour of status notes that happened to share a topic. Standing
# guidance and status reports are different kinds of claim and one never
# supersedes the other; those pairs go to the user.
RULE_KINDS = {"feedback", "user"}
# An `_index/*.md` file is a pointer map, not a claim. It neither supersedes a
# memory nor gets superseded by one: it restates whatever it points at, so a
# model reading the two side by side always sees "the same fact twice". The
# first guarded run let an index file retire the project note it points at,
# on exactly that reasoning.
NEVER_SUPERSEDE_KINDS = {"index"}

# USER.md and USER.pinned.md are COMPOSED from the store. They restate the rules
# on purpose, which is their whole job, so a duplicate finding against them is
# structural and will be true forever. Left in, the curator re-files the same
# three items every single run and the queue fills with noise nobody can ever
# close. Do not compare them against anything.
COMPOSED_FILES = {"USER.md", "USER.pinned.md"}


def is_composed(rel):
    """USER.md, USER.pinned.md, and every other person's USER.<name>[.pinned].md."""
    rel = os.path.basename((rel or "").strip())
    return rel in COMPOSED_FILES or bool(re.match(r"^USER\.[a-z0-9_-]+(\.pinned)?\.md$", rel))
# `repo/.worktrees/<feature>-<date>` is a template, not a path that
# went missing. Anything with a placeholder or a glob in it is documentation.
TEMPLATE_CHARS = set("<>{}*?$")
# Paths that are SUPPOSED to disappear. A memory naming the worktree it was
# written in, or a build artefact, is not rotten just because that thing is
# gone. Flagging them buries the real signal: on the first run 9 of 13 flags
# were paths like these.
EPHEMERAL = re.compile(
    r"/\.worktrees?[-/]|/\.worktrees$|/worktrees?/|/node_modules/|"
    r"/dist/|/build/|/\.next/|/scratchpad/|\.dmg$|\.zip$|\.log$"
)
MIN_CONFIDENCE = 0.75


# ---------------------------------------------------------------- deterministic


def file_review(con, kind, rels, detail):
    """File a review unless the identical one is already open.

    The curator re-evaluates the whole store on every run, so a pair it cannot
    resolve on its own gets re-filed every single time. Three copies of the same
    USER.md finding were sitting in the queue. A queue that repeats itself is a
    queue nobody reads.
    """
    a, b = (rels.split("|", 1) + [""])[:2]
    if is_composed(a) or is_composed(b):
        return
    dup = con.execute(
        "SELECT 1 FROM review WHERE status='open' AND kind=? AND rels=? LIMIT 1",
        (kind, rels)).fetchone()
    if dup:
        return
    con.execute(
        "INSERT INTO review(ts, kind, rels, detail, status) VALUES (?,?,?,?, 'open')",
        (time.time(), kind, rels, detail))


def pass_duplicates(con, dry=False):
    """Byte-identical memory files. One is redundant by definition."""
    found = []
    rows = con.execute(
        "SELECT hash, group_concat(rel, '|') , count(*) c FROM doc "
        "GROUP BY hash HAVING c > 1"
    ).fetchall()
    for sha, rels, _c in rows:
        parts = rels.split("|")
        keep, drop = parts[0], parts[1:]
        found.append((keep, drop))
        if dry:
            continue
        for d in drop:
            con.execute(
                "UPDATE doc SET superseded_by=? WHERE rel=? AND superseded_by=''",
                (keep, d),
            )
            audit(con, "duplicate", d, "byte-identical to %s" % keep, "deterministic")
    return found


def pass_staleness(con, dry=False):
    """A memory that points at an absolute path which no longer exists.

    This is the cheapest true signal of rot in the store: the note said "the
    fix lives in <file>" and the file has since moved or been deleted.
    """
    flagged, cleared = [], []
    for path, rel, _mtime in walk_memory():
        try:
            _meta, body, _sha, raw = read_doc(path)
        except OSError:
            continue
        missing = []
        for m in set(PATH_RE.findall(raw)):
            target = m.rstrip("/.,)")
            if TEMPLATE_CHARS & set(target) or EPHEMERAL.search(target):
                continue
            if not os.path.exists(target):
                missing.append(target)
        row = con.execute("SELECT stale_note FROM doc WHERE rel=?", (rel,)).fetchone()
        existing = row[0] if row else ""
        if (existing or "").startswith(NOTE_FLAG):
            continue                        # a stronger warning than a moved file
        if missing:
            note = "%d referenced path(s) gone: %s" % (
                len(missing), ", ".join(os.path.basename(p) for p in missing[:3]))
            if note != existing:
                flagged.append((rel, note))
                if not dry:
                    con.execute("UPDATE doc SET stale_note=? WHERE rel=?", (note, rel))
                    audit(con, "stale", rel, note, "deterministic")
        elif existing:
            cleared.append(rel)
            if not dry:
                con.execute("UPDATE doc SET stale_note='' WHERE rel=?", (rel,))
                audit(con, "stale-cleared", rel, "paths exist again", "deterministic")
    return flagged, cleared


def pass_orphans(con, dry=False):
    """Enrichment rows whose content hash is no longer in the store."""
    n = con.execute(
        "SELECT count(*) FROM enrich WHERE hash NOT IN (SELECT hash FROM doc)"
    ).fetchone()[0]
    if n and not dry:
        con.execute("DELETE FROM enrich WHERE hash NOT IN (SELECT hash FROM doc)")
    return n


# ---------------------------------------------------------------- outdated facts

OUTDATED = """Below is everything a memory store holds about ONE subject: %s.
%s
Each line is: label = value (as of date).

List every line that is OUTDATED: another line%s says what is true NOW about the
very same thing, so anyone who reads the outdated line alone is misled.

Outdated:
- the same price, plan, status or name recorded again later under another label
  with a different value
- a plan or offer that a later line says was replaced, removed or closed

NOT outdated, leave these out:
- two lines that can both be true: different products, places, people, currencies,
  or old customers and new customers
- a line about the past that says it is about the past ("legacy", "until", "was")
- a line that adds detail, or a plan for the future
- a line naming several things of which only some have changed
- the same value said twice
- anything you are not sure about

Return {"outdated": [{"old": label, "by": label, "why": under 120 characters,
"confidence": 0.0 to 1.0}]}. "by" is the label of the line that is right now%s.
Copy labels exactly. An empty list is a good answer.

%s"""
OUTDATED_MIN = 0.85
OUTDATED_LINES = 150         # lines per question; a longer list gets skimmed
OUTDATED_SUBJECTS = 10       # subjects re-read per run, the most recently changed first
OUTDATED_MODEL = "sonnet"    # on one subject with 290 lines it found 33 of these where haiku found 7
NOTE_FLAG = "outdated: "


def subject_facts(con, known):
    """{subject: {label: (rel, value, as of)}}, facts by today's name."""
    subjects = {}
    for path, rel, _mtime in walk_memory():
        base = os.path.basename(rel)
        if not base.startswith("fact_") or "__" not in base:
            continue
        cur, as_of, _h, _e = capture._read_fact(path)
        if not cur:
            continue
        entity, attribute = base[5:-3].replace("_", "-").split("--", 1)
        subjects.setdefault(names.canonical(entity, known), {})[attribute] = (rel, cur, as_of)
    # An official note also outranks whole notes about its subject, not only facts.
    for entity in known["official"]:
        for rel, name, descr, mtime in con.execute(
                "SELECT rel, name, descr, mtime FROM doc WHERE kind IN ('project','reference') "
                "AND rel NOT LIKE '%/%'"):
            if rel != known["official"][entity] and names.mentions(name.replace("_", "-"), entity, known):
                subjects.setdefault(entity, {})["note:" + rel[:-3]] = (
                    rel, descr[:220], time.strftime("%Y-%m-%d", time.localtime(mtime)), descr)
    return subjects


def keep_as_is(con, part):
    """A mark somebody took off stays off for as long as the note says the same."""
    for rel, descr in con.execute("SELECT rel, descr FROM doc WHERE rel LIKE ? AND "
                                  "(superseded_by<>'' OR stale_note<>'')", ("%" + part + "%",)).fetchall():
        set_meta(con, "outdated-keep:" + rel, descr)


def pass_outdated(con, model=claude_json, llm=OUTDATED_MODEL, limit=OUTDATED_SUBJECTS, only=None, dry=False):
    """Facts that stopped being true under a label nobody updated.

    A fact replaces an older one only when both carry the same label. "Restaurant
    plan price" and "current plan prices" are one price under two labels, so the
    first stayed current for weeks. Everything known about a subject is read
    together, twice, in opposite orders, and only what both readings name is
    marked. Marked, not deleted: `mem undo` brings it back, and so does a new value.

    A whole note is only labelled, never put behind another one: a note whose status
    is old can still carry the rule that matters (2026-12-26, a "ship only on my
    word" rule sat under an old release status).
    """
    known, done = names.load(), 0
    todo = []
    for rel, descr in con.execute("SELECT rel, descr FROM doc WHERE stale_note LIKE ?", (NOTE_FLAG + "%",)).fetchall():
        if get_meta(con, "outdated-note:" + rel) != descr and not dry:       # rewritten since
            con.execute("UPDATE doc SET stale_note='' WHERE rel=?", (rel,))
    for entity, facts in subject_facts(con, known).items():
        official, text = known["official"].get(entity), ""
        if official:
            try:
                text = read_doc(os.path.join(MEM_ROOT, official))[1].strip()[:9000]
            except OSError:
                official = None
        if only and entity != names.canonical(only, known) or len(facts) + bool(official) < 2:
            continue
        sig = hashlib.sha1(json.dumps([sorted(f[:2] for f in facts.values()), text]).encode("utf-8")).hexdigest()
        if get_meta(con, "outdated:" + entity) != sig:
            todo.append((max(f[2] for f in facts.values()), entity, facts, official, text, sig))
    flagged = {r[0] for r in con.execute("SELECT rel FROM doc WHERE superseded_by<>'' OR stale_note LIKE ?",
                                         (NOTE_FLAG + "%",))}
    con.commit()                             # hold no lock while the model reads

    def read(job):
        _newest, entity, facts, official, text, _sig = job
        live = {a: f for a, f in facts.items() if f[0] not in flagged}
        try:
            return live, _outdated_twice(entity, live, official, text, model, llm)
        except LLMError as exc:
            log_line("memory-curate.log", "ERROR", "outdated %s: %s" % (entity, str(exc)[:160]))
            return live, None

    todo = sorted(todo, key=lambda j: j[:2], reverse=True)[:limit]
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(read, todo))
    for (_newest, entity, facts, official, _text, sig), (live, agreed) in zip(todo, answers):
        if agreed is None:
            continue
        for old, (by, why) in agreed.items():
            rel, keep = live[old][0], official if by == "OFFICIAL" else live[by][0]
            says = con.execute("SELECT descr FROM doc WHERE rel=?", (rel,)).fetchone()
            if says and get_meta(con, "outdated-keep:" + rel) == says[0]:
                continue
            if not dry and not old.startswith("note:") and not (
                    _still(rel, live[old][1]) and (by == "OFFICIAL" or _still(keep, live[by][1]))):
                continue                     # it changed while the model was reading
            done += 1
            if dry:
                print("   outdated  %-52s = %-44s <- %s  (%s)" % (old[:52], live[old][1][:44], by, why[:90]))
                continue
            if old.startswith("note:"):
                con.execute("UPDATE doc SET stale_note=? WHERE rel=?",
                            (NOTE_FLAG + "%s See %s" % (why.rstrip(".") + ".", keep), rel))
                set_meta(con, "outdated-note:" + rel, facts[old][3])
            else:
                con.execute("UPDATE doc SET superseded_by=? WHERE rel=? AND superseded_by=''", (keep, rel))
            audit(con, "outdated", rel, "superseded by %s: %s" % (keep, why), "model")
        if not dry:
            set_meta(con, "outdated:" + entity, sig)
            con.commit()
    return done


def _still(rel, value):
    """Does the note still say what the model judged? A session may have changed it meanwhile."""
    import capture
    return capture._same(capture._read_fact(os.path.join(MEM_ROOT, rel))[0], value)


def replaced_now(rel, others, quote="", model=claude_json, llm=OUTDATED_MODEL):
    """A fact just learned may end others filed under another label. Ask at once, not tonight.

    What was said comes along, because two labels alone do not tell whether they are one
    price. The session's own reading only names candidates; the same two readings as the
    daily pass decide, over those few facts, and only an older fact can end."""
    import capture
    entity, attribute = rel[5:-3].replace("_", "-").split("--", 1)
    cur, as_of, _h, _e = capture._read_fact(os.path.join(MEM_ROOT, rel))
    live, con = {attribute: (rel, cur, as_of)}, connect()
    for name in others:
        path = capture.fact_path(entity, name.split("/")[-1].strip())
        old, base = capture._read_fact(path), os.path.basename(path)
        row = con.execute("SELECT superseded_by, descr FROM doc WHERE rel=?", (base,)).fetchone()
        if base != rel and old[0] and not said.earlier(as_of, old[1]) and not (row and row[0]) and not (
                row and get_meta(con, "outdated-keep:" + base) == row[1]):
            live[names.key(name.split("/")[-1])] = (base, old[0], old[1])
    con.close()
    if len(live) < 2:
        return []
    try:
        agreed = _outdated_twice(entity, live, None, quote, model, llm)
    except LLMError as exc:
        log_line("memory-curate.log", "ERROR", "replaced %s: %s" % (rel, str(exc)[:160]))
        return []                        # the daily pass will look again
    ended = []
    with MemoryLock():
        con = connect()
        for old, (by, why) in agreed.items():
            if by != attribute or old == attribute or not _still(live[old][0], live[old][1]) or not _still(rel, cur):
                continue
            con.execute("UPDATE doc SET superseded_by=? WHERE rel=? AND superseded_by=''", (rel, live[old][0]))
            audit(con, "outdated", live[old][0], "superseded by %s: %s" % (rel, why), "model")
            ended.append(live[old][0])
        con.commit()
        con.close()
    return ended


def _outdated_twice(entity, live, official, text, model, llm):
    """{old label: (label that is right, why)} named by both readings."""
    rows = sorted(live.items(), key=lambda kv: kv[1][2], reverse=True)
    agreed = {}
    for i in range(0, len(rows), OUTDATED_LINES):
        part, found = rows[i:i + OUTDATED_LINES], []
        if i:                      # the newest facts are what the older ones are judged by
            part = rows[:OUTDATED_LINES // 3] + part
        for order in (part, part[::-1]):
            prompt = OUTDATED % (
                entity,
                "\nTHE OFFICIAL NOTE, written from the real thing. It is right wherever a line disagrees:\n%s\n" % text
                if official else "\nJUST SAID, about the newest line:\n\"%s\"\n" % text if text else "",
                " or the official note" if official else "",
                ', or "OFFICIAL" for the official note' if official else "",
                "\n".join("%s = %s (as of %s)" % (a, f[1], f[2] or "unknown") for a, f in order))
            data = model(prompt, model=llm, timeout=420, system=SYSTEM)
            hits = {}
            for x in (data.get("outdated") or []) if isinstance(data, dict) else []:
                old, by = str(x.get("old") or ""), str(x.get("by") or "")
                try:
                    sure = float(x.get("confidence") or 0) >= OUTDATED_MIN
                except (TypeError, ValueError):
                    sure = False
                right = by == "OFFICIAL" and official or (
                    by in live and by != old and not by.startswith("note:") and not said.earlier(live[by][2], live.get(old, ("", "", "9"))[2]))
                if sure and old in live and right:
                    hits[old] = (by, str(x.get("why") or "")[:160])
            found.append(hits)
            if not hits:
                break
        if len(found) == 2:
            agreed.update({a: found[0][a] for a in found[0] if a in found[1]})
    # Never leave a fact replaced by one that is itself replaced.
    for old in list(agreed):
        by, seen = agreed[old][0], {old}
        while by in agreed and by not in seen:
            seen.add(by)
            by = agreed[by][0]
        if by in seen:
            del agreed[old]
        else:
            agreed[old] = (by, agreed[old][1])
    return agreed


# ---------------------------------------------------------------- model pass


def candidate_pairs(con, limit=None):
    """Memories close enough to each other to be worth a contradiction check.

    Uses the index itself: each memory searches for its own subject and the
    nearest others become candidates. Cheap, and it only ever proposes pairs
    the retriever would actually return together.
    """
    docs = con.execute(
        "SELECT d.rel, d.name, d.kind, d.mtime, "
        "       COALESCE(e.summary,''), COALESCE(e.topics,'') "
        "FROM doc d LEFT JOIN enrich e ON e.hash = d.hash "
        "WHERE d.superseded_by='' ORDER BY d.mtime DESC"
    ).fetchall()
    by_rel = {r[0]: r for r in docs}

    # A pair the user has already ruled on stays ruled on. Without this the sweep
    # re-proposes every dismissed pair on every run, and the review queue fills
    # up with questions that were answered days ago.
    settled = set()
    for (rels,) in con.execute(
            "SELECT rels FROM review WHERE status IN ('dismissed','resolved')"):
        parts = [x.strip() for x in rels.split("|") if x.strip()]
        if len(parts) == 2:
            settled.add(tuple(sorted(parts)))

    # Nor does a pair the model already found fine, until one of the two changes. The
    # sweep starts at the newest notes, so without this the old ones were never reached.
    con.execute("CREATE TABLE IF NOT EXISTS pair_seen (a TEXT, b TEXT, sig TEXT, PRIMARY KEY(a, b))")
    sigs = dict(con.execute("SELECT rel, hash FROM doc"))
    settled.update((a, b) for a, b, sig in con.execute("SELECT a, b, sig FROM pair_seen")
                   if sig == "%s %s" % (sigs.get(a), sigs.get(b)))
    seen, pairs = set(settled), []
    for rel, name, _kind, _mtime, summary, topics in docs:
        probe = " ".join([name.replace("_", " "), summary, topics]).strip()
        if len(probe) < 20:
            continue
        for hit in recall.search(probe, limit=4, floor=2.0):
            other = hit["rel"]
            if other == rel or other not in by_rel:
                continue
            key = tuple(sorted((rel, other)))
            if key in seen:
                continue
            seen.add(key)
            pairs.append((by_rel[key[0]], by_rel[key[1]]))
            if limit and len(pairs) >= limit:
                return pairs
    return pairs


def pair_block(i, a, b):
    def side(tag, row):
        rel, name, kind, mtime, summary, _topics = row
        return "  %s file: %s\n  %s name: %s (%s, updated %s)\n  %s says: %s\n" % (
            tag, rel, tag, name, kind,
            time.strftime("%Y-%m-%d", time.localtime(mtime)), tag,
            (summary or "(no summary)")[:400],
        )
    return "\n--- PAIR %d ---\n%s%s" % (i, side("a", a), side("b", b))


def check_batch(batch, model):
    prompt = PROMPT % len(batch)
    for i, (a, b) in enumerate(batch):
        prompt += pair_block(i, a, b)
    data = claude_json(prompt, model=model, timeout=420, system=SYSTEM)
    if isinstance(data, dict):
        data = data.get("pairs") or data.get("results") or [data]
    out = []
    for obj in data:
        if not isinstance(obj, dict):
            continue
        try:
            idx = int(obj.get("i", -1))
        except (TypeError, ValueError):
            continue
        if not 0 <= idx < len(batch):
            continue
        a, b = batch[idx]
        out.append({
            "a": a[0], "b": b[0],
            "a_mtime": a[3], "b_mtime": b[3],
            "scope": str(obj.get("scope", "partial")).lower().strip(),
            "verdict": str(obj.get("verdict", "")).lower().strip(),
            "current": str(obj.get("current", "")).lower().strip(),
            "why": str(obj.get("why", "")).strip()[:300],
            "confidence": float(obj.get("confidence") or 0),
        })
    return out


def apply_verdict(con, v, dry=False):
    """Return a short action string, or None when nothing is done."""
    if v["verdict"] not in ("contradict", "duplicate"):
        # Judged without a summary is not judged yet.
        ready = all(con.execute("SELECT 1 FROM doc d JOIN enrich e ON e.hash=d.hash WHERE d.rel=? AND e.summary<>''",
                                (r,)).fetchone() for r in (v["a"], v["b"]))
        if not dry and v["verdict"] and ready:
            a, b = sorted((v["a"], v["b"]))
            sig = "%s %s" % tuple((con.execute("SELECT hash FROM doc WHERE rel=?", (r,)).fetchone() or [None])[0] for r in (a, b))
            con.execute("CREATE TABLE IF NOT EXISTS pair_seen (a TEXT, b TEXT, sig TEXT, PRIMARY KEY(a, b))")
            con.execute("INSERT OR REPLACE INTO pair_seen VALUES (?,?,?)", (a, b, sig))
        return None

    keep = drop = None
    if v["current"] == "a":
        keep, drop = v["a"], v["b"]
    elif v["current"] == "b":
        keep, drop = v["b"], v["a"]

    shared_topics, shared_entities = subject_overlap(con, v["a"], v["b"])
    same_subject = shared_topics >= MIN_SHARED_TOPICS or shared_entities >= MIN_SHARED_ENTITIES
    kinds = {r[0] for r in con.execute(
        "SELECT kind FROM doc WHERE rel IN (?,?)", (v["a"], v["b"]))}
    same_class = (len(kinds & RULE_KINDS) in (0, len(kinds))
                  and not (kinds & NEVER_SUPERSEDE_KINDS))
    # Partial overlap is the subtlest failure and it passed every other guard:
    # one note listed SIX open decisions, a newer note resolved exactly one of
    # them, and the model retired the whole list at high confidence. A keeper has
    # to cover everything the loser claims, or five open decisions get buried
    # under a SUPERSEDED label.
    full_scope = v.get("scope") == "full"
    low = (v["confidence"] < MIN_CONFIDENCE or not same_subject
           or not same_class or not full_scope)
    if keep is None or low:
        # Not confident enough to reorder the user's memory on our own.
        if not dry:
            file_review(
                con, v["verdict"], "%s | %s" % (v["a"], v["b"]),
                "%s (confidence %.2f, current=%s, shared topics=%d entities=%d%s)"
                % (v["why"], v["confidence"], v["current"] or "?",
                   shared_topics, shared_entities,
                   ("" if same_class else ", index map or rule-vs-event")
                   + ("" if full_scope else ", PARTIAL scope")))
        return "review  %s <-> %s" % (v["a"], v["b"])

    # Never let the model retire the newer note over the older one; if it wants
    # to, that is a judgement call for the user, not an automatic rewrite.
    keep_mtime = v["a_mtime"] if keep == v["a"] else v["b_mtime"]
    drop_mtime = v["b_mtime"] if keep == v["a"] else v["a_mtime"]
    if drop_mtime > keep_mtime + 86400:
        if not dry:
            file_review(con, v["verdict"], "%s | %s" % (keep, drop),
                        "model wants to retire the NEWER note: %s" % v["why"])
        return "review  newer-loses  %s" % drop

    if not dry:
        con.execute(
            "UPDATE doc SET superseded_by=? WHERE rel=? AND superseded_by=''",
            (keep, drop),
        )
        con.execute(
            "UPDATE doc SET supersedes=? WHERE rel=?", (drop, keep),
        )
        audit(con, v["verdict"], drop,
              "superseded by %s: %s (conf %.2f)" % (keep, v["why"], v["confidence"]),
              "model")
    return "supersede  %s -> %s" % (drop, keep)


# ---------------------------------------------------------------- MEMORY.md


DETAIL_INDEX = "_index/detail-map.md"
TARGET_BYTES = 21000          # 25,000 cap, kept with headroom to grow into
TARGET_LINES = 185            # 200 cap
HARD_LINES, HARD_BYTES = 197, 24500     # a line or two before the loader cuts
REST_LINES, REST_BYTES = 188, 23500     # room for a few days of new pointers
MORE_RULES = "_index/more-rules.md"
LINE_CAP = 165                # a pointer line does not need to be a paragraph


def compact_memory_md(dry=False, verbose=True):
    """Keep MEMORY.md inside the loader's undocumented caps.

    Claude Code loads only the first 200 lines or 25,000 bytes of MEMORY.md,
    whichever comes first, and says nothing useful when it truncates. Past the cap the
    bottom of the file, usually the newest lines, silently never loads.

    This does nothing while the file fits. When it does not, nothing is deleted:
    nested lines and the pointers recall already serves move to _index files that
    retrieval still reaches, and a trimmed pointer keeps its full text there.
    """
    if not os.path.exists(MEMORY_MD):
        return None
    with open(MEMORY_MD, encoding="utf-8") as fh:
        original = fh.read()
    lines = original.split("\n")

    before = (len(lines), len(original.encode("utf-8")))
    # Nothing is at risk while the loader reads the whole file, so nothing is touched.
    if before[0] <= MEMORY_MD_MAX_LINES and before[1] <= MEMORY_MD_MAX_BYTES:
        if verbose:
            print("MEMORY.md  %d lines / %d bytes: fits, nothing to do" % before)
        return before

    kept, moved = [], []
    for line in lines:
        if line.startswith("  - ") or line.startswith("\t- "):
            moved.append(line.strip())
            continue
        kept.append(line)

    def trim(line):
        # Only a pointer line is trimmed: its full text lives in the file it links,
        # and a copy of the whole line goes to the detail map as well.
        if not line.startswith("- [") or len(line) <= LINE_CAP:
            return line
        moved.append(line)
        cut = line[:LINE_CAP]
        space = cut.rfind(" ")
        return (cut[:space] if space > LINE_CAP * 0.6 else cut).rstrip(" ,;-") + " ..."

    kept = [trim(l) for l in kept]

    # Over the HARD limit something has to give, and silence is the worst
    # choice: the loader drops the bottom of the file, which is the newest part.
    # Move the plain rules recall already brings up most by itself: those reach a
    # session when they matter, so carrying them in every session as well buys
    # the least. (Oldest first was tried and picked the foundations.) Rules
    # marked HARD, bold group pointers and links into _index/ stay.
    rules = []
    size = len("\n".join(kept).encode("utf-8"))
    if len(kept) > HARD_LINES or size > HARD_BYTES:
        order = []
        con = connect()
        served = dict(con.execute("SELECT rel, retrieved_n FROM doc"))
        con.close()
        for i, line in enumerate(kept):
            targets = [t for _l, t in INDEX_LINK.findall(line)]
            if (not line.startswith("- [") or not targets or "HARD" in line or "**" in line
                    or any(t.startswith("_index/") for t in targets)):
                continue
            order.append((-min(served.get(t, 0) for t in targets), i))
        drop = set()
        for _n, i in sorted(order):
            if len(kept) - len(drop) <= REST_LINES and size <= REST_BYTES:
                break
            drop.add(i)
            size -= len(kept[i].encode("utf-8")) + 1
        rules = [kept[i] for i in sorted(drop)]
        kept = [l for i, l in enumerate(kept) if i not in drop]
        if rules and not any(MORE_RULES in l for l in kept):
            kept.append("- **More rules**, moved here to keep this file loading: [list](%s); "
                        "recall still brings each one up" % MORE_RULES)

    # Collapse runs of blank lines left behind by the moved bullets.
    squeezed, blank = [], False
    for line in kept:
        if not line.strip():
            if blank:
                continue
            blank = True
        else:
            blank = False
        squeezed.append(line)
    kept = squeezed

    text = "\n".join(kept)
    after = (len(kept), len(text.encode("utf-8")))

    if verbose:
        print("MEMORY.md  %d lines / %d bytes  ->  %d lines / %d bytes"
              % (before[0], before[1], after[0], after[1]))
        print("  caps: %d lines / %d bytes. %s"
              % (MEMORY_MD_MAX_LINES, MEMORY_MD_MAX_BYTES,
                 "FITS" if after[0] <= MEMORY_MD_MAX_LINES and after[1] <= MEMORY_MD_MAX_BYTES
                 else "STILL OVER"))
        print("  %d detail line(s) move to %s" % (len(moved), DETAIL_INDEX))
        for line in rules:
            print("  -> %s: %s" % (MORE_RULES, line[:110]))
    if dry:
        return after

    detail_path = os.path.join(MEM_ROOT, DETAIL_INDEX)
    os.makedirs(os.path.dirname(detail_path), exist_ok=True)
    header = (
        "# Detail map\n\n"
        "Lines moved out of MEMORY.md on %s to keep it inside the length Claude "
        "Code loads (200 lines or 25,000 bytes). Nothing was lost: retrieval "
        "indexes this file and the memories it points at.\n\n"
        % time.strftime("%Y-%m-%d")
    )
    existing = ""
    if os.path.exists(detail_path):
        with open(detail_path, encoding="utf-8") as fh:
            existing = fh.read()
    seen = set(re.findall(r"^- .*$", existing, re.M))
    new_lines = [m for m in moved if m not in seen]
    body = (existing if existing else header) + "\n".join(new_lines) + "\n"
    write_atomic(detail_path, body)
    if rules:
        more_path = os.path.join(MEM_ROOT, MORE_RULES)
        more = ("# More rules\n\nStanding rules moved out of MEMORY.md because Claude Code loads "
                "only its first 200 lines or 25,000 bytes. They still apply.\n\n")
        if os.path.exists(more_path):
            with open(more_path, encoding="utf-8") as fh:
                more = fh.read().rstrip("\n") + "\n"
        write_atomic(more_path, more + "\n".join(
            re.sub(r"\]\((?!_index/|\.\./)", "](../", l) for l in rules if l not in more) + "\n")
    write_atomic(MEMORY_MD, text)

    con = connect()
    audit(con, "compact-index", "MEMORY.md",
          "%d->%d lines, %d->%d bytes, %d detail lines moved"
          % (before[0], after[0], before[1], after[1], len(new_lines)), "deterministic")
    con.commit()
    con.close()
    log_line("memory-curate.log", "COMPACT",
             "%d->%d lines" % (before[0], after[0]),
             "%d->%d bytes" % (before[1], after[1]))
    return after


def check_memory_md():
    """True when MEMORY.md still fits in the loader's window."""
    if not os.path.exists(MEMORY_MD):
        return True, 0, 0
    with open(MEMORY_MD, "rb") as fh:
        raw = fh.read()
    n_lines = raw.count(b"\n") + 1
    ok = n_lines <= MEMORY_MD_MAX_LINES and len(raw) <= MEMORY_MD_MAX_BYTES
    return ok, n_lines, len(raw)


INDEX_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+\.md)\)")


def check_index_links():
    """Index lines in MEMORY.md that point at a memory which no longer exists.

    MEMORY.md is the only thing every session loads, so a pointer into nothing
    is a rule that silently stopped existing. Forty memories were deleted on
    2026-09-13 and any one of them could have been linked here.

    Only the link is checked, never the wording. A hook line is SUPPOSED to read
    differently from the note's description: the hook carries the surprising
    part and the description carries the subject. Measured on the current file,
    a word-overlap test flagged twelve lines and all twelve were correct, so
    that check would be pure noise and is deliberately absent.
    """
    dead = []
    if not os.path.exists(MEMORY_MD):
        return dead
    for n, line in enumerate(open(MEMORY_MD, encoding="utf-8", errors="replace"), 1):
        for label, target in INDEX_LINK.findall(line):
            if not os.path.exists(os.path.join(MEM_ROOT, target)):
                dead.append((n, label.strip(), target))
    return dead


REVIEW_MD = "REVIEW.md"

REVIEW_INTRO = {
    "unverified": ("Memories the world no longer agrees with",
                   "A probe checked what the memory asserts and found a path, branch, PR, "
                   "secret or project that is gone. Recall already labels these; they are "
                   "listed so you can correct or retire them."),
    "contradict": ("Two memories that disagree",
                   "The curator would not pick a winner on its own. Both are live, so both "
                   "can be injected, which is how a rule stops holding."),
    "duplicate":  ("Two memories saying the same thing",
                   "Harmless individually. Each one competes for the four slots a prompt "
                   "gets, so the store gets quieter as these close."),
    "update":     ("Something proposed and never applied",
                   "A capture wanted to change an existing memory. Nothing was written."),
}


def write_review_md(dry=False):
    """Regenerate REVIEW.md from the live queue.

    Nothing regenerated it at first, so for eleven days it described items that
    had already been closed. A queue nobody can see is a queue that only grows.
    """
    con = connect()
    rows = con.execute(
        "SELECT id, kind, rels, detail FROM review WHERE status='open' "
        "ORDER BY kind, id").fetchall()
    con.close()
    body = ["# Needs your call", "",
            "Auto-generated %s. **%d open.**" % (time.strftime("%Y-%m-%d %H:%M"), len(rows)), ""]
    if not rows:
        body += ["Nothing is waiting. Everything the system could settle by itself is closed.", ""]
    else:
        body += ["Everything the system could settle by itself has already been closed.",
                 "Close one with `mem resolve <id>` or `mem dismiss <id>`.", ""]
        by_kind = {}
        for rid, kind, rels, detail in rows:
            by_kind.setdefault(kind, []).append((rid, rels, detail))
        for kind in ("contradict", "duplicate", "update", "unverified"):
            group = by_kind.pop(kind, [])
            if not group:
                continue
            title, why = REVIEW_INTRO.get(kind, (kind, ""))
            body += ["## %s (%d)" % (title, len(group)), "", why, ""]
            for rid, rels, detail in group:
                body.append("- **#%d** `%s`  " % (rid, (rels or "").strip()))
                body.append("  %s" % (detail or "").strip().replace("\n", " ")[:400])
            body.append("")
        for kind, group in by_kind.items():
            body += ["## %s (%d)" % (kind, len(group)), ""]
            for rid, rels, detail in group:
                body.append("- **#%d** `%s`  " % (rid, (rels or "").strip()))
                body.append("  %s" % (detail or "").strip()[:400])
            body.append("")
    text = "\n".join(body)
    if not dry:
        write_atomic(os.path.join(MEM_ROOT, REVIEW_MD), text)
    return len(rows)


# ---------------------------------------------------------------- driver


def run(limit=400, model="haiku", workers=4, batch_size=6, dry=False, verbose=True):
    if not dry:
        with MemoryLock():                  # facts another machine still filed under an old name
            moved = capture.fold_names()
        if moved and verbose:
            print("names: %d fact note(s) moved to the name in use" % moved)
    recall.build_index()
    con = connect()
    t0 = time.time()

    compact_memory_md(dry=dry, verbose=verbose)
    dups = pass_duplicates(con, dry)
    flagged, cleared = pass_staleness(con, dry)
    orphans = pass_orphans(con, dry)
    if not dry:
        con.commit()
    if verbose:
        print("deterministic: %d duplicate set(s), %d newly stale, %d cleared, %d orphan rows"
              % (len(dups), len(flagged), len(cleared), orphans))
        for rel, note in flagged[:6]:
            print("   stale  %s  (%s)" % (rel, note))

    # Check what the memories claim against what is actually true. Extraction
    # is incremental and hash-keyed; running the probes costs nothing.
    try:
        verify.extract(limit=60, verbose=False)
        verify.run(verbose=verbose)
    except Exception as exc:
        if verbose:
            print("verification pass skipped: %s" % str(exc)[:120])

    outdated = pass_outdated(con, dry=dry)
    if verbose:
        print("outdated facts: %d marked" % outdated)

    pairs = candidate_pairs(con, limit=limit)
    if verbose:
        print("model pass: %d candidate pair(s)" % len(pairs))
    if not pairs:
        con.close()
        return

    batches = [pairs[i:i + batch_size] for i in range(0, len(pairs), batch_size)]
    actions, checked, failed = [], 0, 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(check_batch, b, model): b for b in batches}
        for fut in as_completed(futures):
            try:
                verdicts = fut.result()
            except LLMError as exc:
                failed += 1
                log_line("memory-curate.log", "ERROR", str(exc)[:200])
                continue
            checked += len(verdicts)
            with MemoryLock():
                c = connect()
                for v in verdicts:
                    act = apply_verdict(c, v, dry)
                    if act:
                        actions.append(act)
                c.commit()
                c.close()

    con.close()
    # The queue is only useful if the user can see it, so REVIEW.md is
    # regenerated whenever the queue moves.
    try:
        n_open = write_review_md(dry=dry)
        if verbose:
            print("REVIEW.md: %d open item(s)" % n_open)
    except Exception as exc:
        log_line("memory-curate.log", "REVIEW-MD-FAILED", str(exc)[:160])
    log_line("memory-curate.log", "RUN", "pairs=%d" % checked,
             "actions=%d" % len(actions), "failed=%d" % failed,
             "%.0fs" % (time.time() - t0))
    if verbose:
        print("checked %d pair(s), %d action(s), %d batch failure(s), %.0fs%s"
              % (checked, len(actions), failed, time.time() - t0,
                 "  [DRY RUN]" if dry else ""))
        for a in actions[:25]:
            print("   " + a)


def main():
    ap = argparse.ArgumentParser(prog="curate.py")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("run")
    p.add_argument("--limit", type=int, default=400)
    p.add_argument("--model", default="haiku")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--batch", type=int, default=6)
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("stale")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("compact")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("outdated", help="facts replaced under another label")
    p.add_argument("subject", nargs="?")
    p.add_argument("--model", default=OUTDATED_MODEL)
    p.add_argument("--limit", type=int, default=OUTDATED_SUBJECTS)
    p.add_argument("--dry-run", action="store_true")

    sub.add_parser("check")

    p = sub.add_parser("review")
    p.add_argument("--all", action="store_true")

    p = sub.add_parser("audit")
    p.add_argument("--n", type=int, default=40)

    p = sub.add_parser("undo")
    p.add_argument("rel")

    for verb in ("resolve", "dismiss"):
        p = sub.add_parser(verb)
        p.add_argument("ids", nargs="+", type=int)
        p.add_argument("--note", default="")

    args = ap.parse_args()

    if args.cmd == "run":
        run(limit=args.limit, model=args.model, workers=args.workers,
            batch_size=args.batch, dry=args.dry_run)
        return 0

    if args.cmd == "outdated":
        recall.build_index()
        con = connect()
        n = pass_outdated(con, llm=args.model, limit=args.limit, only=args.subject, dry=args.dry_run)
        con.close()
        print("%d fact(s) %s outdated" % (n, "would be marked" if args.dry_run else "marked"))
        return 0

    if args.cmd == "stale":
        con = connect()
        dups = pass_duplicates(con, args.dry_run)
        flagged, cleared = pass_staleness(con, args.dry_run)
        orphans = pass_orphans(con, args.dry_run)
        if not args.dry_run:
            con.commit()
        con.close()
        print("%d duplicate set(s), %d stale, %d cleared, %d orphans%s"
              % (len(dups), len(flagged), len(cleared), orphans,
                 "  [DRY RUN]" if args.dry_run else ""))
        for rel, note in flagged:
            print("   %s  %s" % (rel, note))
        return 0

    if args.cmd == "compact":
        with MemoryLock():
            compact_memory_md(dry=args.dry_run)
        return 0

    if args.cmd == "check":
        ok, n_lines, n_bytes = check_memory_md()
        print("MEMORY.md: %d lines, %d bytes -> %s" % (
            n_lines, n_bytes, "fits" if ok else "TRUNCATED, run `curate.py compact`"))
        dead = check_index_links()
        if dead:
            print("dead index links: %d (a rule that stopped existing)" % len(dead))
            for n, label, target in dead:
                print("   line %-4d %-38s -> %s" % (n, label[:38], target))
        else:
            print("index links: every pointer resolves")
        return 0 if (ok and not dead) else 1

    if args.cmd == "review":
        con = connect()
        q = "SELECT id, ts, kind, rels, detail, status FROM review"
        if not args.all:
            q += " WHERE status='open'"
        q += " ORDER BY ts DESC LIMIT 60"
        rows = con.execute(q).fetchall()
        con.close()
        if not rows:
            print("review queue is empty")
            return 0
        for rid, ts, kind, rels, detail, status in rows:
            print("#%-4d %s  %-11s %-8s %s" % (
                rid, time.strftime("%Y-%m-%d", time.localtime(ts)), kind, status, rels))
            print("      %s" % detail)
        return 0

    if args.cmd == "audit":
        con = connect()
        rows = con.execute(
            "SELECT ts, action, target, detail, actor FROM audit "
            "ORDER BY ts DESC LIMIT ?", (args.n,)).fetchall()
        con.close()
        for ts, action, target, detail, actor in rows:
            print("%s  %-14s %-12s %s" % (
                time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)), action, actor, target))
            if detail:
                print("      %s" % detail)
        if not rows:
            print("no audit entries yet")
        return 0

    if args.cmd in ("resolve", "dismiss"):
        # `resolve` means the conflict was real and has been dealt with.
        # `dismiss` means it was not a conflict at all. Both close the item and
        # both leave an audit row, because a wrongly dismissed contradiction is
        # exactly the kind of thing that needs to be findable later.
        with MemoryLock():
            con = connect()
            for rid in args.ids:
                row = con.execute("SELECT rels FROM review WHERE id=?", (rid,)).fetchone()
                if not row:
                    print("#%d not found" % rid)
                    continue
                status = "resolved" if args.cmd == "resolve" else "dismissed"
                con.execute("UPDATE review SET status=? WHERE id=?", (status, rid))
                audit(con, "review-" + args.cmd, row[0], args.note, "user")
                print("#%-3d %-9s %s" % (rid, status, row[0][:70]))
            con.commit()
            con.close()
        try:
            print("REVIEW.md: %d open item(s) left" % write_review_md())
        except Exception:
            pass
        return 0

    if args.cmd == "undo":
        with MemoryLock():
            con = connect()
            keep_as_is(con, args.rel)
            cur = con.execute(
                "UPDATE doc SET superseded_by='', stale_note='' WHERE rel LIKE ?",
                ("%" + args.rel + "%",))
            audit(con, "undo", args.rel, "flags cleared by hand", "user")
            con.commit()
            n = cur.rowcount
            con.close()
        print("cleared flags on %d memory file(s)" % n)
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
