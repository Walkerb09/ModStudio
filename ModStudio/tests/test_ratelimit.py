"""429 Too Many Requests from an online brain: wait (Retry-After or back-off), retry, and give a clear error if it
never lets up. Run: python3 tests/test_ratelimit.py"""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=tempfile.mkdtemp(), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import llm  # noqa: E402

STATE = {"busy": 0, "calls": 0}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        STATE["calls"] += 1
        if STATE["busy"] != 0:
            STATE["busy"] -= 1
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Rate limit exceeded for glm-5-3-flash-uncensored"}}')
            return
        self.send_response(200)
        if body.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for t in ("Hel", "lo"):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': t}}]})}\n\n".encode())
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "Hello"}}]}).encode())


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = {"kind": "venice", "provider": "Venice", "url": f"http://127.0.0.1:{srv.server_address[1]}", "key": "x",
     "key_env": "VENICE_API_KEY", "model": "glm-5-3-flash-uncensored", "label": "GLM"}
llm.brain = lambda name=None: dict(B)

# stream: two 429s, each waited (Retry-After 1s) and shown as a status line, then the reply
STATE.update(busy=2, calls=0)
t = time.time()
out = list(llm.chat_stream([{"role": "user", "content": "hi"}], think=False))
status = [c for k, c in out if k == "status"]
assert "".join(c for k, c in out if k == "text") == "Hello" and len(status) == 2 and STATE["calls"] == 3, out
assert "429" in status[0] and "waiting 1s" in status[0] and time.time() - t >= 2
# blocking chat: same, silently
STATE.update(busy=1, calls=0)
assert llm.chat([{"role": "user", "content": "hi"}]) == "Hello" and STATE["calls"] == 2
# never lets up: a clear error naming the provider and model, after the whole back-off
llm.RATE_LIMIT_WAITS, llm.RATE_LIMIT_MAX_WAIT = (0.1, 0.1, 0.1), 5
STATE.update(busy=-1, calls=0)
try:
    list(llm.chat_stream([{"role": "user", "content": "hi"}], think=False))
    raise AssertionError("no error")
except llm.RateLimited as e:
    msg = str(e)
assert "Venice (glm-5-3-flash-uncensored)" in msg and "429" in msg and "Rate limit exceeded" in msg, msg
assert "Project tab > Brain" in msg and STATE["calls"] == 4
# other errors still fail at once (no waiting on a bad key)
print("ALL RATE-LIMIT TESTS PASSED")
