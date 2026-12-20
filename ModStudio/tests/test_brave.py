"""Brave Search API (fake local server) with DuckDuckGo fallback, and the Godot install guard.
Run: python3 tests/test_brave.py"""
import http.server
import json
import os
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
os.environ.pop("BRAVE_API_KEY", None)
sys.path.insert(0, str(ROOT))
from studio import godot, web  # noqa: E402

SEEN = []


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        SEEN.append({"path": self.path, "token": self.headers.get("X-Subscription-Token")})
        if self.headers.get("X-Subscription-Token") != "good-key":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":"bad key"}')
            return
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        body = {"query": {"original": q["q"][0]}, "web": {"results": [
            {"title": "Godot 4 &amp; GDScript docs", "url": "https://docs.godotengine.org/en/stable/",
             "description": "The official <strong>Godot</strong> manual."},
            {"title": "dup", "url": "https://docs.godotengine.org/en/stable/", "description": "x"},
            {"title": "Forum thread", "url": "https://forum.godotengine.org/t/1", "description": "await vs yield"}]}}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
web.BRAVE_URL = f"http://127.0.0.1:{srv.server_address[1]}/res/v1/web/search"
DDG = ('<div class="result"><a rel="nofollow" class="result__a" href="https://example.org/ddg">From DuckDuckGo</a>'
       '<a class="result__snippet" href="y">fallback works</a></div>')
web._get = lambda url, timeout=20: (DDG.encode(), "text/html", url)   # no real network in tests

# no key: DuckDuckGo, Brave never contacted
res = web.search("godot await")
assert res[0]["title"] == "From DuckDuckGo" and web.LAST_ENGINE["name"] == "DuckDuckGo" and not SEEN, res

# good key: Brave results, key only in the header (never the URL), tags/entities cleaned, duplicates dropped
os.environ["BRAVE_API_KEY"] = "good-key"
res = web.search("godot 4 await signal", n=6)
assert web.LAST_ENGINE["name"] == "Brave" and len(res) == 2, res
assert res[0]["title"] == "Godot 4 & GDScript docs" and res[0]["snippet"] == "The official Godot manual.", res
assert SEEN[-1]["token"] == "good-key" and "good-key" not in SEEN[-1]["path"] and "q=godot+4+await" in SEEN[-1]["path"]
out = web.tool_search("godot 4 await signal")
assert out.startswith(web.NOTICE) and "docs.godotengine.org" in out and "good-key" not in out

# bad key (or Brave down): falls back to DuckDuckGo without failing the search
os.environ["BRAVE_API_KEY"] = "bad-key"
res = web.search("godot await")
assert res[0]["title"] == "From DuckDuckGo" and web.LAST_ENGINE["name"] == "DuckDuckGo", res
os.environ.pop("BRAVE_API_KEY")

# Godot: a second install while one runs is refused at once, not left waiting
godot._install_lock.acquire()
try:
    godot.install(lambda m: None)
    raise AssertionError("second install wasn't refused")
except RuntimeError as e:
    assert "already being installed" in str(e)
finally:
    godot._install_lock.release()
print("ALL BRAVE + GODOT-GUARD TESTS PASSED")
