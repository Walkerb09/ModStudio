"""A fake OpenAI-compatible server for testing Mod Studio without a GPU."""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"data": [{"id": "modstudio"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user = req["messages"][-1]["content"]
        user = user if isinstance(user, str) else user[0]["text"]
        system = req["messages"][0]["content"] if req["messages"][0]["role"] == "system" else ""
        plugins_js = ('<<<FILE mod/files/www/js/plugins.js\nvar $plugins = [\n{"name":"MS_Test","status":true,'
                      '"description":"t","parameters":{}}\n];\n>>>END')
        if "Lines (JSON):" in user:
            items = json.loads(user.split("Lines (JSON):\n", 1)[1])
            out = {it["id"]: "EN<" + it["text"] + ">" for it in items}
            answer = "<think>hmm</think>```json\n" + json.dumps(out, ensure_ascii=False) + "\n```"
        elif "PLAN MODE" in system:
            if "[SEARCH" in user:
                answer = ('Found it.\n<<<PLAN\n{"goal":"Add an elixir sold by a plugin","steps":['
                          '{"title":"Plugin","detail":"write MS_Test.js","files":["mod/files/www/js/plugins/MS_Test.js"]},'
                          '{"title":"Item","detail":"patch Items.json","files":["mod/files/www/data/Items.json"]}],'
                          '"test":"open the shop"}\n>>>END')
            else:
                answer = "Exploring.\n<<<SEARCH ポーション>>>\n<<<LIST game/www/data>>>"
        elif "CORRECTIONS:" in user:
            answer = json.dumps({"rules": [{"text": "Keep a calm, formal tone for villagers", "scope": "translate",
                                            "same_as": None, "evidence": []}]})
        elif "remember this" in user:
            answer = ("<<<NOTE Items are defined in www/data/Items.json>>>\n"
                      "<<<HABIT [code] Use 4-space indentation in JavaScript>>>\nNoted.")
        elif "[ART" in user:
            answer = "Okay, noted the art result."
        elif "make art" in user:
            answer = ('Looking at the old picture and making a new one.\n<<<READ game/www/img/pic.png>>>\n'
                      '<<<ART\n{"target": "www/img/pictures/new.png", "prompt": "a sunset", "width": 64, "height": 64}\n>>>END')
        elif "Automatic checks found problems" in user:
            answer = ("Fixed.\n<<<FILE mod/files/www/js/plugins/MS_Test.js\n// fixed\nvar ok = 1;\n>>>END\n" + plugins_js)
        elif "implement ONLY step 1" in user:
            answer = "<<<FILE mod/files/www/js/plugins/MS_Test.js\nfunction (\n>>>END"   # broken on purpose
        elif "implement ONLY step 2" in user:
            answer = ('<<<PATCH mod/files/www/data/Items.json\n[{"op":"add","path":"/-","value":'
                      '{"id":2,"name":"Elixir","description":"Heals"}}]\n>>>END\nDone.')
        elif "[READ " in user:
            answer = ('Done.\n<<<FILE mod/files/www/js/plugins/MS_Test.js\n// test plugin\n>>>END\n' + plugins_js + '\n'
                      '<<<PATCH mod/files/www/data/Items.json\n[{"op":"add","path":"/-","value":{"id":3,"name":"Ether","description":"MP"}}]\n>>>END')
        elif "file analysis" in user:
            answer = "Overview: test game."
        else:
            answer = "Let me look.\n<<<READ game/www/data/Items.json 1-5>>>"
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ["<think>planning", "</think>"] + re.findall(r".{1,25}", answer, re.S):
                chunk = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        body = json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
