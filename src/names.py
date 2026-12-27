#!/usr/bin/env python3
"""
names.py - what a thing is called now, and what it was called before.

Facts are filed under a name. When a product was renamed, everything recorded
under the old name stayed "current" for weeks, because nothing connected the two.
So the store keeps one small list of renames, shared by every
machine, and every reader and writer asks it first. The old name keeps working.

  names.py                          every rename, and every official note
  names.py rename "Old" "New"       from now on they are one thing
  names.py official NAME NOTE.md    this note is right when another one disagrees
  names.py alike                    names that may be one person or company
  names.py different "A" "B"        they are two, stop suggesting it
"""

import json
import os
import re
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memlib  # noqa: E402


def path():
    return os.path.join(memlib.MEM_ROOT, ".shared", "names.json")


def key(name, cap=0):
    """A short file-safe name. Two different names never share one.

    Letters a file name cannot carry (another alphabet, C++ against C#, the end of a
    very long name) used to be dropped, so two people with names in another alphabet became one
    note. What is dropped now leaves a short mark of the full name behind."""
    full = re.sub(r"[\u2010-\u201f\u2026\u00b7\u2122\u00ae]", " ", unicodedata.normalize("NFKC", str(name or "")).casefold()).strip()
    plain = "".join(c for c in unicodedata.normalize("NFKD", full) if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    lost = not plain.isascii() or re.search(r"\w[+#]", plain) or (cap and len(slug) > cap)
    if not lost:
        return slug
    mark = memlib.hashlib.sha1(" ".join(re.findall(r"[^\s_.,;:/'\"()&!?-]+", full)).encode("utf-8")).hexdigest()[:6]
    return ("%s-%s" % (slug[:cap - 7].strip("-") if cap else slug, mark)).strip("-")


def load():
    try:
        with open(path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    return {"renames": data.get("renames") or {}, "official": data.get("official") or {},
            "different": data.get("different") or []}


def _save(data):
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    memlib.write_atomic(path(), json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def canonical(name, data=None):
    """The key a thing goes by today."""
    renames, k, seen = (data or load())["renames"], key(name), set()
    while k in renames and k not in seen:
        seen.add(k)
        k = renames[k]["to"]
    return k


def before(name, data=None):
    """Every earlier name of a thing, as people wrote it."""
    data = data or load()
    now = canonical(name, data)
    return sorted(r.get("said") or old for old, r in data["renames"].items()
                  if old != now and canonical(old, data) == now)


def rename(old, new, since="", evidence=""):
    """Join two names. False when there is nothing to join."""
    data = load()
    a, b = key(old), key(new)
    if not a or not b or a == b or (canonical(a, data) == b and b not in data["renames"]):
        return False
    data["renames"].pop(b, None)           # renamed back: the name in use never points away
    data["renames"][a] = {"to": b, "said": old.strip(), "now": new.strip(),
                          "since": since or time.strftime("%Y-%m-%d"), "evidence": evidence[:200]}
    if a in data["official"]:
        data["official"].setdefault(b, data["official"].pop(a))
    _save(data)
    return True


def official(name, rel):
    data = load()
    data["official"][canonical(name, data)] = rel
    _save(data)


def shown(k, data):
    """A key the way people write it."""
    return next((r["now"] for r in data["renames"].values() if key(r.get("now")) == k), k.replace("-", " "))


def _words(name):
    parts = re.findall(r"[^\W_]+[+#]*", str(name or ""))
    return re.compile(r"(?<![^\W_])%s(?![^\W_])" % r"[\W_]*".join(map(re.escape, parts)), re.I)


def renamed_in(text, data=None):
    """[(old name as written, name today)] for every retired name a text uses."""
    data = data or load()
    out = []
    for old, r in sorted(data["renames"].items()):
        now = canonical(old, data)
        if old != now and len(old) > 3 and _words(old).search(text or ""):
            out.append((r.get("said") or old, shown(now, data)))
    return out


def today(text, data=None):
    """The same words with every retired name replaced by the one in use."""
    data = data or load()
    for old in data["renames"]:
        now = canonical(old, data)
        if old != now and len(old) > 3:
            text = _words(old).sub(lambda _m, n=shown(now, data): n, text or "")
    return text


def mentions(text, entity, data=None):
    data = data or load()
    return any(_words(n).search(text) for n in [entity] + before(entity, data) if key(n))


def label(text, data=None):
    """' [Old is now called new]' for a note that still uses a retired name."""
    hits = renamed_in(text, data)
    return " [%s]" % "; ".join("%s is now called %s" % h for h in hits) if hits else ""


def subjects():
    """{name key: how many facts} for everyone the store has facts about."""
    out = {}
    for f in os.listdir(memlib.MEM_ROOT) if os.path.isdir(memlib.MEM_ROOT) else []:
        m = re.match(r"fact_(.+?)__.+\.md$", f)
        if m:
            k = m.group(1).replace("_", "-")
            out[k] = out.get(k, 0) + 1
    return out


# Words that say what a thing is, not which one. "Blue Door Cafe" and "Cafe Shop" share none.
KINDS = set("inc llc ltd co corp company group agency app the and of for restaurant cafe bakery burger pizza "
            "com net org shop menu logo brand website site bot team user".split())


def alike(found=None):
    """Pairs that may be one name: [(a, b, why)]. Only ever a suggestion.

    The same words in another order, or a first name when exactly one full name has it.
    Joining two people by mistake mixes their facts, so nothing here joins anything."""
    found, data = found if found is not None else subjects(), load()
    ruled = {tuple(sorted(p)) for p in data["different"]}
    parts = {k: [w for w in k.split("-") if w] for k in found}
    out = []
    keys = sorted(found)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            x, y = parts[a], parts[b]
            if tuple(sorted((a, b))) in ruled or not x or not y:
                continue
            if sorted(x) == sorted(y) and x != y:
                out.append((a, b, "the same words in another order"))
            elif "".join(x) == "".join(y):
                out.append((a, b, "the same name written apart"))
    for a in keys:
        if len(parts[a]) == 1 and len(a) > 2 and a not in KINDS:
            full = [b for b in keys if len(parts[b]) in (2, 3) and parts[b][0] == a and not set(parts[b]) & KINDS]
            if len(full) == 1 and tuple(sorted((a, full[0]))) not in ruled:
                out.append((a, full[0], "the only full name that starts with it"))
    return out


def different(a, b):
    data = load()
    pair = sorted((key(a), key(b)))
    if pair not in data["different"]:
        data["different"].append(pair)
        _save(data)


def signature():
    try:
        with open(path(), encoding="utf-8") as fh:
            return memlib.hashlib.sha1(fh.read().encode("utf-8")).hexdigest()[:12]
    except OSError:
        return ""


def main():
    args = sys.argv[1:]
    if args[:1] == ["rename"] and len(args) == 3:
        import capture
        with memlib.MemoryLock():
            done = rename(args[1], args[2], evidence="by hand")
            moved = capture.fold_names()
        print("%s, %d fact note(s) moved" % ("joined" if done else "already the same", moved))
    elif args[:1] == ["official"] and len(args) == 3:
        if not os.path.exists(os.path.join(memlib.MEM_ROOT, args[2])):
            raise SystemExit("no such note: %s" % args[2])
        official(args[1], args[2])
        print("%s is now the official note for %s" % (args[2], canonical(args[1])))
    elif args[:1] == ["different"] and len(args) == 3:
        different(args[1], args[2])
        print("noted, they stay two")
    elif args == ["alike"]:
        for a, b, why in alike():
            print("%-24s %-28s %s\n   one:  mem names rename \"%s\" \"%s\"\n   two:  mem names different \"%s\" \"%s\""
                  % (a, b, why, a, b, a, b))
        return
    elif args:
        raise SystemExit(__doc__)
    data = load()
    for old, r in sorted(data["renames"].items()):
        print("%-22s is now %-18s since %s" % (r.get("said") or old, canonical(old, data), r.get("since", "?")))
    for name, rel in sorted(data["official"].items()):
        print("%-22s official note: %s" % (name, rel))


if __name__ == "__main__":
    main()
