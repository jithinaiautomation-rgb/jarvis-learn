"""The student's permanent memory: who they are, what they have learned, where they were shaky.

One JSON file on this machine (default ~/.jarvis-learn/memory.json; TEACH_HOME changes the folder), written atomically, plus an append-only
history.log. Nothing here ever leaves the laptop. Never store keys, passwords or anything secret in it.
"""
import json
import os
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HOME = Path(os.environ.get("TEACH_HOME", str(Path.home() / ".jarvis-learn")))
INTERVALS = [1, 3, 7, 14, 30, 60]                    # days until a topic is due again, by how well it went (level 0..5)
PROFILE_FIELDS = ("name", "grade", "age", "language", "interests", "goals", "style")
KINDS = ("interest", "preference", "strength", "struggle", "misconception", "goal", "life", "other")      # what a remembered fact is about
KIND_TITLES = {"interest": "Interests", "preference": "How they like to learn", "strength": "Strengths", "struggle": "Struggles",
               "misconception": "Misconceptions to watch for", "goal": "Goals", "life": "Life and context", "other": "Other things I know"}
_lock = threading.RLock()


def _file() -> Path:
    return HOME / "memory.json"


def _empty() -> dict:
    return {"profile": {}, "facts": [], "topics": {}, "created": datetime.now().isoformat(timespec="seconds")}


def load() -> dict:
    with _lock:
        try:
            m = json.loads(_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _empty()
        for k, v in _empty().items():
            m.setdefault(k, v)
        return m


def _save(m: dict):
    HOME.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(HOME), prefix=".memory-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=2, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, _file())                           # a crash mid-write never leaves a half file
    try:
        (HOME / "PERSON.md").write_text(person_md(m), encoding="utf-8")      # the readable copy of everything known, kept in step
        (HOME / "HK.md").write_text(hk_md(m), encoding="utf-8")              # and of everything taught
    except OSError:
        pass


def log(kind: str, text: str):
    HOME.mkdir(parents=True, exist_ok=True)
    with _lock, open(HOME / "history.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} | {kind} | {' '.join(str(text).split())[:300]}\n")


def set_profile(**fields) -> dict:
    """Set what is known about the student. Only the given fields change; lists replace lists."""
    with _lock:
        m = load()
        for k, v in fields.items():
            if k in PROFILE_FIELDS and v not in (None, "", []):
                m["profile"][k] = v
        _save(m)
        log("profile", json.dumps({k: v for k, v in fields.items() if k in PROFILE_FIELDS and v not in (None, "", [])}, ensure_ascii=False))
        return m["profile"]


def remember(fact: str, kind: str = "other") -> bool:
    fact = " ".join(str(fact).split())[:300]
    kind = kind if kind in KINDS else "other"
    with _lock:
        m = load()
        if not fact or fact.lower() in (f["text"].lower() for f in m["facts"]):
            return False
        m["facts"].append({"text": fact, "kind": kind, "at": date.today().isoformat()})
        _save(m)
        log("fact", f"[{kind}] {fact}")
        return True


def forget(words: str) -> int:
    """Remove facts containing all the words (and clear a profile field if a word matches its name)."""
    ws = [w.lower() for w in str(words).split()]
    with _lock:
        m = load()
        keep = [f for f in m["facts"] if not all(w in f["text"].lower() for w in ws)]
        gone = len(m["facts"]) - len(keep)
        m["facts"] = keep
        for field in list(m["profile"]):
            if len(ws) == 1 and ws[0] == field:
                del m["profile"][field]
                gone += 1
        _save(m)
        log("forget", words)
        return gone


def record(topic: str, level: int, gaps: list[str] | None = None, note: str = "") -> dict:
    """After teaching a topic: level 0 (lost) to 5 (can teach it back). Sets when it is due for review."""
    level = max(0, min(5, int(level)))
    key = " ".join(str(topic).split())[:80]
    with _lock:
        m = load()
        t = m["topics"].setdefault(key, {"seen": 0, "history": []})
        t["seen"] += 1
        t["level"] = level
        t["last"] = date.today().isoformat()
        t["due"] = (date.today() + timedelta(days=INTERVALS[level])).isoformat()
        if gaps is not None:
            t["gaps"] = [str(g)[:120] for g in gaps][:8]
        if note:
            t["note"] = str(note)[:300]
        t["history"] = (t["history"] + [{"at": t["last"], "level": level}])[-12:]
        _save(m)
        log("progress", f"{key} level {level}" + (f" gaps: {', '.join(gaps)}" if gaps else ""))
        return t


def due(today: date | None = None) -> list[tuple[str, dict]]:
    today = today or date.today()
    m = load()
    out = [(k, t) for k, t in m["topics"].items() if t.get("due") and date.fromisoformat(t["due"]) <= today]
    return sorted(out, key=lambda kv: kv[1]["due"])


def summary() -> str:
    """What the teacher reads at the start of a session."""
    m = load()
    p = m["profile"]
    lines = []
    if not p:
        lines.append("PROFILE: nobody yet. This is a new student: ask their name and grade first (one question at a time), then call memory_set_profile.")
    else:
        lines.append("PROFILE: " + "; ".join(f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in p.items()))
        missing = [f for f in ("name", "grade") if f not in p]
        if missing:
            lines.append("STILL TO ASK: " + ", ".join(missing))
    if m["facts"]:
        lines.append("REMEMBERED: " + " | ".join(f"[{f.get('kind', 'other')}] {f['text']}" for f in m["facts"][-30:]))
    if m["topics"]:
        lines.append("TOPICS: " + "; ".join(
            f"{k} (level {t.get('level', 0)}/5, last {t.get('last', '?')}" + (f", shaky on: {', '.join(t['gaps'])}" if t.get("gaps") else "") + ")"
            for k, t in sorted(m["topics"].items(), key=lambda kv: kv[1].get("last", ""), reverse=True)[:20]))
        d = due()
        if d:
            lines.append("DUE FOR REVIEW: " + ", ".join(k for k, _ in d))
    else:
        lines.append("TOPICS: none yet.")
    return "\n".join(lines)


def person_md(m: dict | None = None) -> str:
    """PERSON.md: everything known about the student, in plain readable form. Rebuilt from memory.json on every change; edit memory
    through the tools, not this file."""
    m = m or load()
    p = m["profile"]
    out = [f"# {p.get('name', 'The student')}", "",
           "Everything the teacher knows about this person. Rebuilt automatically; private to this laptop.", ""]
    out += ["## Profile", ""]
    if p:
        for f in PROFILE_FIELDS:
            if f in p:
                v = p[f]
                out.append(f"- **{f.capitalize()}:** {', '.join(v) if isinstance(v, list) else v}")
    else:
        out.append("- Nothing yet.")
    out.append("")
    by_kind: dict[str, list] = {}
    for f in m["facts"]:
        by_kind.setdefault(f.get("kind", "other"), []).append(f)
    for k in KINDS:
        if k in by_kind:
            out += [f"## {KIND_TITLES[k]}", ""] + [f"- {f['text']} _(learned {f['at']})_" for f in by_kind[k]] + [""]
    out += ["## What they have learned", ""]
    if m["topics"]:
        out += ["| Topic | Level | Seen | Last | Next review | Shaky on |", "|---|---|---|---|---|---|"]
        for k, t in sorted(m["topics"].items(), key=lambda kv: kv[1].get("last", ""), reverse=True):
            out.append(f"| {k} | {t.get('level', 0)}/5 | {t.get('seen', 0)} | {t.get('last', '')} | {t.get('due', '')} | {', '.join(t.get('gaps', [])) or '-'} |")
        notes = [(k, t["note"]) for k, t in m["topics"].items() if t.get("note")]
        if notes:
            out += ["", "### Notes by topic", ""] + [f"- **{k}:** {n}" for k, n in notes]
    else:
        out.append("Nothing yet.")
    out += ["", f"_First met {m.get('created', '')[:10]}. Updated {datetime.now().isoformat(timespec='minutes')}._", ""]
    return "\n".join(out)


def person_path() -> Path:
    if not (HOME / "PERSON.md").exists():
        _save(load())
    return HOME / "PERSON.md"


def taught(topic: str, ideas: list[str] | None = None, terms: dict | None = None, analogy: str = "", summary: str = "") -> dict:
    """Write down what was just taught: the ideas in plain words, any technical terms (name -> plain meaning), the analogy used, a one-line summary.
    Goes into HK.md under the topic, dated."""
    key = " ".join(str(topic).split())[:80]
    entry = {"at": date.today().isoformat(),
             "ideas": [" ".join(str(i).split())[:240] for i in (ideas or [])][:12],
             "terms": {str(k)[:60]: str(v)[:200] for k, v in (terms or {}).items()},
             "analogy": " ".join(str(analogy).split())[:240], "summary": " ".join(str(summary).split())[:300]}
    with _lock:
        m = load()
        t = m["topics"].setdefault(key, {"seen": 0, "history": []})
        t.setdefault("taught", []).append(entry)
        t["taught"] = t["taught"][-40:]
        _save(m)
        log("taught", f"{key}: " + "; ".join(entry["ideas"])[:200])
        return entry


def hk_md(m: dict | None = None) -> str:
    """HK.md: everything the teacher has taught, by topic, with the ideas in plain words, the terms and the analogies. Rebuilt on every change."""
    m = m or load()
    name = m["profile"].get("name", "the student")
    out = [f"# What I have taught {name}", "", "Everything covered so far, topic by topic. Rebuilt automatically; private to this laptop.", ""]
    topics = {k: t for k, t in m["topics"].items() if t.get("taught")}
    if not topics:
        out.append("Nothing taught yet.")
    glossary: dict[str, str] = {}
    for k, t in sorted(topics.items(), key=lambda kv: kv[1]["taught"][0]["at"]):
        lvl = f" (level {t['level']}/5)" if "level" in t else ""
        out += [f"## {k}{lvl}", ""]
        for e in t["taught"]:
            out.append(f"### {e['at']}" + (f": {e['summary']}" if e["summary"] else ""))
            out += [f"- {i}" for i in e["ideas"]]
            if e["analogy"]:
                out.append(f"- _Analogy:_ {e['analogy']}")
            for term, meaning in e["terms"].items():
                out.append(f"- **{term}**: {meaning}")
                glossary[term] = meaning
            out.append("")
        if t.get("gaps"):
            out += [f"_Still shaky on: {', '.join(t['gaps'])}_", ""]
    if glossary:
        out += ["## Glossary", ""] + [f"- **{k}**: {v}" for k, v in sorted(glossary.items(), key=lambda kv: kv[0].lower())] + [""]
    out.append(f"_Updated {datetime.now().isoformat(timespec='minutes')}._")
    return "\n".join(out) + "\n"


def hk_path() -> Path:
    if not (HOME / "HK.md").exists():
        _save(load())
    return HOME / "HK.md"
