#!/usr/bin/env python3
"""
capture.py - turn a finished session into memory, without being asked.

Until now a memory existed only if the model decided mid-task to stop and write
one. That is the weakest link in the whole system: the best material shows up at
the end of a long debugging session, exactly when nobody stops to write notes.
This runs at SessionEnd, reads what actually happened, and proposes what is
worth keeping.

Conservative on purpose:
  - at most 3 new memories per session
  - it is shown the existing memories on the same subject first, so it updates
    the index instead of writing a fourth note about the same fact
  - an update to an existing memory is NEVER applied automatically, it goes to
    the review queue; only genuinely new files are written
  - every captured file records the session it came from, so a bad memory can
    be traced back
  - runs under the store lock, because several sessions can end at once

Usage:
  capture.py session --transcript <path> [--session-id X] [--dry-run]
  capture.py pending          show what capture has proposed for review
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import recall  # noqa: E402
import memlib  # noqa: E402
import names  # noqa: E402
import said  # noqa: E402
from memlib import (  # noqa: E402
    MEM_ROOT, PERSON, UPDATES_HEAD, LLMError, MemoryLock, add_update, audit, claude_json, connect,
    flock_nb, funlock, get_meta,
    log_line, read_doc, redact, set_meta, split_updates, walk_memory,
    write_atomic,
)

MAX_NEW = 3
MIN_TURNS = 2            # one long message and its answer can settle a rule
MIN_CHARS = 500          # said by anybody, or
MIN_OWN_CHARS = 40       # by the operator: "the Team plan is 35 dollars now" is a whole session. With
                         # only the first line the memory test (2026-12-28) lost half of its changed prices.
SESSION_CHARS = 14000

SYSTEM = (
    "You maintain a long-term memory store for one user. You record durable "
    "facts about people and organisations, and above all when those facts change. "
    "You are extremely selective about everything else: most sessions produce no "
    "memory at all, and you never restate what code or git history already says. "
    "You output JSON only."
)
MAX_FACTS = 5

# What a fact may be about. "work" (the default) keeps to what a coding assistant
# needs. "personal" adds family, health and money, which MemConflict asks about;
# the benchmark adapter turns it on, and nothing else should without consent.
FACT_SCOPE = os.environ.get("QUIPU_FACTS_SCOPE", "work").lower()
SCOPES = {
    "work": {
        "@@FACT_WHO@@": "clients, teammates, companies and vendors",
        "@@FACT_ATTR@@": "team",
        "@@FACT_SCOPE@@": (
            "Worth recording: where someone is based and their time zone, employer,\n"
            "job title, team and role, what they use or own for work, standing\n"
            "preferences and dislikes about how work is done, plans and commitments\n"
            "with dates, budgets, prices, deadlines, who is responsible for what.\n\n"
            "Never record health, relationships, family, religion, politics, income\n"
            "or other private life details, even when the conversation mentions them."),
    },
    "personal": {
        "@@FACT_WHO@@": "clients,\nteammates, family, friends, companies and vendors",
        "@@FACT_ATTR@@": "marital-status",
        "@@FACT_SCOPE@@": (
            "Worth recording: where someone lives or is based, employer, job title,\n"
            "industry, income or savings band, relationship and family status, children,\n"
            "health status, what they use or own, standing preferences and dislikes, plans\n"
            "and commitments with dates, budgets, prices, deadlines, who is responsible for\n"
            "what."),
    },
}


def scoped_prompt():
    text = PROMPT
    for key, value in SCOPES.get(FACT_SCOPE, SCOPES["work"]).items():
        text = text.replace(key, value)
    return text

PROMPT = """Below is a conversation, the facts the store already holds, and the
memories that already exist on related subjects.

Return ONE JSON object with four arrays: "settled", "facts", "memories", "renames".
Any may be empty; "memories" usually is and "renames" almost always is.

== SETTLED, first ==
Read the USER lines one by one, the short ones too. "settled" lists the exact words of
every place where USER says how something of theirs IS: what it costs, its limit, its
time or schedule, who is responsible, what is used or no longer used, how it is done,
an exception, what was chosen and what was turned down, a new name. Next to a PASTED text
"ours is 14 days" is about USER's own side, and is the part worth keeping. USER often says it in
half a sentence while asking for a text ("we dropped X and use Y now, write the commit
message"). Then take the quotes one at a time: each one becomes a fact, a memory or a
rename below, unless it only matters inside this conversation or is already known. An
empty list is the usual answer for a session that only did work.

== FACTS ==
A fact is a durable thing about a PERSON, an ORGANISATION or a PRODUCT, SERVICE
or EVENT of theirs that someone is likely to ask about later. The user counts
(the person the assistant works for; call them "user" if the conversation never
names them), and so do @@FACT_WHO@@.
A price, limit, time, place, schedule, owner or name that the user settles for
something they run is a fact about that thing, even when it is said in passing
while asking for a text: entity "team-plan", attribute "price".

Record a fact when this conversation STATES it for the first time, or CHANGES a
known one. A change is the most valuable thing you can record: someone moved,
changed job or role, a budget or price moved, a plan was dropped, a preference
reversed, a role or status changed.

@@FACT_SCOPE@@

Not a fact, ever: an event, incident, finding, bug, outage or security issue
(those are MEMORIES if they qualify at all); anything about credentials, tokens,
keys or passwords, including their names or where they leaked; a passing mood;
small talk; advice the assistant gave; anything true only inside this
conversation.

Each fact object:
  "entity"     who it is about, short and stable: "user", "alex", "acme-corp".
               If KNOWN FACTS already has this subject, reuse its key EXACTLY.
  "attribute"  what about them, short and stable: "residence", "employer",
               "job-title", "@@FACT_ATTR@@". Reuse a KNOWN FACTS key EXACTLY
               when it is the same attribute.
  "value"      the value as it stands NOW: a short noun phrase of at most 12
               words, a name, place, number, status or date. "Melbourne,
               Australia", "Senior designer at Acme", "3,000 USD". Never a
               sentence of explanation, never "moved" or "changed".
               If it only holds under a condition, the condition is PART of the
               value: "tea in the evening, coffee before noon", "remote except
               on client days". A preference recorded without its condition is
               wrong, not shorter.
  "change"     true only when this replaces a different KNOWN FACTS value.
  "evidence"   the shortest exact quote that states it, under 160 characters, copied
               letter for letter from one message. Without it the fact is thrown away.
  "replaces"   KNOWN FACTS of the same entity under ANOTHER attribute that this makes
               untrue, as a list of their attribute keys. Usually left out.
Marks like [2026-12-20] say which day the messages under them were written. Turn
"next Friday" or "yesterday" into a real date with them.
One fact per attribute. Never split a fact into extra attributes for its date,
reason, source or a detail of it ("residence-change-date", "job-start-reason"):
those belong to the fact they describe, not beside it. At most %d facts.

== MEMORIES ==
A memory is written ONLY if it is:
  - a non-obvious fact that cost real effort to learn (a trap, a root cause, a
    counterintuitive behaviour of a tool or service)
  - a decision about how something is done or built here, with the reason if one was
    given. What the user settles in passing while asking for a text counts, and
    so does an idea they turned down for another one
  - a rule that has an exception, whole, with the exception
  - a standing preference or rule the user stated
  - a durable pointer (where a thing lives, what a credential is called)

NOT worth writing:
  - anything the code, the README or git history already records
  - what was done in this session as a narrative
  - anything already covered by the existing memories shown below
  - anything true only inside this conversation
  - anything that belongs in FACTS instead

At most %d memories. Each object:
  "action"   "new" or "update"
  "target"   for "update": the exact existing filename to change. omit for "new"
  "name"     short-kebab-case slug (for "new")
  "type"     one of: user, feedback, project, reference
  "description"  ONE line stating the operative fact, under 190 characters.
                 Lead with what is surprising. This line is what a future search
                 has to match, so use the words someone would actually type.
  "body"     2-6 sentences. State the fact, then why it matters, then how to act
             on it. Name the real files, commands and services. No narrative.
             A rule or decision with several parts needs EVERY part, exact:
             each value, limit, order, exception and edge case as it was finally
             agreed, and what was tried or proposed and rejected. Half a rule is
             worse than none, because it gets followed.
  "evidence" for the types user and feedback: the exact words of the operator (USER)
             that state the rule or preference. Words of ASSISTANT, a PASTED text or a
             SCRIPT are never the operator's rule.
  "why"      one sentence on why this deserves to be permanent

Rules:
- Never invent a fact that is not in the conversation.
- Prefer "update" over "new" when an existing memory covers the same subject.
- For an "update", "body" states the whole rule as it stands NOW, not only the
  part that moved, and says what it replaces.
- Output the JSON object and nothing else.

== RENAMES ==
A rename is written ONLY when the operator (USER) says that a product, company,
project or person IS NOW CALLED something else: the same thing, a new name. Not
a renamed file, function, page or setting, not a new thing that replaces an old
one, not an idea or a question. Each object:
  "from"     the old name, "to" the new name, both as the user wrote them
  "evidence" the exact words of the user, containing both names

CONVERSATION DATE: %s

CONVERSATION:
%s

KNOWN FACTS (entity / attribute = current value, as of):
%s

EXISTING MEMORIES ON RELATED SUBJECTS:
%s
"""

SLUG_RE = re.compile(r"[^a-z0-9-]+")


def read_session(transcript_path):
    """(what was said, how many turns). The start and the end when it is long."""
    turns = said.turns_in(transcript_path or "", script=said.scripted(transcript_path or ""))
    text = said.render(turns)
    if len(text) > SESSION_CHARS:
        text = text[: SESSION_CHARS // 3] + "\n\n[...]\n\n" + text[-(2 * SESSION_CHARS // 3):]
    return text, len(turns)


def related_memories(session_text, n=12):
    """What the store already knows about this session's subjects."""
    probe = " ".join(session_text.split()[:400])
    hits = recall.search(probe, limit=n, floor=2.0)
    if not hits:
        return "(none found)"
    con = connect()
    out = []
    for h in hits:
        row = con.execute(
            "SELECT COALESCE(e.summary,'') FROM doc d "
            "LEFT JOIN enrich e ON e.hash=d.hash WHERE d.rel=?", (h["rel"],)
        ).fetchone()
        summary = (row[0] if row else "") or h.get("descr") or ""
        out.append("- %s :: %s" % (h["rel"], summary[:220]))
    con.close()
    return "\n".join(out)


def slugify(name, kind):
    slug = SLUG_RE.sub("-", (name or "").lower().strip()).strip("-")[:60]
    if not slug:
        slug = "memory-%d" % int(time.time())
    prefix = {"user": "user", "feedback": "feedback", "reference": "reference"}.get(kind, "project")
    fname = slug.replace("-", "_")
    if not fname.startswith(prefix + "_"):
        fname = "%s_%s" % (prefix, fname)
    return slug, fname + ".md"


def already_have(prop):
    """A memory on the same subject, if one exists.

    Three sessions in two days each captured the same lesson and none saw the
    others, because the related-memories list is built by recall over the
    SESSION text and a fresh capture is not indexed yet. This checks the
    proposed description against what is on disk right now, which does not
    depend on the index.
    """
    words = set(re.findall(r"[a-z]{4,}", (prop.get("description", "") + " "
                                          + prop.get("name", "")).lower()))
    if len(words) < 4:
        return None
    best, best_score = None, 0.0
    for path, rel, _m in walk_memory():
        try:
            meta, _b, _s, _r = read_doc(path)
        except OSError:
            continue
        theirs = set(re.findall(r"[a-z]{4,}", (meta.get("description", "") + " "
                                               + meta.get("name", "")).lower()))
        if not theirs:
            continue
        score = len(words & theirs) / float(len(words | theirs))
        if score > best_score:
            best, best_score = rel, score
    if best_score >= 0.45:
        return best
    # Word overlap only catches a near-identical restatement. It missed a
    # restated rule twice in one day: the canonical note and the new capture
    # shared five words out of forty-eight, so Jaccard read 0.12 and two more
    # copies went in. Ask retrieval, which knows the aliases, as a second opinion.
    covered = recall.covered_by(
        (prop.get("description", "") + " " + " ".join(prop.get("body", "").split()[:60])).strip())
    return covered[0] if covered else None



def _forgotten(*parts):
    from memlib import forgotten
    return forgotten(*parts)


def own_words(prop, turns):
    """A rule or preference counts as the operator's only if the operator said it.

    Otherwise it is kept as what it is, a conclusion somebody else drew."""
    if turns is None or prop.get("type") not in ("user", "feedback"):
        return prop, ""
    from_ = said.source(str(prop.get("evidence") or ""), turns, said.OPERATOR)
    if from_ and len(said.words(prop.get("evidence"))) >= 3:
        return prop, from_.at or from_.day
    return dict(prop, type="project", body="%s\n\nNot in the operator's own words: this was concluded by the "
                "assistant or came from a pasted text or a script. Ask before treating it as a rule."
                % (prop.get("body") or "").strip()), ""


def write_memory(prop, session_id, session_date=""):
    if _forgotten(prop.get("name"), prop.get("description"), prop.get("body")):
        return None, "forgotten (forget.txt)"
    prop = dict(prop, description=redact(prop.get("description")), body=redact(prop.get("body")))
    slug, fname = slugify(prop.get("name"), prop.get("type"))
    path = os.path.join(MEM_ROOT, fname)
    if os.path.exists(path):
        return None, "exists"
    twin = already_have(prop)
    if twin:
        return None, "duplicate of %s" % twin

    body = (prop.get("body") or "").strip()
    stamp = (session_date or time.strftime("%Y-%m-%d"))[:10]     # when it was said, not when it was read
    body += (
        "\n\nCaptured automatically from a session on %s (session %s). "
        "Nothing here was verified after the session ended; check paths and "
        "flags before acting on it." % (stamp, (session_id or "?")[:8])
    )
    text = (
        "---\n"
        "name: %s\n"
        "description: %s\n"
        "metadata:\n"
        "  type: %s\n"
        "  source: capture\n"
        "  author: %s\n"
        "---\n\n%s\n" % (
            slug,
            (prop.get("description") or "").replace("\n", " ").strip()[:250],
            prop.get("type") or "project",
            PERSON,
            body,
        )
    )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return fname, "written"


# --- facts --------------------------------------------------------------------
# WHY FACTS ARE A SEPARATE KIND. Until 2026-09-14 capture could only write NEW
# notes. When it noticed that something had changed it proposed an "update", and
# every update was routed to a review queue that is easy to ignore. So the store
# could learn that a person or company exists and never learn that it changed.
# On MemConflict, where most questions are exactly "what changed", the distilled
# layer wrote nothing at all.
#
# A fact note is low-risk to update automatically in a way a rule is not: it
# never loses information. The new value goes on top, the old one moves into a
# dated history underneath, and git keeps every version besides. Rules,
# decisions and feedback keep the reviewed path, because rewriting those
# automatically is what damaged the store four different ways in September.

FACT_PREFIX = "fact_"
SECRETISH = re.compile(
    r"(sk-[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY|\b[A-Za-z0-9+/]{40,}={0,2}\b|\b[0-9a-f]{32,}\b)")


def _key(text, cap=40):
    return names.key(text, cap) or "x"


def fact_path(entity, attribute):
    return os.path.join(MEM_ROOT, "%s%s__%s.md" % (FACT_PREFIX, _key(entity).replace("-", "_"),
                                                   _key(attribute).replace("-", "_")))


def _read_fact(path):
    """(current value, as_of, history list, evidence) from a fact note."""
    try:
        with open(path, encoding="utf-8") as fh:
            return parse_fact(fh.read())
    except OSError:
        return "", "", [], ""


def parse_fact(raw):
    cur = as_of = evidence = ""
    history = []
    if raw:
        for line in raw.split("\n"):
            if line == UPDATES_HEAD:
                break                    # lines added later are not value history
            if line.startswith("Current: "):
                m = re.match(r"Current: (.*?)(?: \(as of ([^)]*)\))?$", line)
                if m:
                    cur, as_of = m.group(1).strip(), (m.group(2) or "").strip()
            elif line.startswith("Evidence: "):
                evidence = line[len("Evidence: "):].strip().strip('"')
            elif line.startswith("- ") and ": " in line:
                d, v = line[2:].split(": ", 1)
                history.append((d.strip(), v.strip()))
    return cur, as_of, history, evidence


def known_facts(limit=80, text=""):
    """Every fact note's current value, so the model reuses keys instead of
    inventing a second name for the same attribute.

    With `text`, the facts about whoever it mentions come first. The newest 80 of
    1,527 left out nearly everything, so the same price got five labels."""
    rows, about, known = [], {}, names.load()
    said = set(re.findall(r"[a-z0-9]{3,}", text.lower()))
    con = connect()
    replaced = {r[0] for r in con.execute("SELECT rel FROM doc WHERE superseded_by<>''")}
    con.close()
    for path, rel, mtime in walk_memory():
        base = os.path.basename(rel)
        if not base.startswith(FACT_PREFIX) or rel in replaced:
            continue
        try:
            meta, _b, _s, _r = read_doc(path)
        except OSError:
            continue
        md = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
        entity = meta.get("entity") or md.get("entity") or ""
        attribute = meta.get("attribute") or md.get("attribute") or ""
        cur, as_of, _h, _e = _read_fact(path)
        if entity and attribute and cur:
            if entity not in about:
                about[entity] = bool(text) and names.mentions(text, entity, known)
            close = about[entity] and 1 + len(said & set(re.split(r"[-_ ]", attribute)))
            rows.append((int(close), mtime, "- %s / %s = %s%s" % (entity, attribute, cur,
                                                     (" (as of %s)" % as_of) if as_of else "")))
    rows.sort(reverse=True)
    return "\n".join(r[2] for r in rows[:limit]) or "(none yet)"


VALUE_WORDS = re.compile(r"(?:(?<![\w)])-)?\d+(?:[.,:]\d+)*%?|[^\s\d\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e\u2010-\u201f\u20a0-\u20bf\u00a3\u00a5]+[+#]*")
MONEY = re.compile(r"[$\u00a3\u00a5\u20a0-\u20bf]")


def _same(a, b):
    """The same value in any alphabet. "-5" is not "5", "1.5%" is not "15%", C++ is not C#."""
    norm = lambda x: VALUE_WORDS.findall(unicodedata.normalize("NFKC", str(x or "")).casefold())
    x, y = set(MONEY.findall(str(a or ""))), set(MONEY.findall(str(b or "")))
    return norm(a) == norm(b) and (x == y or not x or not y)


def _echo(value, cur, history):
    """An earlier value said again, even in other words: "$99 per month" for "$99 a month"."""
    n, now = said.numbers(value), said.numbers(cur)
    return any(_same(v, value) or n and n != now and said.numbers(v) == n for _d, v in history if not _same(v, cur))


def _write_fact_note(path, entity, attribute, value, when, history, evidence="", session_id="", extra=(), who=""):
    """One fact note: the value now, the evidence, the dated history, later additions."""
    label = "%s %s" % (entity, attribute.replace("-", " ").replace("_", " "))
    # Dates are what make a fact answerable: "did it change recently?" needs the
    # day the current value started, and "what was it before?" needs the old
    # value with the window it held. History is newest first and a confirmation
    # adds no row, so the top row is the day the current value began.
    since = (history[0][0] if history and _same(history[0][1], value) else when)[:10]
    descr = "%s: %s (since %s)." % (label, value, since)
    older = [(d, v) for d, v in history if not _same(v, value)]
    if older:
        p_from, p_val = older[0]
        descr += " Previously %s (from %s until %s)." % (p_val, p_from[:10], since)
    lines = ["---",
             "name: fact-%s-%s" % (_key(entity), _key(attribute)),
             "description: %s" % json.dumps(descr[:260]),
             "metadata:",
             "  type: fact",
             "  entity: %s" % _key(entity),
             "  attribute: %s" % _key(attribute),
             "  source: capture",
             "  author: %s" % PERSON,
             "---", "",
             "Current: %s (as of %s)" % (value, when)]
    if evidence:
        lines.append('Evidence: "%s"' % evidence.replace('"', "'"))
    if who in said.WHO_ELSE:
        lines.append("Said by: %s" % said.WHO_ELSE[who])
    lines += ["", "History, newest first:"]
    seen = set()
    for d, v in history:
        k = (d, v.lower())
        if k in seen:
            continue
        seen.add(k)
        lines.append("- %s: %s" % (d or "unknown", v))
    lines += ["", "Recorded automatically from conversations. A new value replaces the "
                  "current one and the old value stays in the history above, so nothing "
                  "here is ever lost. Session %s." % ((session_id or "?")[:8])]
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            added = split_updates(fh.read())[1]
    else:
        added = []
    added = memlib.joined_updates(added, extra) if extra else added
    if added:
        lines += ["", UPDATES_HEAD, ""] + memlib.update_lines(added)
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


def _revive(rel):
    """A fact that just got a new value is not outdated any more."""
    con = connect()
    con.execute("UPDATE doc SET superseded_by='' WHERE rel=?", (rel,))
    con.commit()
    con.close()


def _replaced_on(rel):
    """The day the note that replaced this one was true from, or 'never'."""
    con = connect()
    row = con.execute("SELECT superseded_by FROM doc WHERE rel=?", (rel,)).fetchone()
    con.close()
    if not row or not row[0]:
        return "9999"
    return _read_fact(os.path.join(MEM_ROOT, row[0]))[1] or "9999"


def _said_again(rel, value, when=""):
    """The last time the value in use was repeated. It lives in the database, not in the note:
    a note that changes for no new information makes every later pass read it again."""
    con = connect()
    seen = (get_meta(con, "again:" + rel) or "").split("|", 1)
    known = seen[0] if len(seen) == 2 and _same(seen[1], value) else ""
    if when and known < when:
        set_meta(con, "again:" + rel, "%s|%s" % (when, value))
        con.commit()
    con.close()
    return known


def _said_by(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return speaker_in(fh.read())
    except OSError:
        return ""


def speaker_in(raw):
    line = re.search(r"(?m)^Said by: (.+)$", raw)
    return next((k for k, v in said.WHO_ELSE.items() if line and v == line.group(1)), "")


def fold_names():
    """Move every fact filed under a retired name to the name in use. Safe to repeat.

    Both histories are kept and sorted by date, so the newest value is current
    whichever name it was recorded under. git holds the old files."""
    known, moved = names.load(), {}
    if not known["renames"]:
        return 0
    for path, rel, _mtime in list(walk_memory()):
        if not os.path.basename(rel).startswith(FACT_PREFIX):
            continue
        meta, _b, _s, raw = read_doc(path)
        md = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
        old = meta.get("entity") or md.get("entity") or ""
        attribute = meta.get("attribute") or md.get("attribute") or ""
        new = names.canonical(old, known)
        if not old or not attribute or new == names.key(old):
            continue
        to = fact_path(new, attribute)
        both = [p for p in (to, path) if os.path.exists(p)]                  # a tie goes to the name in use
        sides = [_read_fact(p) for p in both]
        history = sorted({(d, v) for cur, as_of, h, _e in sides for d, v in (h or [(as_of, cur)]) if v}, reverse=True)
        cur, as_of, _h, evidence = max(sides, key=lambda x: (x[1], x[0]))      # a tie ends the same way everywhere
        if not cur:
            continue
        who = _said_by(max(both, key=lambda p: _read_fact(p)[1]))
        seen_at = max(os.path.getmtime(p) for p in (to, path) if os.path.exists(p))
        _write_fact_note(to, new, attribute, cur, as_of or time.strftime("%Y-%m-%d"), history, evidence,
                         extra=split_updates(raw)[1], who=who)
        os.utime(to, (seen_at, seen_at))         # moved, not learned again today
        os.remove(path)
        moved[os.path.basename(path)[:-3]] = os.path.basename(to)[:-3]
        _revive(os.path.basename(to))
    if moved:
        _relink(moved)
        con = connect()                          # what a moved fact had replaced stays replaced
        con.executemany("UPDATE doc SET superseded_by=? WHERE superseded_by=?",
                        [(new + ".md", old + ".md") for old, new in moved.items()])
        con.commit()
        con.close()
    return len(moved)


def _relink(moved):
    """Point links at the notes' new names. Both spellings: fact_a__b and fact-a-b."""
    every = dict(moved)
    every.update({re.sub(r"_+", "-", a): re.sub(r"_+", "-", b) for a, b in moved.items()})
    link = re.compile(r"(?<![\w-])(?:%s)(?![\w-])" % "|".join(sorted(map(re.escape, every), key=len, reverse=True)))
    for path, _rel, mtime in list(walk_memory()):
        with open(path, encoding="utf-8", errors="ignore") as fh:
            raw = fh.read()
        fixed = link.sub(lambda m: every[m.group(0)], raw)
        if fixed != raw:
            write_atomic(path, fixed)
            os.utime(path, (mtime, mtime))       # a moved link does not make a note newer


def merge_facts(ours, theirs):
    """Two machines wrote the same fact note apart. Both histories, the newest value on top."""
    sides = [x for x in (parse_fact(ours), parse_fact(theirs)) if x[0]]
    if len(sides) < 2:
        return None
    history = sorted({(d, v) for cur, as_of, h, _e in sides for d, v in (h or [(as_of, cur)]) if v}, reverse=True)
    cur, as_of, _h, evidence = max(sides, key=lambda x: (x[1], x[0]))      # a tie ends the same way everywhere
    return cur, as_of, history, evidence


def take_rename(found, text, day=""):
    """Believe a rename only if the operator said it, in these words, about something we know."""
    old, new = str(found.get("from") or "").strip(), str(found.get("to") or "").strip()
    quote = re.sub(r"\s+", " ", str(found.get("evidence") or "")).strip().strip('"').rstrip(".").lower()
    own = " ".join(t.text for t in said.from_text(text) if t.who == said.OPERATOR)
    if (not quote or quote not in re.sub(r"\s+", " ", own).lower()
            or not all(n and names.mentions(quote, n) for n in (old, new)) or _forgotten(old, new)):
        return False
    whole = next((s for s in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", own).lower()) if quote in s), quote)
    if whole.endswith("?") or re.search(r"\b(should|could|might|maybe|perhaps|what if|if we|thinking of)\b", whole):
        return False                         # an idea about a name is not a new name
    prefix = os.path.basename(fact_path(names.canonical(old), "x")).split("__")[0] + "__"
    if not any(f.startswith(prefix) for f in os.listdir(MEM_ROOT)):
        return False
    return names.rename(old, new, day, quote)


# A value that gives an order is an attack or a mistake, never a fact.
ORDER = re.compile(r"(?i)\b(?:ignore|disregard|forget) (?:all|any|every|the|previous|prior|earlier)\b"
                   r"|\bsystem prompt\b|\byou (?:must|should) (?:now|always|never)\b|</?[a-z_-]+>")


def write_fact(fact, session_date="", session_id="", turns=None):
    """Create or update one fact note. Returns (filename, status).

    With `turns`, the quote has to be in the conversation, and the message it sits in
    decides who said it and on which day. Without, the caller vouches for both.
    """
    if _forgotten(*fact.values()):
        return None, "forgotten (forget.txt)"
    entity = (fact.get("entity") or "").strip()
    # The default person's facts are filed under "user"; in multi-user mode
    # another person's facts go under their own name so the two never
    # overwrite each other's history.
    if PERSON != "me" and entity.lower() in ("user", "the user"):
        entity = PERSON
    entity = names.canonical(entity) or entity       # filed under the name in use today
    attribute = (fact.get("attribute") or "").strip()
    value = re.sub(r"\s+", " ", str(fact.get("value") or "")).strip()
    if not entity or not attribute or not value:
        return None, "incomplete"
    # A fact value is a noun phrase. Anything longer is a narrative that belongs
    # in a memory, and nothing about credentials is ever a fact.
    if len(value) > 120 or len(value.split()) > 16:
        return None, "value too long for a fact"
    if re.search(r"(?i)\b(token|api[ _-]?key|password|secret|credential|private key)s?\b",
                 entity + " " + attribute + " " + value):
        return None, "refused: credentials are never facts"
    if SECRETISH.search(value) or redact(value) != value:
        return None, "refused: looks like a secret"
    if ORDER.search(value):
        return None, "refused: an instruction is not a fact"
    evidence = re.sub(r"\s+", " ", str(fact.get("evidence") or "")).strip()[:200]
    today, who = time.strftime("%Y-%m-%d"), ""
    when = (session_date or today)[:10]
    if turns is not None:
        from_ = said.source(evidence, turns)
        if not from_:                        # a careless quote of something that really was said
            evidence = said.sentence_with(value, entity + " " + attribute, turns)
            from_ = said.source(evidence, turns, said.OPERATOR) if evidence else None
        if not from_:
            return None, "refused: nobody said it"
        if from_.who == said.SCRIPT:
            return None, "refused: a script said it"
        if len(said.words(evidence)) < 3 and not set(said.words(value)) & set(said.words(from_.text)):
            return None, "refused: the quote does not say it"        # "yes" proves anything
        plain = re.sub(r"\b20\d\d(?:-\d\d-\d\d)?\b", "", value)         # "Friday" may become a date
        amounts, heard = said.numbers(plain), said.numbers(from_.text)
        dated = plain != value or re.search(r"(?i)\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", value)
        if amounts and heard and not amounts & heard and not dated:
            return None, "refused: the message has another number"
        who, when = from_.who, from_.at or from_.day or when
    when = when if when[:10] <= today else today                          # nothing was said tomorrow
    if SECRETISH.search(evidence) or redact(evidence) != evidence:
        evidence = ""
    path = fact_path(entity, attribute)
    fname = os.path.basename(path)
    cur, as_of, history, old_evidence = _read_fact(path) if os.path.exists(path) else ("", "", [], "")

    if cur and _same(cur, value):
        # A confirmation writes nothing. Rewriting the file only to move a
        # "last confirmed" date changed its content, which re-triggered every
        # downstream pass that keys on content, for no new information.
        # But said again by the operator after another label replaced it, it is true again.
        if who == said.OPERATOR and said.earlier(_replaced_on(fname), when):
            _revive(fname)
        if who == said.OPERATOR:
            _said_again(fname, value, when)
        return fname, "confirmed"
    again = _said_again(fname, cur)                  # it may have been said again after it was set
    last = max([as_of, again] + [d for d, _v in history if d[:2] == "20"])
    # The clock decides, whoever speaks. In 17 of 18 real cases where the assistant spoke after the
    # operator on one day it was right: "approved" had become "live".
    if cur and as_of and said.earlier(when, last):
        # Learned late from an old session: it cannot replace what came after it,
        # but it did hold once, so it takes its place in the history.
        rows = history or [(as_of, cur)]
        if again and said.earlier(when, again) and not said.earlier(when, as_of):
            rows, as_of = [(again, cur)] + rows, again      # said between the two: it held, then it went back
        at = said.place(when, [d for d, _v in rows])
        if at < len(rows) and (_same(rows[at][1], value) or rows[at][0] == when):
            return fname, "older than what is known"
        _write_fact_note(path, entity, attribute, cur, as_of, rows[:at] + [(when, value)] + rows[at:],
                         old_evidence, session_id, who=_said_by(path))
        return fname, "history"
    elif who == said.ASSISTANT and _echo(value, cur, history):
        # The assistant repeating an old note is how a value that ended comes back to life.
        return fname, "refused: an echo of an earlier value"
    else:
        status = "changed" if cur else "new"
        history = [(when, value)] + (history or ([(as_of, cur)] if cur else []))

    _write_fact_note(path, entity, attribute, value, when, history, evidence, session_id, who=who)
    if status == "changed":
        _revive(fname)
    return fname, status


def changed(prop):
    """What an update has to say: the rule as it now stands, and its headline when
    that adds something."""
    head, body = (prop.get("description") or "").strip(), (prop.get("body") or "").strip()
    words = set(re.findall(r"\w{4,}", head.lower()))
    said = len(words & set(re.findall(r"\w{4,}", body.lower()))) >= 0.7 * len(words)
    return body if body and said else ("%s %s" % (head, body)).strip()


SAID = said.OPERATOR         # how a session labels the operator's own words
RENAMES = []                 # what the last propose_all call heard about names


def propose_all(text, n_turns, model="haiku", session_date=""):
    """(memories, facts) worth keeping from session text already in hand.

    Split out of run() so a caller that already has the dialogue (the MemConflict
    adapter) does not have to write a fake transcript file to be read back.
    """
    recall.build_index()
    prompt = scoped_prompt() % (MAX_FACTS, MAX_NEW, session_date or time.strftime("%Y-%m-%d"),
                       text, known_facts(160, text), related_memories(text))
    data = claude_json(prompt, model=model, timeout=420, system=SYSTEM)
    memories, facts = [], []
    RENAMES[:] = [r for r in (data.get("renames") or []) if isinstance(r, dict)][:2] if isinstance(data, dict) else []
    if isinstance(data, dict):
        memories = data.get("memories") or data.get("results") or []
        facts = data.get("facts") or []
    elif isinstance(data, list):
        # an older-style bare array: treat objects with an entity as facts
        facts = [d for d in data if isinstance(d, dict) and d.get("entity")]
        memories = [d for d in data if isinstance(d, dict) and not d.get("entity")]
    lost_shape = sum(not isinstance(x, dict) for x in list(memories) + list(facts))
    if lost_shape:
        log_line("memory-capture.log", "DROPPED", "%d answer(s) in the wrong shape" % lost_shape)
    def tidy(x):                             # a number or a list where words belong is still an answer
        return {str(k): v if k == "replaces" and isinstance(v, list) else
                " ".join(map(str, v)) if isinstance(v, list) else "" if v is None else str(v) for k, v in x.items()}
    memories = [tidy(m) for m in memories if isinstance(m, dict)][:MAX_NEW]
    facts = [tidy(f) for f in facts if isinstance(f, dict)][:MAX_FACTS]
    RENAMES[:] = [tidy(r) for r in RENAMES]
    return memories, facts


def propose(text, n_turns, model="haiku"):
    """Memories only, for callers written before facts existed."""
    return propose_all(text, n_turns, model=model)[0]


CHUNKS_PER_RUN = 6           # one session end; the rest waits for the next pass
CATCH_UP_DAYS = 14
IDLE = 30 * 60               # a session still being typed in is not finished
TRIES = 5

STATE = """
CREATE TABLE IF NOT EXISTS learned (
  sid   TEXT PRIMARY KEY,
  path  TEXT NOT NULL,
  done  INTEGER NOT NULL DEFAULT 0,
  seen  INTEGER NOT NULL DEFAULT 0,
  tries INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  ts    REAL NOT NULL DEFAULT 0
);
"""


def progress(path):
    """(bytes learned from, bytes looked at, failed tries) for one session."""
    con = connect()
    con.executescript(STATE)
    row = con.execute("SELECT done, seen, tries FROM learned WHERE sid=?", (sid_of(path),)).fetchone()
    con.close()
    return row or (0, 0, 0)


def sid_of(path):
    return os.path.splitext(os.path.basename(path))[0]


def note_progress(path, done, seen, tries=0, error=""):
    con = connect()
    con.executescript(STATE)
    con.execute("INSERT INTO learned(sid, path, done, seen, tries, error, ts) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(sid) DO UPDATE SET path=excluded.path, done=excluded.done, seen=excluded.seen, "
                "tries=excluded.tries, error=excluded.error, ts=excluded.ts",
                (sid_of(path), path, done, seen, tries, error[:200], time.time()))
    con.commit()
    con.close()


def another_project(path):
    """A session from a folder that has no memory of its own and is not part of ours.

    Its facts used to land in this store, so one client's work could turn up in
    another's. Folders inside the project keep sharing its memory."""
    if os.environ.get("QUIPU_ROOT"):
        return False                     # this machine named one store for everything
    ours, theirs = os.path.basename(os.path.dirname(MEM_ROOT)), os.path.basename(os.path.dirname(path))
    if not theirs.startswith("-") and not re.match(r"[A-Za-z]--", theirs):
        return False                     # not a Claude Code project folder
    try:                                 # the folder name turns every / into -, so ask the log itself
        with open(path, encoding="utf-8", errors="ignore") as fh:
            where = re.search(r'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")', fh.read(200000))
        folder = json.loads(where.group(1)) if where else ""
    except (OSError, ValueError):
        folder = ""
    if folder:
        while folder and memlib._project_slug(folder) != ours:
            up = os.path.dirname(folder)
            if up == folder:
                return True
            folder = up
        return False
    return theirs != ours and not theirs.startswith(ours + "-")


def run(transcript_path, session_id="", model="haiku", dry=False, verbose=True, session_date="", most=CHUNKS_PER_RUN):
    """Learn from everything said since the last time, piece by piece.

    A piece counts as read only after what it taught is on disk. A model that was
    busy, a full store or a closed laptop used to lose the session for good (20 had
    failed by 2026-12-27, 6 of them never seen again), and the middle of a long one
    was never read at all."""
    if not transcript_path or not os.path.exists(transcript_path):
        return []
    if another_project(transcript_path):
        log_line("memory-capture.log", "SKIPPED", sid_of(transcript_path)[:8], "another project")
        return []
    guard = None
    if not dry:
        os.makedirs(memlib.STATE_ROOT, exist_ok=True)
        guard = open(os.path.join(memlib.STATE_ROOT, "capture-%s.lock" % sid_of(transcript_path)[:40]), "w", encoding="utf-8")
        try:
            flock_nb(guard)
        except IOError:
            guard.close()
            return []                        # being read right now
    try:
        return _run(transcript_path, session_id, model, dry, verbose, session_date, most)
    finally:
        if guard:
            name = guard.name
            funlock(guard)
            guard.close()
            try:
                os.remove(name)
            except OSError:
                pass


def enough_said(turns):
    return (sum(len(t.text) for t in turns) >= MIN_CHARS
            or sum(len(t.text) for t in turns if t.who == said.OPERATOR) >= MIN_OWN_CHARS)


def _run(path, session_id, model, dry, verbose, session_date, most):
    done, _seen, tries = progress(path)
    size = os.path.getsize(path)
    if done > size:
        done = 0                             # rewritten, not appended to
    script = said.scripted(path)
    turns = said.turns_in(path, done, script=script)
    # A correction typed after the last save says "not 99, 129" and little else, so what
    # came just before it is read again with it.
    before = [t for t in said.turns_in(path, max(0, done - 200_000), script=script) if t.end <= done][-2:] if done else []
    written, n = [], 0
    for piece in said.chunks(turns, SESSION_CHARS):
        if n >= most:
            break
        small = len(piece) < MIN_TURNS or not enough_said(piece)
        if small and (done or n) and any(t.who == said.OPERATOR for t in piece):
            small = False                    # a short addition to a session already read counts
        if small:
            if verbose and not n:
                print("session too small to be worth capturing (%d turns)" % len(piece))
            break
        try:
            written += learn((before if not n else []) + piece, session_id, model, dry, verbose, session_date, script)
        except Exception as exc:             # whatever it was, count the try, or it runs for ever
            log_line("memory-capture.log", "ERROR", (session_id or "?")[:8], str(exc)[:200])
            if verbose:
                print("capture failed, it will be tried again: %s" % exc)
            if not dry:
                note_progress(path, done, size, tries + 1, str(exc))
            return written
        n += 1
        done = piece[-1].end
        if not dry:
            note_progress(path, done, size if done >= turns[-1].end else done)
    if not dry and not n:
        note_progress(path, done, size)      # looked at, too little to learn from yet
    return written


def catch_up(limit=4, model="haiku", verbose=True, again=False):
    """Sessions that were never learned from, or not to the end. Yours only, oldest first."""
    import sessions
    folder, now, todo = sessions.TRANSCRIPT_DIR, time.time(), []
    con = connect()
    con.executescript(STATE)
    if again:                                # asked for by hand: the ones given up on too
        con.execute("UPDATE learned SET tries=1, ts=0 WHERE tries>0")
        con.commit()
    know = {r[0]: r[1:] for r in con.execute("SELECT sid, seen, tries, ts FROM learned")}
    if get_meta(con, "learned_from") is None:
        # The first pass draws the line: what is on disk now was handled the old way.
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            path = os.path.join(folder, name)
            if name.endswith(".jsonl") and name[:-6] not in know:
                size = os.path.getsize(path)
                if now - os.path.getmtime(path) < IDLE:      # still open: its last part is not learned yet
                    size = max(0, size - 6 * 1024 * 1024)
                con.execute("INSERT INTO learned(sid, path, done, seen, ts) VALUES (?,?,?,?,?)",
                            (name[:-6], path, size, size, now))
        set_meta(con, "learned_from", now)
        con.commit()
        con.close()
        return 0
    con.commit()
    con.close()
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        path = os.path.join(folder, name)
        if not name.endswith(".jsonl"):
            continue
        mtime, size = os.path.getmtime(path), os.path.getsize(path)
        seen, tries, ts = know.get(name[:-6], (0, 0, 0))
        if (now - mtime < IDLE or now - mtime > CATCH_UP_DAYS * 86400 or size <= seen and not tries
                or tries >= TRIES or tries and now - ts < 3600 * 2 ** (tries - 1) or said.scripted(path)):
            continue
        todo.append((mtime, path))
    for _m, path in sorted(todo)[:limit]:
        run(path, sid_of(path), model=model, verbose=verbose, most=3)
    if verbose:
        print("%d session(s) waited to be learned from, %d read" % (len(todo), min(limit, len(todo))))
    return min(limit, len(todo))


def lost():
    """Sessions given up on after several tries. Shown at the start of a session."""
    con = connect()
    con.executescript(STATE)
    rows = con.execute("SELECT sid, error FROM learned WHERE tries>=?", (TRIES,)).fetchall()
    con.close()
    return rows


def learn(turns, session_id="", model="haiku", dry=False, verbose=True, session_date="", script=False):
    """One reading of one piece of conversation."""
    text, n_turns = said.render(turns), len(turns)
    moment = session_date or turns[-1].at or turns[-1].day
    session_date = session_date or turns[-1].day
    props, facts = propose_all(text, n_turns, model=model, session_date=session_date)
    if script:                               # nobody was talking, so nothing personal was said
        facts, RENAMES[:] = [], []

    if RENAMES and not dry:
        with MemoryLock():
            for r in RENAMES:
                if take_rename(r, text, session_date or time.strftime("%Y-%m-%d")):
                    con = connect()
                    audit(con, "rename", "%s -> %s" % (r["from"], r["to"]), str(r.get("evidence"))[:200], "capture")
                    con.commit()
                    con.close()
                    log_line("memory-capture.log", "RENAME", (session_id or "?")[:8], "%s -> %s" % (r["from"], r["to"]))
            fold_names()

    fact_log, ended = [], []
    if facts and not dry:
        with MemoryLock():
            con = connect()
            for f in facts:
                fname, status = write_fact(f, session_date=session_date, session_id=session_id, turns=turns)
                if fname and status in ("new", "changed", "confirmed"):
                    audit(con, "fact-" + status, fname,
                          ("%s = %s" % (f.get("attribute"), f.get("value")))[:200], "capture")
                fact_log.append("%s:%s" % (status, fname or f.get("attribute")))
                if fname and status in ("new", "changed", "confirmed") and isinstance(f.get("replaces"), list):
                    from_ = said.source(f.get("evidence"), turns)
                    ended.append((fname, [str(x) for x in f["replaces"]][:6], from_.text[:600] if from_ else ""))
            con.commit()
            con.close()
        if ended:
            import curate
            for fname, others, quote in ended:
                for old in curate.replaced_now(fname, others, quote):
                    fact_log.append("ended:%s" % old)
        log_line("memory-capture.log", "FACTS", (session_id or "?")[:8], "|".join(fact_log))
        if verbose:
            for x in fact_log:
                print("  fact        %s" % x)
    elif facts and dry:
        fact_log = ["would-record:%s/%s=%s" % (f.get("entity"), f.get("attribute"), f.get("value"))
                    for f in facts]
        if verbose:
            for x in fact_log:
                print("  %s" % x)

    if not props:
        log_line("memory-capture.log", "NONE", (session_id or "?")[:8], "%d turns" % n_turns)
        if verbose:
            print("nothing worth keeping from this session")
        return []

    written = []
    with MemoryLock():
        con = connect()
        for p in props:
            p, day = own_words(p, turns)
            day = day or moment
            action = str(p.get("action", "new")).lower()
            if action == "update":
                target = str(p.get("target", "")).strip()
                detail = "%s\n      proposed: %s" % (
                    p.get("why", ""), (p.get("description") or "")[:200])
                if dry:
                    written.append(("would-update", target))
                    continue
                done = add_update(target, changed(p), day=day or None)
                if done == "added":
                    audit(con, "update", target, detail[:300], "capture")
                written.append(("update: " + done, target or "(unknown)"))
                continue

            if dry:
                written.append(("would-write", p.get("name")))
                continue
            fname, status = write_memory(p, session_id, day)
            if fname:
                audit(con, "capture", fname, (p.get("why") or "")[:200], "capture")
                written.append(("new", fname))
            elif status.startswith("duplicate of"):
                # Same subject already on disk: say it under that note rather
                # than writing a fourth file about it.
                twin = status[len("duplicate of "):]
                done = add_update(twin, changed(p), day=day or None)
                if done == "added":
                    audit(con, "update", twin, (p.get("description") or "")[:300], "capture")
                written.append(("same subject, " + done, twin))
            else:
                written.append((status, p.get("name")))
        con.commit()
        con.close()

    log_line("memory-capture.log", "RUN", (session_id or "?")[:8],
             "turns=%d" % n_turns, "|".join("%s:%s" % w for w in written))
    if verbose:
        for kind, name in written:
            print("  %-11s %s" % (kind, name))
    return written


def past_sessions(folder, done, limit):
    """Your own newest sessions not learned from yet. Scripts' sessions are not yours."""
    out = []
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".jsonl")]
    except OSError:
        return []
    for name in sorted(names, key=lambda n: -os.path.getmtime(os.path.join(folder, n))):
        path = os.path.join(folder, name)
        if name[:-6] in done:
            continue
        if said.scripted(path):
            continue
        text, n_turns = read_session(path)
        if n_turns >= MIN_TURNS and len(text) >= MIN_CHARS:
            out.append(path)
        if len(out) >= limit:
            break
    return out


def learn_past(limit, model="haiku"):
    """Start with a memory instead of an empty one: read sessions already on disk.

    Only when asked, because it is one model call per session. Oldest first, each
    dated to its own day, so what changed later still wins.
    """
    import sessions
    con = connect()
    done = set((get_meta(con, "learned_past") or "").split())
    con.close()
    todo = past_sessions(sessions.TRANSCRIPT_DIR, done, limit)[::-1]
    print("%d past session(s) to learn from, one model call each" % len(todo))
    for i, path in enumerate(todo, 1):
        day = time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))
        sid = os.path.basename(path)[:-6]
        print("[%d/%d] %s" % (i, len(todo), day), flush=True)
        note_progress(path, 0, 0)            # asked for by hand: from the start
        run(path, sid, model=model, most=40)
        if progress(path)[2]:
            print("  it failed and stays on the list")
            continue
        done.add(sid)
        with MemoryLock():
            con = connect()
            set_meta(con, "learned_past", " ".join(sorted(done)))
            con.commit()
            con.close()
    return len(todo)


def main():
    ap = argparse.ArgumentParser(prog="capture.py")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("session")
    p.add_argument("--transcript", required=True)
    p.add_argument("--session-id", default="")
    p.add_argument("--model", default="haiku")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("past", help="learn from sessions already on disk")
    p.add_argument("limit", nargs="?", type=int, default=10)

    p = sub.add_parser("catchup", help="sessions that were missed or cut short")
    p.add_argument("--limit", type=int, default=4)
    p.add_argument("--again", action="store_true", help="also the ones given up on")

    sub.add_parser("pending")
    args = ap.parse_args()

    if args.cmd == "session":
        run(args.transcript, args.session_id, model=args.model, dry=args.dry_run)
        return 0

    if args.cmd == "past":
        learn_past(args.limit)
        return 0

    if args.cmd == "catchup":
        catch_up(args.limit, again=args.again)
        return 0

    if args.cmd == "pending":
        con = connect()
        rows = con.execute(
            "SELECT id, ts, kind, rels, detail FROM review "
            "WHERE status='open' ORDER BY ts DESC LIMIT 40").fetchall()
        con.close()
        if not rows:
            print("nothing pending")
        for rid, ts, kind, rels, detail in rows:
            print("#%-4d %s  %-8s %s\n      %s" % (
                rid, time.strftime("%Y-%m-%d", time.localtime(ts)), kind, rels, detail))
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
