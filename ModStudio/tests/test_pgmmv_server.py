"""Pixel Game Maker MV through the real server, the way the UI drives it (fake model).
Run: python3 tests/test_pgmmv_server.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey", MODSTUDIO_PORT="17863",
                  MODSTUDIO_PORTAL_PORT="17873", MODSTUDIO_LLM_URL="http://127.0.0.1:18003/v1", MODSTUDIO_BATCH="7")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_pgmmv import KEY, make_game  # noqa: E402
from studio import pgmm_crypto  # noqa: E402

os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey")   # test_pgmmv set its own


def req(path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request("http://127.0.0.1:17863" + path, data=data,
                               method=method or ("POST" if data is not None else "GET"),
                               headers={"X-Key": "testkey", "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=120) as resp:
        out = resp.read()
    try:
        return json.loads(out)
    except (ValueError, UnicodeDecodeError):
        return out


def wait(job, allow_error=False):
    for _ in range(600):
        j = req("/api/jobs?id=" + job)
        if j["done"]:
            assert allow_error or not j["error"], j
            return j
        time.sleep(0.2)
    raise TimeoutError(job)


def main():
    fake = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_llm.py"), "18003"])
    srv = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=ROOT, env=os.environ.copy())
    try:
        for _ in range(50):
            try:
                req("/api/status")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        req("/api/projects", {"name": "Pixel Quest"})
        src = TMP / "src" / "PixelQuest"
        make_game(src)
        z = TMP / "game.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for f in src.rglob("*"):
                zf.write(f, Path("PixelQuest") / f.relative_to(src))
        req("/api/upload?project=Pixel_Quest&file=game.zip&offset=0", raw=z.read_bytes(), method="PUT")
        an = wait(req("/api/import", {"project": "Pixel_Quest", "file": "game.zip"})["job"])["result"]
        assert an["engine"] == "pgmmv", an
        wait(req("/api/prepare", {"project": "Pixel_Quest"})["job"])
        # the spec download starts in the background: it may fail here (no network); that's fine
        time.sleep(1)
        tree = json.dumps(req("/api/tree?project=Pixel_Quest&sub=work&depth=2"))
        assert "pgmmv" in tree, tree[:500]
        f = req("/api/file?project=Pixel_Quest&path=work/pgmmv/views/overview.txt")
        assert "textList" in json.dumps(f), str(f)[:300]
        pl = req("/api/plugins?project=Pixel_Quest")
        assert pl["plugins"] and pl["plugins"][0]["name"] == "ShakePlus" and pl["plugins"][0]["on"], pl
        ds = req("/api/docs/status?project=Pixel_Quest")
        assert "pgmmv" in ds["docs"] and ds["docs"]["pgmmv"]["downloaded"], ds
        assert "rpgmaker" not in ds["docs"], ds
        lint = req("/api/review/lint?project=Pixel_Quest")
        assert isinstance(lint, dict), lint
        wait(req("/api/extract", {"project": "Pixel_Quest"})["job"])
        req("/api/project/settings", {"name": "Pixel_Quest", "source": "Japanese", "target": "English"})
        wait(req("/api/translate", {"project": "Pixel_Quest"})["job"])
        rows = req("/api/strings?project=Pixel_Quest&filter=done")["rows"]
        assert len(rows) == 3 and all(r["out"].startswith("EN<") for r in rows), rows
        name = wait(req("/api/export", {"project": "Pixel_Quest"})["job"])["result"]
        data = req(f"/api/download?project=Pixel_Quest&file={name}")
        zp = TMP / "out.zip"
        zp.write_bytes(data)
        with zipfile.ZipFile(zp) as zz:
            names = zz.namelist()
            root = [n for n in names if n.endswith("Resources/data/project.json")][0].rsplit("Resources/", 1)[0]
            pj = zz.read(root + "Resources/data/project.json")
            hero = zz.read(root + "Resources/img/hero.png")
        assert pgmm_crypto.is_encrypted(pj) and pgmm_crypto.is_encrypted(hero)
        doc = json.loads(pgmm_crypto.decrypt(pj, KEY))
        texts = [n for n in doc["textList"] if not n.get("folder")]
        assert texts[0]["text"]["en_US"].startswith("EN<") and texts[0]["text"]["ja_JP"].startswith("EN<")
        print("  pgmmv server OK (upload, detect, prepare/decrypt, views, plugins card, docs status, lint, extract, "
              "translate, export re-encrypted)")
        print("ALL PGMMV SERVER TESTS PASSED")
    finally:
        srv.terminate()
        fake.terminate()


if __name__ == "__main__":
    main()
