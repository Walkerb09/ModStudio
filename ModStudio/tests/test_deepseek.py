"""DeepSeek V4.1 (Refuseless) as a per-project brain, against a fake OpenAI-style server. Run: python3 tests/test_deepseek.py"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
SEEN = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, raw=None, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(raw if raw is not None else json.dumps(obj).encode())

    def do_GET(self):
        SEEN.append(("GET", self.server.who, self.path, self.headers.get("Authorization"), None))
        self._send(200, {"data": [{"id": "deepseek-v4.1-flash-abliterated"}, {"id": "modstudio"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(("POST", self.server.who, self.path, self.headers.get("Authorization"), body))
        if self.server.who == "remote" and body.get("model") == "nope":
            return self._send(402, {"error": "no credits"})
        if body.get("stream"):
            chunks = [{"choices": [{"delta": {"reasoning_content": "thinking..."}}]},
                      {"choices": [{"delta": {"content": "hello "}}]},
                      {"choices": [{"delta": {"content": "from " + self.server.who}, "finish_reason": "stop"}]}]
            raw = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"
            return self._send(200, raw=raw, ctype="text/event-stream")
        self._send(200, {"choices": [{"message": {"content": "answer from " + self.server.who,
                                                  "reasoning_content": "hidden"}}]})


def serve(who):
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    s.who = who
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_address[1]}/v1"


LOCAL, REMOTE, VENICE = serve("local"), serve("remote"), serve("venice")
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k", MODSTUDIO_LLM_URL=LOCAL,
                  REFUSELESS_URL=REMOTE, REFUSELESS_API_KEY="rk-test", VENICE_URL=VENICE, VENICE_API_KEY="vk-test")
sys.path.insert(0, str(ROOT))
from studio import config, llm, projects  # noqa: E402


def main():
    projects.create("ds")
    projects.create("qw")
    projects.save_settings("ds", {"llm": "deepseek", "llm_model": "deepseek-v4.1-flash-abliterated"})

    # a DeepSeek project: goes to Refuseless with the key, no Qwen-only fields, thinking -> reasoning_effort
    with llm.for_project("ds"):
        assert llm.chat([{"role": "user", "content": "hi"}], think=True) == "answer from remote"
    _, who, path, auth, body = SEEN[-1]
    assert who == "remote" and path == "/v1/chat/completions" and auth == "Bearer rk-test"
    assert body["model"] == "deepseek-v4.1-flash-abliterated" and body["reasoning_effort"] == "high"
    assert "chat_template_kwargs" not in body and "top_k" not in body and "min_p" not in body
    with llm.for_project("ds"):
        out = list(llm.chat_stream([{"role": "user", "content": "hi"}], think=False))
    assert ("think", "thinking...") in out and "".join(c for k, c in out if k == "text") == "hello from remote"
    assert SEEN[-1][4]["reasoning_effort"] == "off" and SEEN[-1][4]["stream"] is True
    assert llm.ACTIVE[0] == 0                      # online calls don't count as GPU work
    print("  deepseek OK (Refuseless URL + key, abliterated model, reasoning_effort, stream with reasoning)")

    # only uncensored models: a censored or unknown id in the settings falls back to the abliterated default
    for bad in ("deepseek-v4.1-flash-fast", "kimi-k3.1-pro", ""):
        projects.save_settings("ds", {"llm_model": bad})
        assert llm.brain("ds")["model"] == "deepseek-v4.1-flash-abliterated", bad
    projects.save_settings("ds", {"llm_model": "deepseek-v4.1-flash-abliterated-fast"})
    assert llm.brain("ds")["model"] == "deepseek-v4.1-flash-abliterated-fast"
    assert all("abliterated" in m for m in llm.DEEPSEEK_MODELS)
    print("  uncensored only OK")

    # a Qwen project (and the default) still uses the local server, its own key, and Qwen's fields
    with llm.for_project("qw"):
        assert llm.chat([{"role": "user", "content": "hi"}]) == "answer from local"
    _, who, _, auth, body = SEEN[-1]
    assert who == "local" and "rk-test" not in (auth or "") and "chat_template_kwargs" in body
    assert body["model"] == config.LLM_MODEL
    print("  qwen OK (local server, key never sent there)")

    # threads without a project use the last project used; jobs carry their project
    with llm.for_project("ds"):
        pass
    r = {}
    t = threading.Thread(target=lambda: r.update(b=llm.brain()["kind"]))
    t.start()
    t.join()
    assert r["b"] == "deepseek"
    jid = projects.start_job("qwen", "qw", lambda j: llm.brain()["kind"])
    while not projects.JOBS[jid].done:
        pass
    assert projects.JOBS[jid].result == "qwen"
    print("  routing OK (jobs use their project; helper threads the last one)")

    # health + clear errors
    h = llm.health("ds")
    assert not h["ok"] and "doesn't list" in h["error"]          # the -fast model isn't offered right now
    projects.save_settings("ds", {"llm_model": "deepseek-v4.1-flash-abliterated"})
    h = llm.health("ds")
    assert h["ok"] and h["brain"] == "deepseek" and SEEN[-1][3] == "Bearer rk-test"
    key = config.REFUSELESS_API_KEY
    config.REFUSELESS_API_KEY = ""
    try:
        with llm.for_project("ds"):
            llm.chat([{"role": "user", "content": "x"}], retries=1)
        raise AssertionError("no key accepted")
    except RuntimeError as e:
        assert "REFUSELESS_API_KEY" in str(e)
    assert not llm.health("ds")["ok"]
    config.REFUSELESS_API_KEY = key
    llm.DEEPSEEK_MODELS["nope"] = "x"
    projects.save_settings("ds", {"llm_model": "nope"})
    try:
        with llm.for_project("ds"):
            llm.chat([{"role": "user", "content": "x"}], retries=1)
        raise AssertionError("402 not reported")
    except RuntimeError as e:
        assert "out of credits" in str(e)
    del llm.DEEPSEEK_MODELS["nope"]
    st = projects.settings("ds")
    assert "rk-test" not in json.dumps(st)                     # the key is never stored in the project
    print("  errors OK (no key, no credits) and the key is never saved")

    # the coder's turn marks itself local or not (the Animate queue only waits for Qwen)
    from studio import coder
    seen = {}

    def fake(name, *a):
        seen["turns"] = coder.TURNS[0]
        seen["brain"] = llm.brain()["kind"]
        yield {"t": "done"}
    old = coder._turn
    coder._turn = fake
    try:
        list(coder.turn("ds", "hi"))
        assert seen == {"turns": 0, "brain": "deepseek"}
        list(coder.turn("qw", "hi"))
        assert seen == {"turns": 1, "brain": "qwen"}
    finally:
        coder._turn = old
    # Venice: private + uncensored models only, its own system prompt and web search off, thinking switch
    projects.create("vn")
    projects.save_settings("vn", {"llm": "venice", "llm_model": "deepseek-v4-1-flash-uncensored"})
    with llm.for_project("vn"):
        assert llm.chat([{"role": "user", "content": "hi"}], think=False) == "answer from venice"
    _, who, path, auth, body = SEEN[-1]
    assert who == "venice" and auth == "Bearer vk-test" and body["model"] == "deepseek-v4-1-flash-uncensored"
    assert body["venice_parameters"] == {"include_venice_system_prompt": False, "enable_web_search": "off"}
    assert body["reasoning"] == {"enabled": False} and "reasoning_effort" not in body
    assert "chat_template_kwargs" not in body and "rk-test" not in json.dumps(body)
    with llm.for_project("vn"):
        llm.chat([{"role": "user", "content": "hi"}], think=True)
    assert SEEN[-1][4]["reasoning_effort"] == "high" and "reasoning" not in SEEN[-1][4]
    for bad in ("deepseek-v4-1-flash", "qwen-3-6-plus", "abliteration-abliterated-model-large-flash",
                "e2ee-deepseek-v4-1-flash-1017-abliterated", "claude-opus-4-8"):
        projects.save_settings("vn", {"llm_model": bad})           # censored, anonymized or E2EE: never used
        assert llm.brain("vn")["model"] == "deepseek-v4-1-flash-uncensored", bad
    k = config.VENICE_API_KEY
    config.VENICE_API_KEY = ""
    try:
        with llm.for_project("vn"):
            llm.chat([{"role": "user", "content": "x"}], retries=1)
        raise AssertionError("no key accepted")
    except RuntimeError as e:
        assert "VENICE_API_KEY" in str(e) and "Venice" in str(e)
    config.VENICE_API_KEY = k
    with llm.for_project("ds"):
        llm.chat([{"role": "user", "content": "x"}])
    assert "vk-test" not in (SEEN[-1][3] or "") and SEEN[-1][1] == "remote"   # each key only to its own host
    print("  venice OK (private uncensored only, no Venice system prompt / web search, reasoning switch, own key)")
    # getting its bearings: MODMAP in one call, more rounds/tools/history for online brains
    pd = projects.pdir("ds")
    (pd / "mod" / "files" / "js").mkdir(parents=True, exist_ok=True)
    (pd / "mod" / "files" / "js" / "a.js").write_text("// a")
    (pd / "mod" / "files" / "js" / "b.js").write_text("// b")
    from studio import memory
    memory.remember_ai_files(pd, [{"ok": True, "kind": "file", "path": "mod/files/js/a.js"}], "add the shop")
    (pd / "mod" / "files" / "js" / "a.js").write_text("// a, edited by hand")
    coder.save_plan("ds", {"goal": "translate", "steps": [{"title": "menus", "status": "done"},
                                                          {"title": "dialogue", "status": "todo"}]})
    blob, calls, _ = coder.run_tools("ds", "Let me look.\n<<<MODMAP>>>")
    assert blob.startswith("[MODMAP]") and "2 file(s) in mod/" in blob and "add the shop" in blob
    assert "(edited since)" in blob and "[done] menus" in blob and "[todo] dialogue" in blob
    assert coder.tools_per_reply("ds") == 40 and coder.tools_per_reply("qw") == 8
    rounds = {}

    def always_read(msgs, **kw):
        rounds[llm.brain()["kind"]] = rounds.get(llm.brain()["kind"], 0) + 1
        rounds.setdefault("hist_" + llm.brain()["kind"], [])
        yield "text", "<<<READ mod/files/js/b.js>>>"
    old_stream, old_trim = llm.chat_stream, coder._trim
    budgets = []
    coder._trim = lambda hist, budget=None: budgets.append(budget) or old_trim(hist, budget)
    llm.chat_stream = always_read
    try:
        for nm in ("ds", "qw"):
            evs = list(coder.turn(nm, "look at the mod", think=False))
            assert any(e["t"] == "limit" for e in evs)
    finally:
        llm.chat_stream, coder._trim = old_stream, old_trim
    assert rounds["deepseek"] == coder.ONLINE_TOOL_ROUNDS + coder.FIX_ROUNDS == 123
    assert rounds["qwen"] == coder.TOOL_ROUNDS + coder.FIX_ROUNDS == 17
    assert coder.ONLINE_BUDGET_TOKENS in budgets and None in budgets     # online keeps far more of the turn
    print("  bearings OK (MODMAP, 123 rounds / 40 tools per reply / 200k-token history online; Qwen unchanged)")

    # a long online reply: explicit output room, and continued with a new message (no vLLM-only fields)
    with llm.for_project("ds"):
        list(llm.chat_stream([{"role": "user", "content": "hi"}], extra={"continue_final_message": True,
                                                                         "add_generation_prompt": False}))
    body = SEEN[-1][4]
    assert body["max_tokens"] == 32768 and "continue_final_message" not in body and "add_generation_prompt" not in body
    calls = []

    def cut_then_rest(msgs, **kw):
        calls.append(msgs)
        if len(calls) == 1:
            yield "text", "<<<SEARCH first>>> and the plan is"
            yield "finish", "length"
        else:
            yield "text", " finished."
            yield "finish", "stop"
    old_stream = llm.chat_stream
    llm.chat_stream = cut_then_rest
    try:
        evs = list(coder.turn("ds", "continue test", think=False, max_rounds=1))
    finally:
        llm.chat_stream = old_stream
    assert len(calls) == 2 and calls[1][-1]["role"] == "user" and "cut off" in calls[1][-1]["content"]
    assert calls[1][-2] == {"role": "assistant", "content": "<<<SEARCH first>>> and the plan is"}
    assert any(e["t"] == "status" and "continuing it (1/8)" in e["v"] for e in evs)
    g = llm.LoopGuard(size=300, repeats=12, window=30000)
    lines = "".join(f"<<<SEARCH thing_{i}>>>\n" for i in range(400))
    assert not any(g.feed(lines[i:i + 50]) for i in range(0, len(lines), 50))    # many searches aren't a loop
    print("  long replies OK (32k output, continued in a new message x8, many SEARCH lines aren't a loop)")
    # learning from DeepSeek: methods saved after its code changes, hidden until proven, not if you rewrote them
    from studio import memory
    projects.save_settings("ds", {"engine": "rpgmaker", "llm": "deepseek", "llm_model": "deepseek-v4.1-flash-abliterated"})
    (pd / "mod" / "files" / "js" / "plugins").mkdir(parents=True, exist_ok=True)
    good, bad = "mod/files/js/plugins/Shop.js", "mod/files/js/plugins/Battle.js"
    for rel in (good, bad):
        (pd / rel).write_text("// plugin")
    memory.remember_ai_files(pd, [{"ok": True, "kind": "file", "path": good}, {"ok": True, "kind": "file", "path": bad}], "x")
    asked = []

    def teach(msgs, **kw):
        asked.append(msgs[0]["content"])
        return json.dumps({"methods": [
            {"text": "Alias Scene_Shop.prototype.create and call the original first, then add your window.",
             "example": "const _c = Scene_Shop.prototype.create;\nScene_Shop.prototype.create = function() { _c.call(this); };",
             "files": [good]},
            {"text": "Hook BattleManager.startAction through an alias so other plugins keep working.", "files": [bad]}]})
    old_chat = llm.chat
    llm.chat = teach
    try:
        evs = list(coder.learn_method("ds", "add a shop window", [{"ok": True, "path": good}, {"ok": True, "path": bad}],
                                      ["I aliased the scene."]))
    finally:
        llm.chat = old_chat
    assert "Qwen" in asked[0] and "=== mod/files/js/plugins/Shop.js" in asked[0]
    ls = [l for l in memory.load_lessons() if l.get("source") == "deepseek"]
    assert len(ls) == 2 and all(l["status"] == "unconfirmed" and l["kind"] == "works" for l in ls)
    assert any(l.get("example", "").startswith("const _c") for l in ls)
    assert "Scene_Shop" not in memory.lessons_block("rpgmaker", "shop")          # not proven yet: Qwen doesn't see it
    (pd / bad).write_text("// you rewrote this")                                  # you changed the battle plugin
    memory.confirm_lessons("ds", "cloud test passed")
    ls = {l["files"][0]: l for l in memory.load_lessons() if l.get("source") == "deepseek"}
    assert ls[good]["status"] == "confirmed" and ls[bad]["status"] == "unconfirmed" and "Battle.js" in ls[bad]["held_back"]
    blk = memory.lessons_block("rpgmaker", "shop window")
    assert "Scene_Shop" in blk and "example:" in blk and "startAction" not in blk
    assert any(e["t"] == "memory" for e in evs)
    nothing = list(coder.learn_method("ds", "translate", [{"ok": True, "path": "mod/files/data/Map001.json"}], []))
    assert nothing == []                                                            # no code changed: nothing asked
    print("  learning OK (DeepSeek's methods saved with examples, hidden until proven, held back if you rewrote them)")
    html = (ROOT / "studio" / "static" / "index.html").read_text()
    assert "keepGoing" in html
    assert 'id="brain"' in html and "setBrain" in html
    print("  turn + UI OK")
    print("ALL DEEPSEEK TESTS PASSED")


if __name__ == "__main__":
    main()
