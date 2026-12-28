#!/usr/bin/env python3
"""
said.py - who said it, on which day, and did they really say it.

A memory is only as good as its source. A check of a real store
found facts dated by the day a chat was SAVED (55 of 271 were two or more days
late), scripts read as if they were the operator, and quotes nobody had checked.
So the model no longer decides any of that. It proposes a fact with a quote, and
this file finds the quote in the conversation: the message it sits in says who
and when, and a quote that is not there means no fact.
"""

import datetime
import difflib
import json
import os
import re
import unicodedata
from collections import Counter, namedtuple

from hosts import turn_of

Turn = namedtuple("Turn", "who day text end at", defaults=("",))      # at = "2026-12-27 14:03"

OPERATOR, ASSISTANT, PASTED, SCRIPT = "USER", "ASSISTANT", "PASTED", "SCRIPT"
WHO_ELSE = {ASSISTANT: "the assistant", PASTED: "a text that was pasted in", SCRIPT: "a script"}
TURN_CHARS = 2500
MESSAGE_CHARS = 40000        # of one message; past that its start and its end

PASTE = re.compile(r"<pasted_content\b[^>]*>(.*?)(?:</pasted_content[^>]*>|\Z)", re.S)
# A paste that opens like mail, a reply or a page is somebody else talking.
FORWARDED = re.compile(r"(?im)\b(?:hereby|hereinafter|the parties|terms and conditions)\b|^\s*(?:from|to|cc|subject|sent|reply-to)\s*:|^\s*>|\bunsubscribe\b"
                       r"|^\s*(?:dear|hi|hello|hey)\s+[^\n,]{1,40},\s*$")
DICTATION_CHARS = 2500


def scripted(path):
    """True when a program started this session, so nobody was typing.

    The first line that names its entry point decides. It can stand behind the whole first
    message: 20,000 characters were not enough for programs that open with 400,000."""
    if os.environ.get("QUIPU_HEADLESS"):
        return False
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for n, line in enumerate(fh):
                if n > 200:
                    break
                if '"entrypoint"' not in line:
                    continue
                try:
                    entry = json.loads(line).get("entrypoint")     # its own, not one inside a pasted log
                except (ValueError, AttributeError):
                    continue
                if entry:
                    return str(entry).startswith("sdk")
    except OSError:
        pass
    return False


def split_paste(text):
    """[(who, text)] for one typed message. Pasted text beside own words is not own words.

    A message that is only a paste is usually dictation, so it counts as the operator
    unless it looks like mail or is very long.
    """
    pasted = [p.strip() for p in PASTE.findall(text) if p.strip()]
    own = PASTE.sub(" ", text).strip()
    if not pasted:
        return [(OPERATOR, own)]
    if len(re.findall(r"\w", own)) < 3:
        whole = "\n\n".join(pasted)
        return [(OPERATOR if len(whole) < DICTATION_CHARS and not FORWARDED.search(whole) else PASTED, whole)]
    return [(OPERATOR, own)] + [(PASTED, p) for p in pasted]


def minute_of(stamp, fallback=""):
    """The local day and minute of a log line's timestamp."""
    try:
        when = datetime.datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S")
        return when.replace(tzinfo=datetime.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return fallback


def earlier(a, b):
    """Was `a` said before `b`? Two times on one day are compared by the minute; when one of
    them is only a day, the same day is not earlier."""
    n = min(len(a), len(b))
    return a[:n] < b[:n]


def place(when, days):
    """Where `when` belongs in a list that runs newest first: right under the last one said later."""
    return max([i + 1 for i, d in enumerate(days) if earlier(when, d)] or [0])


def turns_in(path, start=0, script=False):
    """Every spoken turn after byte `start`. A half-written last line waits for next time."""
    out, end = [], start
    try:
        fallback = datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()
    except OSError:
        return out
    with open(path, "rb") as fh:
        fh.seek(start)
        for raw in fh:
            if not raw.endswith(b"\n"):
                try:
                    json.loads(raw.decode("utf-8", "ignore"))      # the last line of a finished file
                except ValueError:
                    break
            end += len(raw)
            if b'"user"' not in raw and b'"assistant"' not in raw:
                continue
            try:
                row = json.loads(raw.decode("utf-8", "ignore"))
            except ValueError:
                continue
            said = turn_of(row) if isinstance(row, dict) else None
            if not said:
                continue
            at = minute_of(row.get("timestamp"), fallback)
            parts = [(ASSISTANT, said[1])] if said[0] == "assistant" else split_paste(said[1])
            for who, text in parts:
                text = re.sub(r"<([a-z][a-z_-]*)\b[^>]*>.*?</\1>", " ", text, flags=re.S)
                text = re.sub(r"\s+", " ", text).strip()
                if len(text) >= 15 or (who == OPERATOR and len(text) >= 2):
                    if len(text) > MESSAGE_CHARS:
                        text = text[:MESSAGE_CHARS // 2] + " [...] " + text[-MESSAGE_CHARS // 2:]
                    who = SCRIPT if script and who == OPERATOR else who
                    while text:                  # a long message is several turns, never a cut one
                        cut = len(text) if len(text) <= TURN_CHARS else text.rfind(" ", 1, TURN_CHARS)
                        cut = cut if cut > 0 else TURN_CHARS
                        out.append(Turn(who, at[:10], text[:cut].strip(), end, at))
                        text = text[cut:].strip()
    return out


def render(turns):
    """The conversation as the model reads it, with a mark where a new day starts."""
    out, day = [], None
    for t in turns:
        if t.day != day:
            day = t.day
            out.append("[%s]" % day)
        out.append("%s: %s" % (t.who, t.text))
    return "\n\n".join(out)


def from_text(text, day=""):
    """The same turns, for a caller that only has the text."""
    out = []
    for block in (text or "").split("\n\n"):
        mark = re.match(r"\[(\d{4}-\d\d-\d\d)\]$", block.strip())
        who = re.match(r"([A-Z]+): ", block)
        if mark:
            day = mark.group(1)
        elif who:
            out.append(Turn(who.group(1), day, block[who.end():], 0))
        elif out:
            last = out.pop()
            out.append(Turn(last.who, last.day, last.text + " " + block, last.end, last.at))
    return out


def chunks(turns, size):
    """Turns in pieces that fit one reading, each with the end of the one before it."""
    piece, used = [], 0
    for t in turns:
        # Two turns from one log line stay together: progress is counted in whole lines.
        if used + len(t.text) > size and piece and piece[-1].end != t.end:
            yield piece
            piece = piece[-2:] if sum(len(x.text) for x in piece[-2:]) < size // 3 else piece[-1:]
            used = sum(len(x.text) for x in piece)
            if used + len(t.text) > size:
                piece, used = [], 0
        piece.append(t)
        used += len(t.text)
    if piece:
        yield piece


def words(text):
    return re.findall(r"\d+(?:[.,]\d+)*|\w+(?:'\w+)*", unicodedata.normalize("NFKC", text or "").casefold().replace("\u2019", "'"))


NOT = {"not", "never", "no", "cannot", "without", "stop", "don't", "doesn't", "didn't", "isn't", "aren't", "won't",
       "can't", "wasn't", "shouldn't"}
TURNING = NOT | {"always", "only", "except", "unless", "on", "off", "before", "after", "instead"}


def numbers(text):
    """Whole numbers: 5,000 and 5k are 5000, and 4,000 is not."""
    out = set()
    for n, k in re.findall(r"(?<![\w.])(\d+(?:[.,]\d+)*)(k\b)?", re.sub(r"[$\u20ac\u00a3]", " ", (text or "").lower())):
        n = re.sub(r",(?=\d{3}(?!\d))", "", n).replace(",", ".")
        try:
            out.add("%g" % (float(n) * (1000 if k else 1)))
        except ValueError:
            out.add(n)
    return out


def sentence_with(value, about, turns):
    """The operator's own sentence that holds this whole value and names what it is about,
    or ''. Plain code looks, so a wrong quote does not lose a fact that really was said.
    One place only, and none with a "not" in it: that one may be turning the value down."""
    want, topic = set(words(value)), {w for w in words(about) if len(w) > 3}
    found = []
    for t in turns:
        if t.who == OPERATOR and want:
            for s in re.split(r"(?<=[.!?;,])\s+|\n+", t.text):
                w = set(words(s))
                if want <= w and topic & w and not NOT & w:
                    found.append(s.strip()[:200])
    return found[0] if len(set(found)) == 1 else ""


def source(quote, turns, who=None):
    """The turn a quote comes from, or None when nobody said it.

    The operator's own words win over an echo of them, then the latest wins. A few
    words may differ, because a model tidies a quote; an invented one shares far less.
    """
    parts = [words(p) for p in re.split(r"\.{3,}|\u2026|\[\.*\]", quote or "")]
    parts = [p for p in parts if p]
    n = sum(map(len, parts))
    if not n:
        return None
    pool = [t for t in turns if who is None or t.who == who]
    order = sorted(range(len(pool)), key=lambda i: (pool[i].who == OPERATOR, i), reverse=True)
    said = {i: words(pool[i].text) for i in order}
    for i in order:
        flat = " %s " % " ".join(said[i])
        if all(" %s " % " ".join(p) in flat for p in parts):
            before = flat[:flat.index(" %s " % " ".join(parts[0]))].split()[-2:]
            if not NOT & set(before):            # "will not move" is no proof of "move"
                return pool[i]
            said[i] = []
    if n < 5:
        return None
    want = Counter(w for p in parts for w in p)
    for i in (j for j in order if said[j]):
        for at in range(0, max(1, len(said[i]) - n + 1), max(1, n // 3)):
            near = said[i][at:at + n + n // 2 + 2]
            if sum((want & Counter(near)).values()) < 0.85 * n:
                continue
            quoted = [w for p in parts for w in p]
            same = [b for b in difflib.SequenceMatcher(None, quoted, near, False).get_matching_blocks() if b.size]
            a, b = same[0], same[-1]             # what differs between the first and last shared word
            odd = Counter(quoted)
            odd.subtract(near[a.b:b.b + b.size])
            if not any(c and (w in TURNING or w[0].isdigit()) for w, c in odd.items()):
                return pool[i]
    return None
