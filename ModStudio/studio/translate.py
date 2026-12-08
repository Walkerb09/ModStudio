"""Batch translation / rewriting engine with translation memory, glossary and code protection."""
import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import config, llm, protect

_DB = config.DATA / "translation_memory.sqlite"
_lock = threading.Lock()


def _db():
    con = sqlite3.connect(_DB, check_same_thread=False)
    con.execute("CREATE TABLE IF NOT EXISTS tm (k TEXT PRIMARY KEY, src TEXT, out TEXT, project TEXT)")
    return con


def _key(text, src, tgt, mode, instruction):
    return hashlib.sha1(f"{mode}|{src}|{tgt}|{instruction}|{text}".encode()).hexdigest()


def tm_get(keys):
    if not keys:
        return {}
    with _lock:
        con = _db()
        out = {}
        keys = list(keys)
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            q = "SELECT k, out FROM tm WHERE k IN (%s)" % ",".join("?" * len(chunk))
            out.update(dict(con.execute(q, chunk).fetchall()))
        con.close()
    return out


def tm_put(rows, project):
    with _lock:
        con = _db()
        con.executemany("INSERT OR REPLACE INTO tm VALUES (?,?,?,?)", [(k, s, o, project) for k, s, o in rows])
        con.commit()
        con.close()


SYSTEM = """You are a professional video game localizer and writer working on a fan translation / mod.
Rules:
- Tokens like ⟦0⟧ ⟦1⟧ are protected engine codes (colors, variables, line breaks, pauses). Copy every token exactly once, in a sensible position. Never add, drop or renumber tokens.
- Keep tone, character voice, jokes and intensity of the original. Do not censor, soften or add warnings; this is fiction in a game.
- Keep names consistent with the glossary. Do not translate things the glossary marks as keep.
- If a line has a max length, stay within it (shorten naturally if needed).
- Reply with ONLY a JSON object mapping each id to its result string. No commentary."""


def _build_prompt(items, src, tgt, glossary, notes, mode, instruction):
    head = []
    if mode == "translate":
        head.append(f"Translate from {src or 'the source language (auto-detect)'} to {tgt}.")
    else:
        head.append(f"Rewrite each line according to this instruction: {instruction}\nOutput language: {tgt or 'same as input'}.")
        instruction = None
    if instruction:
        head.append(f"Extra style instruction: {instruction}")
    if glossary:
        head.append("Glossary (source => target):\n" + "\n".join(f"{a} => {b}" for a, b in glossary.items()))
    if notes:
        head.append("Project notes / lore:\n" + notes[:6000])
    head.append("Lines (JSON):\n" + json.dumps(items, ensure_ascii=False, indent=0))
    return "\n\n".join(head)


def _run_batch(batch, src, tgt, glossary, notes, mode, instruction, habits=""):
    """batch: list of (uid, masked_text, codes, ctx, maxlen). Returns {uid: (text, ok)}."""
    items = []
    for uid, masked, _codes, ctx, maxlen in batch:
        it = {"id": str(uid), "text": masked}
        if ctx:
            it["ctx"] = ctx
        if maxlen:
            it["max_len"] = maxlen
        items.append(it)
    msgs = [{"role": "system", "content": SYSTEM + ("\n\n" + habits if habits else "")},
            {"role": "user", "content": _build_prompt(items, src, tgt, glossary, notes, mode, instruction)}]
    try:
        data = llm.extract_json(llm.chat(msgs, temperature=0.2, max_tokens=max(1024, 220 * len(batch))))
    except Exception:  # noqa: BLE001
        data = {}
    if isinstance(data, list):  # tolerate [{"id":..,"text":..}]
        data = {str(d.get("id")): d.get("text", "") for d in data if isinstance(d, dict)}
    out = {}
    for uid, masked, codes, _ctx, _ml in batch:
        res = data.get(str(uid))
        if not isinstance(res, str) or not res.strip():
            out[uid] = (None, False)
            continue
        text, ok = protect.unmask(res, codes)
        out[uid] = (text, ok)
    return out


def run(entries, src="", tgt="English", glossary=None, notes="", mode="translate", instruction="",
        project="", progress=None, cancel=None, use_memory=True):
    """
    entries: list of dicts {id, text, ctx?, max_len?}
    Returns (results {id: new_text}, report dict).
    """
    glossary = glossary or {}
    habits = ""
    try:
        from . import memory, projects
        eng = projects.settings(project).get("engine") if project else None
        habits = memory.prompt_block(eng, translate=True)
    except Exception:  # noqa: BLE001
        pass
    report = {"total": len(entries), "skipped": 0, "from_memory": 0, "translated": 0, "issues": []}
    # dedupe by text so repeated lines are translated once and stay consistent
    by_text = {}
    for e in entries:
        if not protect.needs_translation(e["text"]):
            report["skipped"] += 1
            continue
        by_text.setdefault(e["text"], []).append(e)
    uniq = list(by_text.keys())
    keys = {t: _key(t, src, tgt, mode, instruction) for t in uniq}
    cached = tm_get(keys.values()) if use_memory else {}
    done = {}
    todo = []
    for i, t in enumerate(uniq):
        k = keys[t]
        if k in cached:
            done[t] = cached[k]
            report["from_memory"] += len(by_text[t])
        else:
            masked, codes = protect.mask(t)
            first = by_text[t][0]
            todo.append((i, masked, codes, first.get("ctx", ""), first.get("max_len")))
    total_work = len(todo)
    finished = 0
    if progress:
        progress(0, total_work)

    def size_ok(batch):
        return sum(len(b[1]) for b in batch) < 6000

    batches, cur = [], []
    for item in todo:
        cur.append(item)
        if len(cur) >= config.TRANSLATE_BATCH or not size_ok(cur):
            batches.append(cur)
            cur = []
    if cur:
        batches.append(cur)

    retry = []
    new_rows = []
    with ThreadPoolExecutor(max_workers=config.TRANSLATE_WORKERS) as ex:
        futs = {ex.submit(_run_batch, b, src, tgt, glossary, notes, mode, instruction, habits): b for b in batches}
        for f in as_completed(futs):
            if cancel and cancel.is_set():
                break
            b = futs[f]
            res = f.result()
            for item in b:
                text, ok = res.get(item[0], (None, False))
                if ok and text is not None:
                    done[uniq[item[0]]] = text
                    new_rows.append((keys[uniq[item[0]]], uniq[item[0]], text))
                else:
                    retry.append(item)
            finished += len(b)
            if progress:
                progress(finished, total_work)
    # retry failures one at a time (usually token mistakes)
    for item in retry:
        if cancel and cancel.is_set():
            break
        res = _run_batch([item], src, tgt, glossary, notes, mode, instruction, habits)
        text, ok = res.get(item[0], (None, False))
        t = uniq[item[0]]
        if text is not None and ok:
            done[t] = text
            new_rows.append((keys[t], t, text))
        else:
            report["issues"].append({"text": t, "result": text, "problem": "codes changed" if text else "no result"})
            if text is not None:
                done[t] = text  # keep but flag; user reviews in the grid
    if new_rows and use_memory:
        tm_put(new_rows, project)
    results = {}
    for t, es in by_text.items():
        if t in done:
            for e in es:
                results[e["id"]] = done[t]
    report["translated"] = len(results) - report["from_memory"]
    return results, report
