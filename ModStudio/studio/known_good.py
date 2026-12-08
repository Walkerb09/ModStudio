"""The last known working version of a mod: a snapshot of mod/ (+ translations) that the user confirmed works.

Qwen gets "what changed since it last worked" with every crash, and the user can roll back to it.
Lives in projects/<p>/known_good/ so the normal project backup carries it to a new instance.
"""
import difflib
import json
import shutil
import time

from . import projects

TEXT = (".gml", ".js", ".rpy", ".py", ".txt", ".json", ".cs", ".lua", ".ini", ".csx")


def kdir(name):
    return projects.pdir(name) / "known_good"


def info(name):
    f = kdir(name) / "meta.json"
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _copy_mod(src_proj, dst):
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    if (src_proj / "mod").exists():
        shutil.copytree(src_proj / "mod", dst / "mod")
    if (src_proj / "strings.json").exists():
        shutil.copy2(src_proj / "strings.json", dst / "strings.json")


def save(name, note="", log=print):
    """Mark the current mod as working (replaces the previous snapshot)."""
    p = projects.pdir(name)
    k = kdir(name)
    tmp = p / "work" / "known_good_new"
    _copy_mod(p, tmp)
    n = sum(1 for f in (tmp / "mod").rglob("*") if f.is_file()) if (tmp / "mod").exists() else 0
    meta = {"at": time.strftime("%F %T"), "note": note.strip()[:300], "files": n}
    (tmp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    if k.exists():
        shutil.rmtree(k)
    tmp.rename(k)
    from . import memory
    c = memory.confirm_lessons(name, "the user confirmed the mod works" + (f": {note[:80]}" if note else ""))
    log(f"Saved this version as the last working one ({n} mod files)." +
        (f" {c} lesson(s) from its fixes are now confirmed in the building library." if c else ""))
    return meta


def _files(root):
    if not root.exists():
        return {}
    return {str(f.relative_to(root)): f for f in root.rglob("*") if f.is_file()}


def changes(name, limit=30_000):
    """Diffs of the mod now vs the last working version. -> (list of text blocks, short summary) or ([], "")."""
    if not info(name):
        return [], ""
    old, new = _files(kdir(name) / "mod"), _files(projects.pdir(name) / "mod")
    blocks, total, added, removed, changed = [], 0, [], [], []
    for rel in sorted(set(old) | set(new)):
        a, b = old.get(rel), new.get(rel)
        if a and b and a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes():
            continue
        (added if not a else removed if not b else changed).append(rel)
        if total >= limit:
            continue
        label = "mod/" + rel
        if not rel.lower().endswith(TEXT):
            block = f"{'NEW' if not a else 'REMOVED' if not b else 'CHANGED'} (binary) {label}"
        elif not b:
            block = f"REMOVED since it worked: {label}"
        else:
            ta = a.read_text(encoding="utf-8", errors="replace").splitlines() if a else []
            tb = b.read_text(encoding="utf-8", errors="replace").splitlines()
            block = "\n".join(difflib.unified_diff(ta, tb, f"{label} (WORKING version)", f"{label} (now)",
                                                   n=3, lineterm=""))
            if len(block) > 8000:
                block = block[:8000] + "\n... (diff cut)"
        blocks.append(block)
        total += len(block)
    if total >= limit:
        blocks.append("(more changes not shown)")
    summ = ", ".join(x for x in (f"{len(changed)} changed" if changed else "", f"{len(added)} new" if added else "",
                                 f"{len(removed)} removed" if removed else "") if x)
    return blocks, summ


def crash_context(name, limit=20_000):
    """Text for Qwen's crash/fix requests (empty when there is no working version or nothing changed)."""
    m = info(name)
    if not m:
        return ""
    blocks, summ = changes(name, limit)
    if not blocks:
        return (f"\n\nNOTE: the mod is IDENTICAL to the last version the user confirmed working ({m['at']}). So the "
                "crash isn't from a mod change: look at the save file, the steps the user took, or the machine.")
    return (f"\n\nLAST KNOWN WORKING VERSION ({m['at']}" + (f", {m['note']}" if m.get("note") else "") +
            f"): the user confirmed the mod worked then. Since then: {summ}. The crash is almost certainly in these "
            "changes, so look here first:\n" + "\n\n".join(blocks))


def rollback(name, log=print):
    """Put the last working version back (the current mod is kept in work/before_rollback, for undo)."""
    if not info(name):
        raise RuntimeError("there's no saved working version yet (Build tab: 'This version works')")
    p = projects.pdir(name)
    keep = p / "work" / "before_rollback"
    _copy_mod(p, keep)
    log("Kept the current mod in work/before_rollback (undo: 'Undo the rollback').")
    _replace_from(p, kdir(name))
    log(f"Rolled back to the version that worked ({info(name)['at']}). Export again to play it.")
    return True


def undo_rollback(name, log=print):
    p = projects.pdir(name)
    keep = p / "work" / "before_rollback"
    if not keep.exists():
        raise RuntimeError("nothing to undo")
    _replace_from(p, keep)
    shutil.rmtree(keep)
    log("Undid the rollback: the mod is back to how it was.")
    return True


def _replace_from(p, snap):
    if (p / "mod").exists():
        shutil.rmtree(p / "mod")
    if (snap / "mod").exists():
        shutil.copytree(snap / "mod", p / "mod")
    else:
        (p / "mod").mkdir()
    if (snap / "strings.json").exists():
        shutil.copy2(snap / "strings.json", p / "strings.json")
