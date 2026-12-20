"""Mod Studio web server (stdlib only, so it runs on any Vast image without extra packages)."""
import base64
import json
import time
import mimetypes

mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/wav", ".wav")
import os
import re
import shutil
import sys
import tempfile
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, adapters, art, coder, config, fonts, llm, memory, projects, translate, known_good

STATIC = (Path(__file__).parent / "static").resolve()
LANG = {"en": "English", "ja": "Japanese", "zh": "Chinese (Simplified)", "zh-CN": "Chinese (Simplified)",
        "zh-TW": "Chinese (Traditional)", "ko": "Korean", "es": "Spanish", "fr": "French", "de": "German",
        "ru": "Russian", "pt": "Portuguese (Brazil)", "it": "Italian", "pl": "Polish", "tr": "Turkish",
        "uk": "Ukrainian", "vi": "Vietnamese", "th": "Thai", "id": "Indonesian", "ar": "Arabic"}


class Req(BaseHTTPRequestHandler):
    server_version = f"ModStudio/{__version__}"

    def log_message(self, fmt, *args):  # quieter console
        if os.environ.get("MODSTUDIO_DEBUG"):
            sys.stderr.write(fmt % args + "\n")

    # --- helpers -----------------------------------------------------------
    @property
    def q(self):
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))

    @property
    def route(self):
        return urllib.parse.urlsplit(self.path).path

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        self._consumed = n
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _drain(self):
        """Read any request body we didn't use, so an error reply reaches the browser instead of a dropped
        connection (closing with unread upload data resets the TCP connection)."""
        left = int(self.headers.get("Content-Length") or 0) - getattr(self, "_consumed", 0)
        if 0 < left <= 256 << 20:
            try:
                while left > 0:
                    buf = self.rfile.read(min(4 << 20, left))
                    if not buf:
                        break
                    left -= len(buf)
            except OSError:
                pass
        self._consumed = int(self.headers.get("Content-Length") or 0)

    def send(self, obj, code=200, ctype="application/json"):
        if code >= 400:
            self._drain()
            sys.stderr.write(f"[{code}] {self.command} {self.route}: {obj if isinstance(obj, (str, dict)) else ''}\n")
            sys.stderr.flush()
        data = obj if isinstance(obj, bytes) else (obj.encode() if isinstance(obj, str) else
                                                    json.dumps(obj, ensure_ascii=False).encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "json" in ctype or "text" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def authed(self):
        if getattr(self.server, "trusted", False):  # portal listener: Vast already logged you in
            return True
        k = self.headers.get("X-Key") or self.q.get("key") or ""
        if not k:
            m = re.search(r"ms_key=([^;]+)", self.headers.get("Cookie", ""))
            k = urllib.parse.unquote(m.group(1)) if m else ""
        return k == config.STUDIO_KEY

    def send_file(self, f: Path, download=False):
        size = f.stat().st_size
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        code = 200
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else 0
            end = int(b) if b else size - 1
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{f.name}"')
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                buf = fh.read(min(4 << 20, left))
                if not buf:
                    break
                self.wfile.write(buf)
                left -= len(buf)

    # --- dispatch ------------------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def _dispatch(self, method):
        r = self.route
        try:
            if r.startswith("/xunity/"):
                return self.xunity()
            if method == "GET" and (r == "/" or r.startswith("/static/")):
                f = STATIC / ("index.html" if r == "/" else r[len("/static/"):])
                if f.is_file() and STATIC in f.resolve().parents:
                    return self.send_file(f)
                return self.send({"error": "not found"}, 404)
            if r == "/api/whoami":
                return self.send({"trusted": bool(getattr(self.server, "trusted", False))})
            if r == "/api/login" and method == "POST":
                ok = self.body().get("key") == config.STUDIO_KEY
                return self.send({"ok": ok}, 200 if ok else 403)
            if not self.authed():
                return self.send({"error": "bad key"}, 403)
            if r.startswith("/api/godot_web/"):          # the exported Web build, for the Play box (cookie auth)
                return self.godot_web(r[len("/api/godot_web/"):])
            fn = getattr(self, "api_" + r[len("/api/"):].replace("/", "_"), None) if r.startswith("/api/") else None
            if not fn:
                return self.send({"error": "no route " + r}, 404)
            with llm.for_project(self.q.get("project") or self.q.get("name")):
                return fn()
        except (FileNotFoundError, PermissionError, KeyError, ValueError, RuntimeError) as e:
            if isinstance(e, (ValueError, KeyError)):
                traceback.print_exc()                 # these can be bugs too: keep the trace in studio.log
            self.send({"error": str(e) + projects.where(e)}, 400)
        except BrokenPipeError:
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.send({"error": f"{type(e).__name__}: {e}{projects.where(e)}"}, 500)

    # --- status / projects -------------------------------------------------
    def api_status(self):
        pj = self.q.get("project")
        b = llm.brain(pj) if pj else {"model": config.LLM_MODEL}
        self.send({"version": __version__, "llm": llm.health(pj) if pj else llm.health(), "art": art.status(),
                   "model": b["model"],
                   "brains": [{"kind": k, "provider": v[0], "models": v[3], "key_set": bool(getattr(config, v[2])),
                               "key_env": v[2]} for k, v in llm.PROVIDERS.items()], "hf_repo": config.HF_SYNC_REPO, "hf_token": bool(config.HF_TOKEN),
                   "engines": [{"name": a.name, "label": a.label} for a in adapters.ADAPTERS.values()]})

    def api_projects(self):
        if self.command == "POST":
            return self.send({"name": projects.create(self.body()["name"])})
        self.send(projects.list_projects())

    def api_project(self):
        name = self.q["name"]
        p = projects.pdir(name)
        an = p / "analysis.json"
        exports = sorted((f.name for f in (p / "exports").glob("*.zip")), reverse=True)
        rows = projects.load_strings(name)
        self.send({"settings": projects.settings(name),
                   "analysis": json.loads(an.read_text()) if an.exists() else None,
                   "changes": projects.changed_files(name), "exports": exports, "known_good": known_good.info(name),
                   "strings": {"total": len(rows), "done": sum(1 for r in rows if r.get("out"))},
                   "xunity_path": f"/xunity/{config.STUDIO_KEY}/{name}/translate",
                   "xunity_base": direct_url()})

    def api_project_settings(self):
        b = self.body()
        name = b.pop("name")
        self.send(projects.save_settings(name, b))

    # --- upload / import ---------------------------------------------------
    def api_upload_status(self):
        self.send({"size": projects.upload_status(self.q["project"], self.q["file"])})

    def api_upload_reset(self):
        b = self.body()
        projects.reset_upload(b["project"], b["file"])
        self.send({"ok": True})

    def api_import_link(self):
        b = self.body()
        name = b["project"]
        projects.pdir(name)
        self.send({"job": projects.start_job("import", name, lambda j: projects.download_link(
            name, b["url"], j.log, cancel=j.cancel))})

    def api_upload_checksums(self):
        """CRC32 of every chunk of an upload, so the browser can find and re-send damaged chunks."""
        import zlib
        f = projects.upload_path(self.q["project"], self.q["file"])
        ch = int(self.q.get("chunk") or 8 * 1024 * 1024)
        out = []
        if f.exists():
            with open(f, "rb") as fh:
                while True:
                    b = fh.read(ch)
                    if not b:
                        break
                    out.append(zlib.crc32(b) & 0xFFFFFFFF)
        self.send({"chunk": ch, "size": f.stat().st_size if f.exists() else 0, "crc": out})

    def api_upload(self):
        q = self.q
        projects.pdir(q["project"])  # fail fast (body is drained by send) if the project is gone
        n = int(self.headers.get("Content-Length") or 0)
        size = projects.write_chunk(q["project"], q["file"], int(q.get("offset", 0)), self.rfile, n)
        self._consumed = n
        self.send({"size": size})

    def api_import(self):
        b = self.body()
        name = b["project"]
        raw = str(b.get("path") or "").strip().strip('"').strip("'")
        if raw:
            src = Path(raw).expanduser()
            if not src.is_absolute():               # "workspace/..." typed without the leading slash
                src = next((c for c in (Path("/") / raw, config.DATA / raw) if c.exists()), Path("/") / raw)
        elif b.get("file"):
            src = projects.upload_path(name, b["file"])
        else:
            raise ValueError("type the path of the zip or folder on the instance, e.g. /workspace/MyGame.zip")
        if not src.exists():
            raise FileNotFoundError(f"nothing at {src} (check the path: it should start with /workspace/...)")
        keep = bool(b.get("keep_upload")) or bool(raw)  # a file you pointed at by path is never moved or deleted
        jid = projects.start_job("import", name, lambda j: projects.import_source(name, src, j.log, keep))
        self.send({"job": jid})

    def api_recover_translations(self):
        b = self.body()
        name = b["project"]
        src = projects.upload_path(name, b["file"])
        if not src.exists():
            raise FileNotFoundError(str(src))

        def work(j):
            try:
                n = projects.recover_translations(name, src, j.log)
            finally:
                src.unlink(missing_ok=True)
            return f"{n} translations recovered"
        self.send({"job": projects.start_job("recover", name, work)})

    def api_charlib(self):
        from . import charlib
        self.send({"characters": charlib.listing()})

    def api_charlib_images(self):
        from . import charlib
        d = charlib.cdir(self.q["name"]) / "images"
        self.send({"images": sorted(f.name for f in d.glob("*")) if d.exists() else []})

    def api_charlib_image(self):
        from . import charlib
        self.send_file(charlib.cdir(self.q["name"]) / "images" / Path(self.q["f"]).name)

    def api_charlib_download(self):
        from . import charlib
        b = self.body()
        name, tag = b["name"].strip(), b["tag"].strip()
        if not name or not tag:
            raise ValueError("give the character's name and tag")
        count = max(5, min(200, int(b.get("count") or 40)))
        extra, min_side = b.get("extra", ""), int(b.get("min_side") or 512)
        self.send({"job": projects.start_job("charlib", b.get("project") or "", lambda j: f"{charlib.download(name, tag, count, j.log, bool(b.get('check')), extra=extra, min_side=min_side)} images")})

    def api_charlib_generate(self):
        from . import charlib
        b = self.body()
        name, tag, project = b["name"].strip(), b["tag"].strip(), b["project"]
        if not name or not tag:
            raise ValueError("give the character's name and tag")
        count = max(4, min(80, int(b.get("count") or 30)))
        look = b.get("look", "")
        self.send({"job": projects.start_job("charlib_gen", project, lambda j: f"{charlib.generate_set(project, name, tag, count, look, j.log)} images made")})

    def api_charlib_remove(self):
        from . import charlib
        b = self.body()
        charlib.remove_image(b["name"], b["f"])
        import threading
        threading.Thread(target=lambda: charlib.push(b["name"], lambda *_: None), daemon=True).start()
        self.send({"ok": True})

    def api_charlib_reset(self):
        from . import charlib
        b = self.body()
        n = charlib.reset(b["name"], b.get("project") if b.get("training") else None)
        self.send({"deleted": n})

    def api_charlib_use(self):
        from . import charlib
        b = self.body()
        self.send({"added": charlib.use_in_project(b["name"], b["project"])})

    def api_analyze(self):
        name = self.body()["project"]
        self.send({"job": projects.start_job("analyze", name, lambda j: projects.analyze(name, j.log))})

    def api_analyze_ai(self):
        name = self.body()["project"]

        def run(j):
            p = projects.pdir(name)
            an = json.loads((p / "analysis.json").read_text())
            sample = [r["text"] for r in projects.load_strings(name)[:120]]
            t = projects.tree(name, "game", depth=3, limit=300)
            j.log("Asking the model for an overview ...")
            msg = ("Here is a game's file analysis, file tree and sample text. Identify the game/engine, explain "
                   "how its content and code are organized, what can be translated, and give 8 concrete mod or "
                   "content ideas with the files involved. Be specific and practical.\n\n"
                   + json.dumps(an)[:6000] + "\n\nTREE:\n" + "\n".join(x["path"] for x in t)
                   + "\n\nSAMPLE TEXT:\n" + "\n".join(sample)[:6000])
            out = llm.chat([{"role": "user", "content": msg}], temperature=0.4, max_tokens=4000, think=True)
            an["ai_summary"] = out
            (p / "analysis.json").write_text(json.dumps(an, indent=2))
            return out
        self.send({"job": projects.start_job("analyze_ai", name, run)})

    def api_hf_list(self):
        self.send(projects.hf_list(self.body().get("repo") or config.HF_SYNC_REPO))

    def api_hf_pull(self):
        b = self.body()
        name, repo = b["project"], b.get("repo") or config.HF_SYNC_REPO

        def run(j):
            f = projects.hf_pull(name, repo, b["path"], j.log)
            if b["path"].startswith("backups/"):
                return projects.restore_backup(name, f, j.log)
            if f.suffix.lower() == ".zip" and b.get("import", True):
                return projects.import_source(name, f, j.log)
            return str(f)
        self.send({"job": projects.start_job("hf_pull", name, run)})

    def api_hf_push(self):
        b = self.body()
        name, repo = b["project"], b.get("repo") or config.HF_SYNC_REPO
        f = projects.pdir(name) / "exports" / Path(b["file"]).name
        self.send({"job": projects.start_job("hf_push", name, lambda j: projects.hf_push(
            name, repo, f, f"exports/{name}/{f.name}", j.log))})

    def api_backup(self):
        b = self.body()
        name, repo = b["project"], b.get("repo") or config.HF_SYNC_REPO
        self.send({"job": projects.start_job("backup", name, lambda j: projects.backup_project(name, repo, j.log))})

    # --- text pipeline -----------------------------------------------------
    def _study_running(self, name):
        return next((j.id for j in projects.JOBS.values() if j.kind == "game_study" and j.project == name
                     and not j.done), None)

    def api_manga_status(self):
        from . import manga
        name = self.q["project"]
        st = manga.status(name)
        st["running"] = next((j.id for j in projects.JOBS.values() if j.project == name and j.kind.startswith("manga")
                              and not j.done), None)
        d = manga._jload(manga.mdir(name) / "design.json")
        st["scenes"] = [{"id": x["id"], "title": x.get("title", ""), "panels": len(x.get("panels") or []),
                         "battle": (x.get("battle") or {}).get("enemy"), "lose": x.get("lose")}
                        for x in (d or {}).get("scenes", [])][:400]
        self.send(st)

    def api_manga_import(self):
        from . import manga
        b = self.body()
        name = b["project"]
        src = Path(b["path"]) if b.get("path") else projects.upload_path(name, b["file"])
        if not src.exists():
            raise FileNotFoundError(f"nothing at {src}")
        self.send({"job": projects.start_job("manga_import", name, lambda j: manga.import_pages(name, src, j.log))})

    def api_manga_read(self):
        from . import manga
        b = self.body()
        name = b["project"]
        self.send({"job": projects.start_job("manga_read", name, lambda j: manga.read(
            name, j.log, cancel=j.cancel, redo=bool(b.get("redo"))))})

    def api_manga_design(self):
        from . import manga
        name = self.body()["project"]
        self.send({"job": projects.start_job("manga_design", name, lambda j: manga.design(name, j.log, cancel=j.cancel))})

    def api_manga_build(self):
        from . import manga
        b = self.body()
        name = b["project"]
        self.send({"job": projects.start_job("manga_build", name, lambda j: manga.build(
            name, j.log, cancel=j.cancel, gen_images=bool(b.get("images", True))))})

    def api_manga_script(self):
        from . import manga
        f = manga.mdir(self.q["project"]) / "script.md"
        self.send({"text": f.read_text(encoding="utf-8") if f.exists() else ""})

    def api_plan_undo(self):
        """Undo a plan step (and the steps built after it): the mod goes back to before that step."""
        b = self.body()
        if projects.active_job(b["project"], "builder"):
            raise ValueError("Qwen is working right now: stop it first, then undo")
        self.send(coder.undo_step(b["project"], int(b["index"])))

    def api_test_report(self):
        """The report of the last cloud-test run (for when you weren't watching)."""
        f = projects.pdir(self.q["project"]) / "work" / "playtest" / "last_report.json"
        self.send({"report": json.loads(f.read_text()) if f.exists() else None})

    def api_team(self):
        """Team mode for plan builds: on/off and how many coders at once."""
        if self.command == "GET":
            st = projects.settings(self.q["project"])
            return self.send({"on": bool(st.get("team")), "size": int(st.get("team_size") or 3)})
        b = self.body()
        upd = {}
        if "on" in b:
            upd["team"] = bool(b["on"])
        if "size" in b:
            upd["team_size"] = max(2, min(4, int(b["size"])))
        self.send(projects.save_settings(b["project"], upd))

    def api_regress(self):
        """Saved playthroughs (regression replays): list, switch all/one on or off, forget one."""
        from . import regress
        if self.command == "GET":
            name = self.q["project"]
            return self.send({"on": bool(projects.settings(name).get("regress", True)), "cases": [
                {k: c.get(k) for k in ("id", "scenario", "marks", "on", "passed")} for c in regress.cases(name)]})
        b = self.body()
        name = b["project"]
        if b.get("id") and b.get("delete"):
            regress.delete(name, b["id"])
        elif b.get("id"):
            regress.set_on(name, b["id"], b.get("case_on", True))
        elif "on" in b:
            projects.save_settings(name, {"regress": bool(b["on"])})
        self.send({"ok": True})

    def api_fixmode(self):
        """How cloud-test fixes run in this project: a number of rounds, or until it passes (with an hour limit)."""
        if self.command == "GET":
            st = projects.settings(self.q["project"])
            return self.send({"until": bool(st.get("fix_until")), "hours": st.get("fix_hours") or 3,
                              "rounds": st.get("fix_rounds") or 3})
        b = self.body()
        n = float(b.get("n") or 3)
        upd = {"fix_until": bool(b.get("until"))}
        upd["fix_hours" if b.get("until") else "fix_rounds"] = max(0.25, min(24.0, n)) if b.get("until") else int(max(1, min(20, n)))
        self.send(projects.save_settings(b["project"], upd))

    def api_study_get(self):
        from . import gamestudy
        name = self.q["project"]
        st = gamestudy.load(name) or {}
        self.send({"study": st, "running": self._study_running(name), "needed": gamestudy.needed(name),
                   "changed": gamestudy.changed_since(name),
                   "auto": projects.settings(name).get("auto_study") is not False})

    def api_study_start(self, auto=False):
        from . import gamestudy
        b = self.body()
        name = b["project"]
        if auto and not gamestudy.needed(name):
            return self.send({"job": None})
        running = self._study_running(name)
        if running:
            return self.send({"job": running})
        depth = b.get("depth") or projects.settings(name).get("study_depth") or "thorough"
        if b.get("depth"):
            projects.save_settings(name, {"study_depth": depth})
        self.send({"job": projects.start_job("game_study", name, lambda j: gamestudy.study(
            name, j.log, cancel=j.cancel, depth=depth))})

    def api_study_auto(self):
        self.api_study_start(auto=True)

    def api_study_settings(self):
        b = self.body()
        self.send(projects.save_settings(b["project"], {"auto_study": bool(b.get("auto"))}))

    def api_prepare(self):
        name = self.body()["project"]

        self.send({"job": projects.start_job("prepare", name, lambda j: projects.prepare(name, j.log))})

    def api_original_backup(self):
        name = self.body()["project"]
        self.send({"job": projects.start_job("original_backup", name, lambda j: projects.backup_original(name, j.log))})

    def api_original_restore(self):
        name = self.body()["project"]
        self.send({"job": projects.start_job("restore_original", name, lambda j: projects.restore_original(name, j.log)
                                             or "No original game for this project in the backup repo yet.")})

    def api_known_good_save(self):
        b = self.body()
        self.send({"ok": True, "info": known_good.save(b["project"], b.get("note", ""))})

    def api_known_good_rollback(self):
        b = self.body()
        known_good.undo_rollback(b["project"]) if b.get("undo") else known_good.rollback(b["project"])
        self.send({"ok": True})

    def api_known_good_changes(self):
        blocks, summ = known_good.changes(self.q["project"], 200_000)
        self.send({"summary": summ, "text": "\n\n".join(blocks)})

    def api_extract(self):
        name = self.body()["project"]
        self.send({"job": projects.start_job("extract", name, lambda j: projects.extract_strings(name, j.log))})

    def api_strings(self):
        q = self.q
        rows = projects.load_strings(q["project"])
        flt, needle = q.get("filter", "all"), (q.get("q") or "").lower()
        if flt == "todo":
            rows = [r for r in rows if not r.get("out")]
        elif flt == "done":
            rows = [r for r in rows if r.get("out")]
        elif flt == "issues":
            rows = [r for r in rows if r.get("issue")]
        if needle:
            rows = [r for r in rows if needle in r["text"].lower() or needle in (r.get("out") or "").lower()
                    or needle in r.get("file", "").lower()]
        off, lim = int(q.get("offset", 0)), int(q.get("limit", 200))
        self.send({"total": len(rows), "rows": rows[off:off + lim]})

    def api_strings_edit(self):
        b = self.body()
        rows = projects.load_strings(b["project"])
        idx = {r["id"]: r for r in rows}
        eng = projects.settings(b["project"]).get("engine")
        for k, v in b["edits"].items():
            if k in idx and idx[k].get("out") and not idx[k].get("edited") and idx[k]["out"] != v:
                memory.record_correction(b["project"], eng, "translation_edit",
                                         f"source: {idx[k]['text'][:200]} ({idx[k].get('ctx', '')[:80]})",
                                         idx[k]["out"], v)
            if k in idx:
                idx[k]["out"] = v
                idx[k]["edited"] = True
                idx[k].pop("issue", None)
        projects.save_strings(b["project"], rows)
        memory.maybe_auto_learn(projects.start_job)
        self.send({"ok": True})

    def api_translate(self):
        b = self.body()
        name = b["project"]

        def run(j):
            s = projects.settings(name)
            rows = projects.load_strings(name)
            ids = set(b.get("ids") or [])
            pick = [r for r in rows if (not ids or r["id"] in ids)
                    and (b.get("overwrite") or not r.get("out")) and not (r.get("edited") and not b.get("overwrite_edited"))]
            j.log(f"{len(pick)} entries queued ({b.get('mode', 'translate')})")

            def prog(done, total):
                j.progress = [done, total]
            res, rep = translate.run(pick, s.get("source", ""), s.get("target", "English"), s.get("glossary"),
                                     s.get("notes", ""), b.get("mode", "translate"), b.get("instruction", ""),
                                     name, prog, j.cancel, use_memory=not b.get("fresh"))
            bad = {i["text"] for i in rep["issues"]}
            fresh = projects.load_strings(name)  # re-read in case the user edited during the run
            for r in fresh:
                if r["id"] in res and not (r.get("edited") and not b.get("overwrite_edited")):
                    r["out"] = res[r["id"]]
                    if r["text"] in bad:
                        r["issue"] = "codes changed - check this line"
                    else:
                        r.pop("issue", None)
            projects.save_strings(name, fresh)
            j.log(json.dumps({k: v for k, v in rep.items() if k != "issues"}) + f", issues: {len(rep['issues'])}")
            return rep | {"issues": rep["issues"][:50]}
        self.send({"job": projects.start_job("translate", name, run)})

    def api_export(self):
        name = self.body()["project"]
        self.send({"job": projects.start_job("export", name, lambda j: projects.export_zip(name, j.log))})

    def api_rpgm_decrypted(self):
        name = self.body()["project"]
        from . import rpgm_crypto
        self.send({"job": projects.start_job("export", name,
                                             lambda j: rpgm_crypto.decrypted_zip(projects.pdir(name), j.log))})

    # --- Godot game builder -------------------------------------------------------------------------------
    def api_godot_status(self):
        from . import godot
        out = godot.status()
        pj = self.q.get("project")
        if pj:
            s = projects.settings(pj)
            out.update(is_godot=s.get("engine") == "godot", kind=s.get("godot_kind"), web=godot.web_ready(pj),
                       last_check=godot.last_check(pj) if s.get("engine") == "godot" else None)
        self.send(out)

    def api_godot_install(self):
        from . import godot
        self.send({"job": projects.start_job("godot_install", "", lambda j: godot.install(j.log))})

    def api_godot_new(self):
        from . import godot
        b = self.body()
        self.send({"name": godot.new_game(b["name"], b.get("kind") or "battle", b.get("title") or "")})

    def api_godot_check(self):
        from . import godot
        name = self.body()["project"]
        self.send({"job": projects.start_job("godot_test", name,
                                             lambda j: godot.report_text(godot.check(name, j.log)))})

    def api_godot_export(self):
        from . import godot
        b = self.body()
        name, targets = b["project"], [t for t in b.get("targets") or ["web"] if t in godot.TARGETS or t == "project"]
        self.send({"job": projects.start_job("godot_export", name, lambda j: godot.export(name, targets, j.log))})

    def godot_web(self, rest):
        from . import godot
        project, _, rel = urllib.parse.unquote(rest).partition("/")
        f = godot.web_file(projects.safe_name(project), rel or "index.html")
        self.send_file(f)

    def api_download(self):
        f = projects.pdir(self.q["project"]) / "exports" / Path(self.q["file"]).name
        self.send_file(f, download=True)

    def api_jobs(self):
        jid = self.q.get("id")
        if jid:
            return self.send(projects.JOBS[jid].view())
        self.send([j.view() for j in list(projects.JOBS.values())[-20:]])

    def api_jobs_running(self):
        """Every running job (and those that just ended) for the always-visible progress panel."""
        now = time.time()
        out = [j.view() for j in list(projects.JOBS.values())
               if not j.done or now - (getattr(j, "ended", 0) or now) < 6]
        for v in out:
            v["log"] = v["log"][-1:]
        self.send(out)

    def api_jobs_cancel(self):
        projects.JOBS[self.body()["id"]].cancel.set()
        self.send({"ok": True})

    # --- files -------------------------------------------------------------
    def api_tree(self):
        q = self.q
        self.send(projects.tree(q["project"], q.get("sub", ""), int(q.get("depth", 1)), int(q.get("limit", 1000))))

    def api_file(self):
        f = projects.resolve(self.q["project"], self.q["path"])
        if self.q.get("raw"):
            return self.send_file(f)
        data = f.read_bytes()[:2_000_000]
        self.send({"path": self.q["path"], "size": f.stat().st_size, "text": data.decode("utf-8", "replace")})

    def api_file_save(self):
        b = self.body()
        if not b["path"].startswith("mod/"):
            raise PermissionError("Edits go under mod/ (use mod/files/<game path> to replace a game file)")
        f = projects.resolve(b["project"], b["path"])
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(b["content"], encoding="utf-8")
        pdir = projects.pdir(b["project"])
        ai = memory.ai_version(pdir, b["path"])
        if ai and ai["content"] != b["content"]:
            memory.record_correction(b["project"], projects.settings(b["project"]).get("engine"), "file_edit",
                                     f"{b['path']} (Qwen wrote it for: {ai['request'][:200]})", ai["content"], b["content"])
            memory.maybe_auto_learn(projects.start_job)
        self.send({"ok": True})

    def api_file_delete(self):
        b = self.body()
        if not b["path"].startswith(("mod/", "art/", "exports/")):
            raise PermissionError("Only mod/, art/ and exports/ files can be deleted here")
        f = projects.resolve(b["project"], b["path"])
        shutil.rmtree(f) if f.is_dir() else f.unlink()
        self.send({"ok": True})

    def api_search(self):
        q = self.q
        base = projects.pdir(q["project"])
        needle = q["q"].lower()
        hits = []
        for sub in ("game", "work", "mod"):
            for f in (base / sub).rglob("*"):
                if len(hits) >= 200:
                    break
                if f.is_file() and f.suffix.lower() in projects.TEXT_EXT and f.stat().st_size < 30_000_000:
                    try:
                        for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines()):
                            if needle in line.lower():
                                hits.append({"path": str(f.relative_to(base)), "line": i + 1, "text": line[:200]})
                                if len(hits) >= 200:
                                    break
                    except OSError:
                        pass
        self.send(hits)

    # --- fonts & fit -----------------------------------------------------------
    def api_fonts(self):
        name = self.q["project"]
        p = projects.pdir(name)
        s = projects.settings(name)
        gm = p / "work" / "gamemaker" / "fonts.json"
        game_fonts = []
        if gm.exists():
            game_fonts = [{"name": f["name"], "display": f.get("display"), "size": f.get("size"),
                           "glyphs": len(f.get("chars", "")), "sdf": f.get("sdf"), "antialias": f.get("antialias")}
                          for f in json.loads(gm.read_text(encoding="utf-8"))]
        dm, dfb = fonts.default_fonts(p)
        rows = projects.load_strings(name)
        wrap = None
        try:
            w = fonts.wrap_context(p, fonts.settings(s), rows, s.get("engine"))
            if w:
                wrap = {"limit": w["limit"], "font": w["font"], "how": w["how"],
                        "exact": bool(next((f for f in json.loads(gm.read_text(encoding="utf-8"))
                                            if f["name"] == w["font"]), {}).get("adv")) if gm.exists() else False}
        except Exception as e:  # noqa: BLE001
            wrap = {"error": str(e)}
        self.send({"settings": fonts.settings(s), "library": fonts.library(p), "default_main": dm,
                   "default_fallback": dfb, "game_fonts": game_fonts, "wrap": wrap,
                   "fit_active": fonts.fit_active(fonts.settings(s), s, rows)})

    def api_fonts_save(self):
        b = self.body()
        cur = fonts.settings(projects.settings(b["project"]))
        cur.update(b["fonts"])
        projects.save_settings(b["project"], {"fonts": cur})
        self.send(cur)

    def api_charlora_list(self):
        from . import charlora
        on = set(projects.settings(self.q["project"]).get("char_loras") or []) if self.q.get("project") else set()
        self.send({"loras": [dict(m, enabled=m["slug"] in on) for m in charlora.list_all()],
                   "tokens": {k: bool(os.environ.get(k)) for k in ("CIVITAI_TOKEN", "HF_TOKEN")}})

    def api_charlora_upload(self):
        """PUT the .safetensors body: ?name=&file=&triggers=&look=&weight=&project= (enables it there)."""
        from . import charlora
        q = self.q
        if not str(q.get("file", "")).lower().endswith(charlora.EXT):
            raise ValueError("upload the .safetensors file (.ckpt/.pt files can run code when loaded, so they're refused)")
        n = int(self.headers.get("Content-Length") or 0)
        if n > charlora.MAX_BYTES:
            raise ValueError("that file is over 2 GB: a character LoRA is usually 20-400 MB")
        fd, tmp = tempfile.mkstemp(suffix=charlora.EXT, dir=charlora.root())
        try:
            with os.fdopen(fd, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(left, 8 * 1024 * 1024))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            self._consumed = n
            m = charlora.add(q.get("name") or Path(q["file"]).stem, tmp, q.get("triggers"), q.get("look"),
                             q.get("weight") or 0.8, source=f"upload: {Path(q['file']).name}", log=lambda *_: None,
                             always=str(q.get("always", "")).lower() in ("1", "true", "yes", "on"))
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        if q.get("project"):
            charlora.set_enabled(q["project"], m["slug"], True)
        self.send(m)

    def api_charlora_download(self):
        from . import charlora
        b = self.body()

        def work(j):
            m = charlora.download(b["url"], b.get("name"), b.get("triggers"), b.get("look"), b.get("weight") or 0.8,
                                  log=j.log, cancel=getattr(j, "cancel", None))
            if b.get("project"):
                charlora.set_enabled(b["project"], m["slug"], True)
            return f"{m['name']} is ready: type {m['name']} in Characters to draw them"
        self.send({"job": projects.start_job("charlora", b.get("project") or "", work)})

    def api_charlora_proposals(self):
        from . import artpipe
        self.send({"proposals": artpipe.proposals("pending")})

    def api_charlora_decide(self):
        from . import artpipe
        b = self.body()
        self.send(artpipe.decide(b["id"], bool(b.get("approve")), b.get("note", "")))

    def api_charlora_preview(self):
        from . import artpipe
        f = artpipe.preview_file(self.q["id"])
        if not f.exists():
            return self.send({"error": "no preview"}, 404)
        self.send_file(f)

    def api_vislib_list(self):
        from . import vislib
        self.send({"records": vislib.listing()})

    def api_vislib_note(self):
        from . import vislib
        b = self.body()
        self.send(vislib.note(b["name"], b["text"], b.get("project", ""), b.get("kind", "character"), source="user"))

    def api_vislib_delete(self):
        from . import vislib
        b = self.body()
        self.send(vislib.delete_note(b["name"], b.get("kind", "character"), b["index"]))

    def api_charlora_update(self):
        from . import charlora
        b = self.body()
        m = charlora.update(b["slug"], triggers=b.get("triggers"), look=b.get("look"), weight=b.get("weight"),
                            name=b.get("name"), always=b.get("always"))
        if b.get("project") is not None and "enabled" in b:
            charlora.set_enabled(b["project"], m["slug"], bool(b["enabled"]))
        self.send(m)

    def api_charlora_delete(self):
        from . import charlora
        charlora.delete(self.body()["slug"])
        self.send({"ok": True})

    def api_fonts_upload(self):
        q = self.q
        fn = Path(q["file"]).name
        if not fn.lower().endswith(fonts.FONT_EXT):
            raise ValueError("upload a .ttf, .otf or .ttc font")
        d = projects.pdir(q["project"]) / "fonts"
        d.mkdir(exist_ok=True)
        n = int(self.headers.get("Content-Length") or 0)
        (d / projects.safe_name(fn)).write_bytes(self.rfile.read(n))
        self._consumed = n
        self.send({"file": projects.safe_name(fn)})

    def api_fonts_check(self):
        name = self.body()["project"]
        self.send(fonts.check(projects.pdir(name), projects.settings(name), projects.load_strings(name)))

    def api_fonts_preview(self):
        from io import BytesIO
        from PIL import Image, ImageDraw
        q = self.q
        p = projects.pdir(q["project"])
        path = fonts.resolve_font(q.get("font"), p) or fonts.resolve_font(fonts.default_fonts(p)[0], p)
        if not path:
            raise FileNotFoundError("no font")
        px = max(6, min(96, int(q.get("size", 24))))
        f = fonts._pil_font(path, px)
        text = (q.get("text") or "The quick brown fox jumps over the lazy dog. 0123456789!?")[:300]
        width = int(q.get("width", 640))
        fs = fonts.settings(projects.settings(q["project"]))
        lines = fonts.wrap(text, max(8, int(fs.get("wrap_chars") or 0) or 999), "\n").split("\n")
        # pixel-accurate wrap for the preview box
        out_lines = []
        for para in lines:
            cur = ""
            for w in para.split(" "):
                cand = w if not cur else cur + " " + w
                if cur and f.getlength(cand) > width - 16:
                    out_lines.append(cur)
                    cur = w
                else:
                    cur = cand
            out_lines.append(cur)
        a, d = f.getmetrics()
        img = Image.new("RGB", (width, 16 + (a + d + 4) * max(1, len(out_lines))), (20, 22, 28))
        dr = ImageDraw.Draw(img)
        for i, ln in enumerate(out_lines):
            dr.text((8, 8 + i * (a + d + 4)), ln, font=f, fill=(235, 235, 240))
        buf = BytesIO()
        img.save(buf, "PNG")
        self.send(buf.getvalue(), ctype="image/png")

    # --- memory --------------------------------------------------------------------
    def api_memory(self):
        name = self.q.get("project")
        notes = memory.load_notes(projects.pdir(name)) if name else []
        self.send({"rules": memory.load_habits()["rules"], "notes": notes, "stats": memory.stats(),
                   "lessons": memory.load_lessons(),
                   "pending": memory.pending()[-20:], "repo": config.HF_SYNC_REPO})

    def api_memory_rule(self):
        b = self.body()
        act = b.get("action")
        if act == "add":
            r = memory.add_rule(b["text"], b.get("scope", "all"), source="explicit")
            return self.send(r)
        if act == "delete":
            memory.delete_rule(b["id"])
        else:
            memory.update_rule(b["id"], text=b.get("text"), scope=b.get("scope"), status=b.get("status"))
        self.send({"ok": True})

    def api_memory_lesson(self):
        b = self.body()
        act = b.get("action")
        if act == "add":
            return self.send(memory.add_lesson(b["text"], b.get("engine") or "generic", b.get("kind", "avoid"),
                                               status="confirmed", source="you") or {})
        if act == "delete":
            memory.delete_lesson(b["id"])
        else:
            memory.update_lesson(b["id"], text=b.get("text"), status=b.get("status"), kind=b.get("kind"))
        self.send({"ok": True})

    def api_docs_status(self):
        from . import docs
        name = self.q.get("project")
        eng = projects.settings(name).get("engine") if name else None
        v = docs.gm_version(projects.pdir(name)) if name and eng == "gamemaker" else None
        self.send({"docs": docs.status(project_dir=projects.pdir(name) if name and eng in docs.SOURCE_ENGINES else None),
                   "engine": eng, "topics": {e: [t for t, _ in ts] for e, ts in docs.TOPICS.items()},
                   "version": docs.gm_version_block(projects.pdir(name)) if eng == "gamemaker" else "", "gm": v})

    def api_web_setting(self):
        from . import web
        b = self.body() if self.command == "POST" else {}
        if "enabled" in b:
            web.set_enabled(b["enabled"])
        self.send({"enabled": web.enabled()})

    def api_docs_download(self):
        from . import docs
        b = self.body()
        eng = b["engine"]
        if eng == "pgmmv":
            pd = projects.pdir(b["project"])

            def run(j):
                if not docs.pgmm_spec_available() or b.get("refresh"):
                    try:
                        docs.pgmm_spec_download(j.log)
                    except Exception as e:  # noqa: BLE001
                        j.log(f"(the official spec couldn't be downloaded: {e}; the built-in API reference is used)")
                return docs.pgmm_index(pd, j.log)
            return self.send({"job": projects.start_job("docs_download", b["project"], run)})
        if eng in docs.SOURCE_ENGINES:
            pd = projects.pdir(b["project"])
            return self.send({"job": projects.start_job("docs_download", b["project"], lambda j: docs.rpgm_index(pd, j.log))})
        self.send({"job": projects.start_job("docs_download", b.get("project") or "", lambda j: docs.download(eng, j.log))})

    def api_docs_study_plugins(self):
        from . import docs
        b = self.body()
        name = b["project"]
        refresh, only = bool(b.get("refresh")), b.get("plugin") or None

        def run(j):
            return f"{docs.study_plugins(name, j.log, refresh=refresh, only=only)} rules added"
        self.send({"job": projects.start_job("plugins_study", name, run)})

    def api_plugins(self):
        from . import rpgm_plugins
        name = self.q["project"]
        if projects.settings(name).get("engine") == "pgmmv":
            from . import pgmmv
            try:
                pls = pgmmv.plugins(name)
            except Exception:  # noqa: BLE001
                pls = []
            from . import plugin_research
            webd = plugin_research.researched(projects.pdir(name))
            return self.send({"plugins": [{k: v for k, v in pl.items() if k != "header"} | {
                "web": webd.get(pl["name"]), "author": (pl["header"] or {}).get("author", ""),
                "commands": len((pl["header"] or {}).get("commands", [])),
                "help": len((pl["header"] or {}).get("help", ""))} for pl in pls], "problems": []})
        pls = rpgm_plugins.scan(name)
        from . import plugin_research
        webd = plugin_research.researched(projects.pdir(name))
        self.send({"plugins": [{k: v for k, v in pl.items() if k != "header"} | {"web": webd.get(pl["name"]),
            "author": (pl["header"] or {}).get("author", ""), "commands": len((pl["header"] or {}).get("commands", [])),
            "help": len((pl["header"] or {}).get("help", ""))} for pl in pls],
            "problems": rpgm_plugins.load_order_problems(pls)})

    def api_docs_study(self):
        from . import docs
        b = self.body()
        eng, name = b["engine"], b.get("project") or ""
        vt = docs.gm_version_block(projects.pdir(name)) if name and eng == "gamemaker" else ""
        topics = b.get("topics") or None
        if eng == "rpgmaker" and name:
            vt = docs.rpgm_version_block(projects.pdir(name))
        pd = projects.pdir(name) if name else None
        self.send({"job": projects.start_job("docs_study", name,
                                             lambda j: f"{docs.study(eng, j.log, topics, vt, project_dir=pd)} rules added")})

    def api_memory_note(self):
        b = self.body()
        p = projects.pdir(b["project"])
        notes = memory.load_notes(p)
        act = b.get("action")
        if act == "add":
            return self.send(memory.add_note(p, b["text"]))
        if act == "delete":
            notes = [n for n in notes if n["id"] != b["id"]]
        else:
            for n in notes:
                if n["id"] == b["id"]:
                    n["text"] = b["text"]
        memory.save_notes(p, notes)
        self.send({"ok": True})

    def api_memory_settings(self):
        b = self.body()
        d = memory.load_habits()
        d["settings"].update({k: b[k] for k in ("learn", "auto_learn_after") if k in b})
        memory.save_habits(d)
        self.send(d["settings"])

    def api_memory_learn(self):
        self.send({"job": projects.start_job("memory_learn", "", lambda j: memory.learn(log_fn=j.log))})

    def api_memory_sync(self):
        repo = self.body().get("repo") or config.HF_SYNC_REPO
        self.send({"job": projects.start_job("memory_sync", "", lambda j: memory.sync_up(repo, j.log))})

    def api_memory_training(self):
        if not memory.TRAIN.exists():
            memory.TRAIN.write_text("", encoding="utf-8")
        self.send_file(memory.TRAIN, download=True)

    # --- AI coder chat (streamed as server-sent events) --------------------
    def api_chat(self):
        b = self.body()
        self._sse(coder.turn(b["project"], b["text"], b.get("attach"), b.get("images"), b.get("think", True)))

    def _sse(self, gen):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for ev in gen:
                self.wfile.write(b"data: " + json.dumps(ev, ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
        except BrokenPipeError:
            return
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.wfile.write(b"data: " + json.dumps({"t": "error", "v": str(e) + projects.where(e)}).encode() + b"\n\n")

    def api_turn(self):
        """Any Qwen task in the Build tab, as a background job with progress (chat, plan, revise, review, crash)."""
        from . import crash
        b = self.body()
        name, kind = b["project"], b.get("kind", "chat")
        think = b.get("think", True)
        text = b.get("text", "")
        running = projects.active_job(name, "builder")
        if running and kind not in ("plan", "revise"):
            return self.send({"job": running.id, "already_running": True, "kind": running.kind})
        if running and running.kind != "qwen":
            return self.send({"job": running.id, "already_running": True, "kind": running.kind,
                              "reason": "Qwen is building the plan right now. Stop the build first (Stop in the "
                                        "progress box), then plan or revise."})
        if running:
            running.cancel.set()                     # a new plan replaces whatever chat task was running
        short = " ".join(text.split())[:70]
        if kind in ("plan", "revise"):
            label = ("Revising the plan: " if kind == "revise" else "Planning: ") + short

            def gen(c):
                return coder.make_plan(name, text, think, b.get("images"), revise=kind == "revise", cancel=c)
        elif kind == "lintfix":
            label = "Fixing the crash scan's findings"

            def gen(c):
                return coder.fix_lint(name, think, cancel=c)
        elif kind == "review":
            label = "Reviewing the mod for crashes"

            def gen(c):
                return coder.review(name, think, cancel=c)
        elif kind == "playtest":
            label = "Testing in the cloud: " + short

            if b.get("rerun"):
                prev = coder.last_test(name) or {}
                label = "Re-running the last test: " + " ".join((prev.get("scenario") or "").split())[:60]

            def gen(c):
                return coder.playtest(name, text, think, cancel=c, auto_fix=bool(b.get("auto_fix", True)),
                                      rounds=max(0, min(20, int(b.get("rounds", 3)))), rerun=bool(b.get("rerun")),
                                      until_fixed=bool(b.get("until_fixed")) if "until_fixed" in b else None,
                                      hours=max(0.25, min(24.0, float(b.get("hours") or 3))))
        elif kind == "crash":
            label = "Fixing a game crash"
            from . import debugfix
            settled = debugfix.report(name, "crash", text)       # the user's report settles Qwen's last attempt
            msg = crash.message(name, text, b.get("when", ""))["text"] + "\n\n" + debugfix.prompt(name, text)

            def gen(c):
                dctx = debugfix.begin(name, text)
                if settled:
                    yield {"t": "status", "v": "Debug journal: the last fix -> " + settled}
                final, done_ev = "", None
                for ev in coder.turn(name, msg, think=think, cancel=c, require_change=True):
                    if ev["t"] == "done":
                        final, done_ev = ev.get("all") or ev.get("v") or "", ev
                        continue                     # recorded first, then finished
                    yield ev
                for w in debugfix.end(name, dctx, final):
                    yield {"t": "status", "v": "Debug journal: " + w}
                if done_ev:
                    yield done_ev
        else:
            m_test = coder.CHAT_TEST_RX.match(text or "")
            if m_test and m_test.group(1).strip():
                scenario = m_test.group(1).strip()
                label = "Testing in the cloud: " + " ".join(scenario.split())[:70]

                def gen(c):
                    return coder.playtest(name, scenario, think, cancel=c, auto_fix=True, rounds=3)
            else:
                label = "Chat: " + short

                def gen(c):
                    return coder.chat_then_test(name, text, b.get("attach"), b.get("images"), think, cancel=c)
        self.send({"job": projects.start_stream_job("qwen", name, gen, label=label), "kind": "qwen"})

    def api_playtest_status(self):
        from . import playtest
        p = projects.pdir(self.q["project"])
        sd = p / "playtest_saves"
        self.send(dict(playtest.tools(projects.settings(self.q["project"]).get("engine")),
                       engine=projects.settings(self.q["project"]).get("engine"),
                       saves=[str(f.relative_to(sd)) for f in sd.rglob("*") if f.is_file()] if sd.exists() else [],
                       saves_dir=str(sd), renderer=playtest.chosen_renderer(self.q["project"]),
                       renderers={r: {"label": playtest.RENDERERS[r], "missing": playtest.available(r)}
                                  for r in playtest.ORDER}))

    def api_playtest_probe(self):
        from . import playtest
        name = self.body()["project"]

        def work(j):
            playtest._renderer_file(name).unlink(missing_ok=True)
            out = playtest.probe(name, j.log)
            return ("This machine draws the game with: " + playtest.RENDERERS[out["renderer"]]) if out["renderer"] \
                else "No renderer could draw the original game on this machine (see the log)."
        self.send({"job": projects.start_job("playtest_probe", name, work)})

    def api_playtest_shot(self):
        from . import playtest
        sset = self.q.get("set", "shots")
        if sset not in ("shots", "shots_base", "report_shots") and not (sset.startswith("probe_") and sset[6:] in playtest.RENDERERS):
            raise ValueError("unknown screenshot set")
        self.send_file(projects.pdir(self.q["project"]) / "work" / "playtest" / sset / Path(self.q["f"]).name)

    def api_playtest_save(self):
        """Upload a save file for tests (raw body, ?project=&name=)."""
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n)
        self._consumed = n
        d = projects.pdir(self.q["project"]) / "playtest_saves"
        d.mkdir(exist_ok=True)
        (d / projects.safe_name(Path(self.q["name"]).name)).write_bytes(data)
        self.send({"ok": True})

    def api_review_lint(self):
        from . import review
        self.send({"issues": review.lint(self.q["project"])})

    def api_review_ack(self):
        """The user marks the current findings as checked (Export anyway, and don't ask again until files change)."""
        from . import review
        b = self.body()
        review.ack(b["project"], review.lint(b["project"]), b.get("reason") or "checked by the user", by="user")
        self.send({"ok": True})

    def api_review(self):
        b = self.body()
        self._sse(coder.review(b["project"], b.get("think", True)))

    def api_crash_prepare(self):
        from . import crash
        b = self.body()
        self.send(crash.message(b["project"], b.get("text", ""), b.get("when", "")))

    def api_plan(self):
        b = self.body()
        self._sse(coder.make_plan(b["project"], b["text"], b.get("think", True), b.get("images"),
                                  revise=bool(b.get("revise"))))

    def api_plan_get(self):
        self.send(coder.load_plan(self.q["project"]) or {})

    def api_plan_save(self):
        b = self.body()
        old = coder.load_plan(b["project"]) or {}

        def steps(pl):
            return "\n".join(f"{s.get('title', '')}: {s.get('detail', '')}" for s in pl.get("steps", [])
                             if s.get("status", "todo") == "todo")
        if old.get("steps") and steps(old) != steps(b["plan"]):
            memory.record_correction(b["project"], projects.settings(b["project"]).get("engine"), "plan_edit",
                                     f"plan for: {old.get('goal', old.get('request', ''))[:200]}",
                                     steps(old), steps(b["plan"]))
        if old.get("id") and not b["plan"].get("id"):
            b["plan"]["id"] = old["id"]          # an edit of the same plan, not a new one
        coder.save_plan(b["project"], b["plan"])
        self.send({"ok": True})

    def api_plan_build(self):
        b = self.body()
        running = projects.active_job(b["project"], "builder")
        if running:
            return self.send({"job": running.id, "already_running": True, "kind": running.kind})
        jid = projects.start_stream_job("plan_build", b["project"], lambda cancel: coder.build_plan(
            b["project"], b.get("think", True), b.get("only"), cancel=cancel, review_after=bool(b.get("review")),
            team=(bool(b["team"]) and b.get("only") is None) if "team" in b else None))
        self.send({"job": jid})

    def api_jobs_skip(self):
        projects.JOBS[self.body()["id"]].cancel.skip.set()
        self.send({"ok": True})

    def api_jobs_active(self):
        j = projects.active_job(self.q["project"], self.q.get("kind", "builder"))
        self.send({"job": j.id if j else None, "events": len(j.events) if j else 0, "kind": j.kind if j else None})

    def api_jobs_stream(self):
        """Server-sent events of a background job, from event #from (negative = the last N). Survives reconnects:
        the job keeps running whether or not anyone is watching."""
        j = projects.JOBS[self.q["id"]]
        start = int(self.q.get("from", 0))
        if start < 0:
            start = max(0, len(j.events) + start)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        i = start
        try:
            self.wfile.write(b"data: " + json.dumps({"t": "_from", "v": i}).encode() + b"\n\n")   # absolute position
            self.wfile.flush()
            while True:
                with j.cond:
                    if i >= len(j.events):
                        j.cond.wait(timeout=15)
                    batch = j.events[i:]
                if not batch:
                    self.wfile.write(b": keepalive\n\n")      # keeps proxies and browsers from closing the stream
                    self.wfile.flush()
                    continue
                for ev in batch:
                    self.wfile.write(b"data: " + json.dumps(ev, ensure_ascii=False).encode() + b"\n\n")
                    i += 1
                    if ev.get("t") == "job_end":
                        self.wfile.flush()
                        return
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

    def api_chat_history(self):
        self.send(coder.load_chat(self.q["project"]))

    def api_chat_clear(self):
        coder.save_chat(self.body()["project"], [])
        self.send({"ok": True})

    def api_build_plugins(self):
        name = self.body()["project"]
        self.send({"job": projects.start_job("build", name, lambda j: coder.build_plugins(name, j.log))})

    # --- art -----------------------------------------------------------------
    def api_art_generate(self):
        b = self.body()
        name = b.pop("project")
        init = None
        if b.get("init_b64"):
            init = base64.b64decode(b.pop("init_b64").split(",")[-1])
        elif str(b.get("init_path") or "").startswith("art:"):   # a picture from the Art gallery (Animate's end frames)
            init = (projects.pdir(name) / "art" / Path(b.pop("init_path")[4:]).name).read_bytes()
        elif b.get("init_path"):
            init = art.read_game_image(name, b.pop("init_path"))
        b.pop("init_path", None)
        b.pop("init_b64", None)

        # remembered so the character library's training sets use the same settings
        projects.save_settings(name, {"art_last": {k: b[k] for k in ("style", "width", "height", "check",
                                                                     "check_tries") if k in b}})

        def run(j):
            j.log("Generating (first run downloads and loads the image model) ...")
            return art.generate(name, init_image=init, **b)
        self.send({"job": projects.start_job("art", name, run)})

    def api_layout_library(self):
        from . import layout
        name = self.q["project"]
        self.send({"library": [dict(e, pose=layout.pose_summary(e.get("tags", ""))) for e in layout.library(name)],
                   "status": layout.status()})

    def api_art_models(self):
        name = self.q.get("project")
        st = art.status()
        self.send({"models": st["models"], "selected": art.model_id(name) if name else "sdxl",
                   "available": st.get("available"), "art_error": st.get("error", "")})   # not "error": the UI would drop the list

    def api_art_model(self):
        b = self.body()
        if b["model"] not in art.MODELS:
            raise ValueError("unknown model")
        projects.save_settings(b["project"], {"art_model": b["model"]})
        self.send({"selected": b["model"], "downloaded": art.downloaded(b["model"])})

    def api_art_download(self):
        b = self.body()
        mid = b["model"]
        if mid not in art.MODELS:
            raise ValueError("unknown model")
        self.send({"job": projects.start_job("art_download", b.get("project", ""), lambda j: art.download(mid, j.log))})

    # --- animate (Wan 2.2 first + last frame) ------------------------------------------------------------------
    def api_anim_status(self):
        from . import animate
        self.send(animate.status())

    def api_anim_download(self):
        from . import animate
        self.send({"job": projects.start_job("anim_download", self.body().get("project", ""),
                                             lambda j: animate.download(j.log))})

    def api_anim_make(self):
        from . import animate
        b = self.body()
        name = b["project"]
        if not b.get("start"):
            raise ValueError("pick a start picture")
        keys = ("end", "prompt", "seconds", "loop", "size", "quality", "seed", "formats", "sprite_frames",
                "sprite_w", "sprite_h", "sheet_cols", "remove_bg", "colors", "pixel", "out_fps")
        kw = {k: b[k] for k in keys if k in b and b[k] not in ("", None)}
        for k in ("seconds", "out_fps"):
            if k in kw:
                kw[k] = float(kw[k])
        for k in ("seed", "sprite_frames", "sprite_w", "sprite_h", "sheet_cols", "colors"):
            if k in kw:
                kw[k] = int(kw[k])

        def run(j):
            def prog(done, total):
                j.progress = [int(done), int(total)]
            return animate.make(name, b["start"], progress=prog, say=j.log, cancel=j.cancel, **kw)
        self.send({"job": projects.start_job("animate", name, run)})

    def api_anim_list(self):
        from . import animate
        self.send(animate.listing(self.q["project"]))

    def api_anim_file(self):
        from . import animate
        self.send_file(animate.file_path(self.q["project"], self.q["f"]), download=bool(self.q.get("dl")))

    def api_anim_place(self):
        from . import animate
        b = self.body()
        self.send({"path": animate.place(b["project"], b["stem"], b["target"], b.get("what"))})

    def api_anim_queue(self):
        from . import animate
        name = self.q["project"]
        self.send({"items": [x for x in animate.queue(name) if x["status"] in ("queued", "running", "failed")
                             or not x.get("reported")][-30:], "state": animate.queue_state(),
                   "busy": animate.qwen_busy()})

    def api_anim_queue_add(self):
        from . import animate
        b = self.body()
        spec = {k: v for k, v in b.items() if k != "project"}
        item = animate.enqueue(b["project"], spec, by="user")
        animate.kick()
        self.send(item)

    def api_anim_queue_remove(self):
        from . import animate
        b = self.body()
        animate.remove(b["project"], b["id"])
        self.send({"ok": True})

    def api_anim_queue_start(self):
        from . import animate
        animate.start_now()
        self.send({"ok": True, "state": animate.queue_state()})

    def api_anim_delete(self):
        from . import animate
        b = self.body()
        animate.delete(b["project"], b["stem"])
        self.send({"ok": True})

    # --- manga effects -----------------------------------------------------------------------------------------
    def api_effects_kinds(self):
        from . import effects
        self.send({"kinds": [{"id": k, "label": effects.LABELS[k]} for k in effects.KINDS]})

    def api_effects_apply(self):
        from . import effects
        b = self.body()
        name = b["project"]
        self.send({"job": projects.start_job("effects", name, lambda j: effects.apply(
            name, b["source"], b.get("effects") or [], b.get("mode") or "auto", b.get("characters") or None,
            j.log, float(b["strength"]) if b.get("strength") else None))})

    # --- sound -------------------------------------------------------------------------------------------------
    def api_sound_status(self):
        from . import sound
        self.send(sound.status())

    def api_sound_download(self):
        from . import sound
        self.send({"job": projects.start_job("sound_download", self.body().get("project", ""),
                                             lambda j: sound.download(j.log))})

    def api_sound_generate(self):
        from . import sound
        b = self.body()
        name = b["project"]

        def run(j):
            files = sound.generate(name, b.get("prompt", ""), seconds=float(b.get("seconds") or 3),
                                   count=max(1, min(8, int(b.get("count") or 1))), steps=int(b.get("steps") or 100),
                                   loop=bool(b.get("loop")), seed=int(b.get("seed", -1)), progress=j.log)
            if b.get("target"):
                for f in files[:1]:
                    j.log("placed: " + ", ".join(sound.place(name, f, b["target"])))
            return files
        self.send({"job": projects.start_job("sound", name, run)})

    def api_sound_list(self):
        from . import sound
        self.send(sound.listing(self.q["project"]))

    def api_sound_file(self):
        self.send_file(projects.pdir(self.q["project"]) / "sound" / Path(self.q["f"]).name)

    def api_sound_place(self):
        from . import sound
        b = self.body()
        self.send({"paths": sound.place(b["project"], b["file"], b["target"])})

    def api_sound_delete(self):
        b = self.body()
        d = projects.pdir(b["project"]) / "sound"
        f = d / Path(b["file"]).name
        for x in (f, d / (f.name + ".json")):
            if x.exists():
                x.unlink()
        self.send({"ok": True})

    def api_sound_game(self):
        from . import sound
        self.send(sound.game_sounds(self.q["project"]))

    def api_sound_game_file(self):
        """Play a sound that's already in the game (decrypting RPG Maker audio; GameMaker from the Prepare export)."""
        p = projects.pdir(self.q["project"])
        rel = self.q["path"]
        if rel.startswith("sound:"):
            nm = projects.safe_name(rel[6:])
            for ext in ("ogg", "wav"):
                f = p / "work" / "sounds" / f"{nm}.{ext}"
                if f.exists():
                    return self.send_file(f)
            raise FileNotFoundError("that sound isn't embedded in data.win (or Prepare hasn't run)")
        f = projects.resolve(self.q["project"], "game/" + rel)
        if f.suffix.lower() in (".rpgmvo", ".ogg_", ".m4a_"):
            key = art.rpgm_key(p / "game")
            data = art.rpgm_decrypt(f.read_bytes(), key)
            ctype = "audio/mp4" if f.suffix.lower() == ".m4a_" else "audio/ogg"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_file(f)

    def api_art_list(self):
        d = projects.pdir(self.q["project"]) / "art"
        self.send(sorted((f.name for f in d.glob("*.png")), reverse=True))

    def api_art_file(self):
        self.send_file(projects.pdir(self.q["project"]) / "art" / Path(self.q["f"]).name)

    def api_art_place(self):
        b = self.body()
        self.send({"path": art.place(b["project"], b["file"], b["target"])})

    def api_game_image(self):
        data = art.read_game_image(self.q["project"], self.q["path"])
        if self.q.get("thumb"):
            from io import BytesIO
            from PIL import Image
            im = Image.open(BytesIO(data)).convert("RGBA")
            t = max(32, min(512, int(self.q["thumb"])))
            if max(im.size) < t:
                k = max(1, t // max(im.size))
                im = im.resize((im.width * k, im.height * k), Image.NEAREST)
            im.thumbnail((t, t))
            buf = BytesIO()
            im.save(buf, "PNG")
            data = buf.getvalue()
        self.send(data, ctype="image/png")

    # --- game style --------------------------------------------------------------
    def api_style(self):
        from . import style
        name = self.q["project"]
        cfg = style.config_for(name)
        self.send({"config": cfg, "characters": style.characters(cfg), "model": art.model_id(name),
                   "trigger": style.style_trigger(name), "warnings": style.balance_warnings(cfg),
                   "candidates": style.candidates(name) if self.q.get("candidates") else None})

    def api_style_save(self):
        from . import style
        b = self.body()
        name = b.pop("project")
        allowed = {k: b[k] for k in ("refs", "ref_strength", "use_refs", "train", "use_lora", "lora_scale", "char_refs") if k in b}
        self.send(style.save_config(name, allowed))

    def api_characters(self):
        from . import characters
        self.send(characters.load(self.q["project"]))

    def api_characters_find(self):
        from . import characters
        name = self.body()["project"]
        self.send({"job": projects.start_job("characters", name, lambda j: characters.find(
            name, j.log, lambda d, t: setattr(j, "progress", [d, t])))})

    def api_characters_rename(self):
        from . import characters
        b = self.body()
        self.send({"ok": characters.rename(b["project"], b["old"], b["new"])})

    def api_characters_apply(self):
        from . import characters
        b = self.body()
        added = characters.apply(b["project"], int(b.get("per_character", 12)), b.get("only"))
        self.send({"added": added})

    def api_style_add_art(self):
        from . import style
        b = self.body()
        self.send(style.add_art(b["project"], b.get("files") or [], b.get("character", "")))

    def api_style_look(self):
        from . import style
        b = self.body()
        self.send({"look": style.set_look(b["project"], b["name"], b.get("look", ""))})

    def api_style_test(self):
        from . import style
        b = self.body()
        name = b["project"]

        def run(j):
            return style.test_characters(name, j.log, lambda d, t: setattr(j, "progress", [d, t]), b.get("only"))
        self.send({"job": projects.start_job("style_test", name, run)})

    def api_style_train(self):
        from . import style
        b = self.body()
        name = b["project"]

        def run(j):
            def prog(done, total):
                j.progress = [done, total]
            return style.train(name, j.log, j.cancel, prog, b.get("steps"))
        self.send({"job": projects.start_job("style_train", name, run)})

    # --- XUnity.AutoTranslator live endpoint -------------------------------
    def xunity(self):
        # /xunity/<key>/translate  or  /xunity/<key>/<project>/translate   ?from=ja&to=en&text=...
        parts = self.route.strip("/").split("/")
        if len(parts) < 3 or parts[1] != config.STUDIO_KEY:
            return self.send("bad key", 403, "text/plain")
        project = parts[2] if len(parts) == 4 else ""
        q = self.q
        text = q.get("text", "")
        s = {}
        if project:
            try:
                s = projects.settings(project)
            except FileNotFoundError:
                s = {}
        tgt = LANG.get(q.get("to", ""), q.get("to") or s.get("target", "English"))
        src = LANG.get(q.get("from", ""), q.get("from", ""))
        res, _ = translate.run([{"id": "x", "text": text, "ctx": "live in-game text (Unity)"}], src, tgt,
                               s.get("glossary"), s.get("notes", ""), project=project or "xunity")
        self.send(res.get("x", text), ctype="text/plain")


def direct_url():
    """Public address of the direct port, from the variables Vast puts in every instance."""
    ip = os.environ.get("PUBLIC_IPADDR", "")
    ext = os.environ.get(f"VAST_TCP_PORT_{config.PORT}", "")
    return f"http://{ip}:{ext}" if ip and ext else ""


def main():
    projects.auto_backup_loop()
    threading.Thread(target=projects.auto_restore, daemon=True).start()
    from . import animate
    threading.Thread(target=animate.watch, daemon=True).start()     # Qwen's queued ANIMATE requests
    servers = []
    direct = ThreadingHTTPServer((config.HOST, config.PORT), Req)
    direct.daemon_threads, direct.trusted = True, False
    servers.append(direct)
    print(f"Mod Studio {__version__}: direct  http://{config.HOST}:{config.PORT}  (key: {config.STUDIO_KEY})"
          + (f"  public: {direct_url()}" if direct_url() else ""), flush=True)
    if config.PORTAL_PORT:
        try:
            portal = ThreadingHTTPServer(("127.0.0.1", config.PORTAL_PORT), Req)
            portal.daemon_threads, portal.trusted = True, True
            servers.append(portal)
            print(f"Mod Studio {__version__}: portal  http://127.0.0.1:{config.PORTAL_PORT}  "
                  "(for the Vast Instance Portal button; no key, Vast's login protects it)", flush=True)
        except OSError as e:
            print(f"portal listener off: {e}", flush=True)
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == "__main__":
    main()
