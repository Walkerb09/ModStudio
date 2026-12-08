"""Plan-build robustness tests (no model: the stream is scripted). Run: python3 tests/test_build.py"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k", MODSTUDIO_STEP_ROUNDS="4")
sys.path.insert(0, str(ROOT))
from studio import coder, llm, projects  # noqa: E402

SCRIPT = []      # list of callables(msgs, think) -> list of (kind, chunk)
CALLS = []


KW = []          # keyword args of each call (extra=... for continuations)


def fake_stream(msgs, think=True, **kw):
    CALLS.append(think)
    KW.append((msgs, kw))
    f = SCRIPT.pop(0) if SCRIPT else (lambda m, t: [("text", "ok")])
    for ev in f(msgs, think):
        yield ev


REAL_STREAM = llm.chat_stream
llm.chat_stream = fake_stream


def setup():
    projects.create("b")
    p = projects.pdir("b")
    (p / "game" / "data.txt").write_text("hello")
    projects.save_settings("b", {"engine": "generic"})
    coder.save_plan("b", {"goal": "g", "steps": [
        {"title": "One", "detail": "write a", "status": "todo"},
        {"title": "Two", "detail": "write b", "status": "todo"},
        {"title": "Three", "detail": "write c", "status": "todo"}]})


def run_build(**kw):
    return list(coder.build_plan("b", **kw))


def test_done_marker_stops_verification_reads():
    SCRIPT[:] = [lambda m, t: [("text", "<<<FILE mod/files/a.txt\nA\n>>>END\nDone, let me double check.\n"
                                        "<<<READ mod/files/a.txt>>>\n<<<STEP DONE>>>")]]
    CALLS.clear()
    evs = run_build(only=0)
    assert len(CALLS) == 1, CALLS                       # one round: the read after STEP DONE was ignored
    assert not any(e["t"] == "tools" for e in evs), [e for e in evs if e["t"] == "tools"]
    assert [e["v"]["status"] for e in evs if e["t"] == "step_done"] == ["done"]
    print("  'done + double-check read' ends the step in one round")


def test_endless_reads_hit_limit_and_move_on():
    SCRIPT[:] = [lambda m, t: [("text", "Let me look again. <<<READ game/data.txt>>>")]] * 4 + \
                [lambda m, t: [("text", "<<<FILE mod/files/c.txt\nC\n>>>END\n<<<STEP DONE>>>")]]
    CALLS.clear()
    evs = run_build()                                   # step 2 loops, step 3 is fine
    statuses = [(e["v"]["index"], e["v"]["status"]) for e in evs if e["t"] == "step_done"]
    assert statuses == [(1, "review"), (2, "done")], statuses
    assert any(e["t"] == "limit" for e in evs) and len(CALLS) == 5
    plan = coder.load_plan("b")
    assert [s["status"] for s in plan["steps"]] == ["done", "review", "done"]
    print("  endless reads: step capped at 4 rounds, marked review, build continued")


def test_loop_guard_and_retry_without_thinking():
    g = llm.LoopGuard()
    assert not any(g.feed(f"Line {i}: this sentence is different every time because of {i * 7}.\n") for i in range(300))
    g = llm.LoopGuard()
    rep = "Wait, I should check the inventory code again before writing anything. " * 3
    assert any(g.feed(rep) for _ in range(40))
    # the real stream reader cuts off a server that keeps sending the same thought
    import io

    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass
    body = "".join("data: " + json.dumps({"choices": [{"delta": {"reasoning_content": rep}}]}) + "\n" for _ in range(500))
    orig = llm._post
    llm._post = lambda *a, **k: R(body.encode())
    out = list(REAL_STREAM([{"role": "user", "content": "x"}]))
    llm._post = orig
    assert out[-1] == ("loop", "think") and len(out) < 100, (len(out), out[-1])
    # turn(): a looped round with no answer is retried without thinking
    projects.save_settings("b", {"engine": "generic"})
    SCRIPT[:] = [lambda m, t: [("think", "hmm"), ("loop", "think")], lambda m, t: [("text", "Fine now.")]]
    CALLS.clear()
    evs = list(coder.turn("b", "do it"))
    assert CALLS == [True, False], CALLS
    assert any(e["t"] == "status" and "repeating" in e["v"] for e in evs) and evs[-1]["v"] == "Fine now."
    print("  loop guard: no false alarm on varied text, catches repetition, retries without thinking")


def test_background_job_stop_and_reconnect():
    coder.save_plan("b", {"goal": "g", "steps": [{"title": f"S{i}", "detail": "", "status": "todo"} for i in range(3)]})

    def slow(m, t):
        time.sleep(0.4)
        return [("text", "<<<STEP DONE>>>")]
    SCRIPT[:] = [slow] * 3
    jid = projects.start_stream_job("plan_build", "b", lambda c: coder.build_plan("b", cancel=c))
    for _ in range(100):                       # stop once step 1 is built (not on a fixed timer: slow machines)
        if (coder.load_plan("b")["steps"][0].get("status") == "done"):
            break
        time.sleep(0.05)
    assert projects.active_job("b", "plan_build").id == jid
    j = projects.JOBS[jid]
    j.cancel.set()
    for _ in range(50):
        if j.done:
            break
        time.sleep(0.1)
    assert j.done and j.events[-1]["t"] == "job_end"
    st = [s["status"] for s in coder.load_plan("b")["steps"]]
    assert st[0] == "done" and "todo" in st[1:] and "working" not in st, st
    assert projects.active_job("b", "plan_build") is None
    print(f"  background build: stopped cleanly after step 1 {st}, events kept for reconnect ({len(j.events)})")


def test_art_progress_and_timeout():
    from studio import art
    projects.save_settings("b", {"engine": "gamemaker"})

    def slow_make(name, spec, log=print):
        log("loading the image model (SDXL); the first image takes 1-2 minutes")
        time.sleep(0.3)
        log("image 1/1: step 8/30")
        time.sleep(0.3)
        return [{"file": "x.png", "placed": "mod/sprites/spr_a/0.png"}]
    art.make_for = slow_make
    coder.image_for_model = lambda *a, **k: ("data:image/png;base64,", "x")
    reply = '<<<ART\n{"target": "sprite:spr_a", "prompt": "a"}\n>>>END'
    evs = list(coder._run_art_watched("b", reply))
    st = [e[1] for e in evs if e[0] == "status"]
    assert any("loading the image model" in x for x in st) and any("step 8/30" in x for x in st), st
    assert evs[-1][0] == "result" and evs[-1][1][0][0]["placed"] == "mod/sprites/spr_a/0.png"

    def stuck(name, spec, log=print):
        time.sleep(30)
    art.make_for = stuck
    coder.ART_IDLE = 1
    t0 = time.time()
    evs = list(coder._run_art_watched("b", reply))
    assert time.time() - t0 < 15 and "failed" in evs[-1][1][1] and "no progress" in evs[-1][1][0][0]["error"], evs[-1]

    def slow_but_working(name, spec, log=print):      # progress keeps coming: never cut off by the idle limit
        for k in range(6):
            time.sleep(0.4)
            log(f"image 1/1: step {k}/6")
        return [{"file": "y.png", "placed": None}]
    art.make_for = slow_but_working
    coder.ART_IDLE = 1.5
    evs = list(coder._run_art_watched("b", reply))
    assert evs[-1][1][0][0]["file"] == "y.png", evs[-1]
    coder.ART_IDLE = 300
    print("  art: progress lines stream while it works; a stuck generation is abandoned after the time limit")


def test_progress_state_skip_and_stall():
    import socket
    coder.save_plan("b", {"goal": "g", "steps": [{"title": f"S{i}", "detail": "", "status": "todo"} for i in range(3)]})
    seen_timeout = []

    def stalled(m, t):
        raise socket.timeout("timed out")

    def endless(m, t):                      # never says STEP DONE: keeps reading files
        time.sleep(0.3)
        return [("think", "hmm " * 50), ("text", "<<<LIST game>>>")]

    def done(m, t):
        return [("text", "Wrote it. <<<STEP DONE>>>")]

    orig = llm.chat_stream

    def stream(msgs, think=True, timeout=None, **kw):
        seen_timeout.append(timeout)
        return orig(msgs, think=think, **kw)
    llm.chat_stream = stream
    # step 1: stalls once, then retried and finishes; step 2: busy forever -> skipped; step 3: done
    SCRIPT[:] = [stalled, done] + [endless] * 20
    real_sleep = time.sleep
    time.sleep = lambda s: None if s >= 1 else real_sleep(s)          # no real 5 s wait after the stall
    jid = projects.start_stream_job("plan_build", "b", lambda c: coder.build_plan("b", cancel=c))
    j = projects.JOBS[jid]
    for _ in range(100):
        if j.state["step"] == 2 and j.state["round"] >= 1:
            break
        time.sleep(0.05)
    st = j.state
    assert st["steps"] == 3 and st["todo"] == 3 and st["done_steps"] == 1 and st["title"] == "S1", st
    assert st["rounds"] == 4 and st["phase"] in ("waiting for Qwen", "thinking", "writing", "reading / running tools")
    v = j.view()
    assert "state" in v and v["now"] >= st["last"]
    SCRIPT[:] = [endless] * 3 + [done] * 3
    j.cancel.skip.set()
    for _ in range(100):
        if j.done:
            break
        time.sleep(0.05)
    statuses = [s["status"] for s in coder.load_plan("b")["steps"]]
    assert statuses == ["done", "review", "done"], statuses
    msgs = [e["v"] for e in j.events if e["t"] == "status"]
    assert any("went quiet" in str(m) for m in msgs) and any("Step 2 skipped" in str(m) for m in msgs), msgs
    assert seen_timeout and all(t == coder.STALL_SECONDS for t in seen_timeout)
    assert j.state["phase"] == "finished" and j.state["done_steps"] == 3
    llm.chat_stream = orig
    time.sleep = real_sleep
    print("  progress OK (step x of y, round, phase, last activity; a stalled round retried; Skip step moves on)")


def test_edit_replace_and_revise():
    def slow_done(m, t):
        time.sleep(0.4)
        return [("text", "Done. <<<STEP DONE>>>")]
    # 1) edits saved while a build runs are kept, and a step added mid-build gets built
    coder.save_plan("b", {"goal": "g", "steps": [{"title": f"S{i}", "detail": "", "status": "todo"} for i in range(2)]})
    SCRIPT[:] = [slow_done] * 6
    jid = projects.start_stream_job("plan_build", "b", lambda c: coder.build_plan("b", cancel=c))
    time.sleep(0.2)
    pl = coder.load_plan("b")
    pl["steps"].append({"title": "Added later", "detail": "", "status": "todo"})
    pl["steps"][1]["detail"] = "edited while building"
    coder.save_plan("b", pl)
    j = projects.JOBS[jid]
    for _ in range(100):
        if j.done:
            break
        time.sleep(0.05)
    pl = coder.load_plan("b")
    assert [s["status"] for s in pl["steps"]] == ["done", "done", "done"], pl
    assert pl["steps"][1]["detail"] == "edited while building"
    # 2) a new plan while a build runs: the old build stops and never writes its old plan back
    coder.save_plan("b", {"goal": "old", "steps": [{"title": f"O{i}", "detail": "", "status": "todo"} for i in range(3)]})
    SCRIPT[:] = [slow_done] * 3
    jid = projects.start_stream_job("plan_build", "b", lambda c: coder.build_plan("b", cancel=c))
    time.sleep(0.2)
    newplan = ('<<<PLAN\n{"goal": "new goal", "steps": [{"title": "N1", "detail": "x"}, {"title": "N2", "detail": "y"}]}'
               "\n>>>END")
    SCRIPT[:0] = [lambda m, t: [("text", newplan)]]
    evs = list(coder.make_plan("b", "something else"))
    assert any("Stopped the running build" in str(e.get("v")) for e in evs)
    j = projects.JOBS[jid]
    for _ in range(100):
        if j.done:
            break
        time.sleep(0.05)
    time.sleep(0.5)
    pl = coder.load_plan("b")
    assert pl["goal"] == "new goal" and [s["title"] for s in pl["steps"]] == ["N1", "N2"], pl
    assert all(s["status"] == "todo" for s in pl["steps"])
    # 3) revise: goal and finished steps kept, changes applied
    pl["steps"][0]["status"] = "done"
    coder.save_plan("b", pl)
    seen = {}

    def reviser(m, t):
        seen["msg"] = m[-1]["content"]
        return [("text", '<<<PLAN\n{"goal": "new goal", "steps": [{"title": "N1", "detail": "x"}, '
                         '{"title": "N1b sound", "detail": "chime"}, {"title": "N2", "detail": "y"}]}\n>>>END')]
    SCRIPT[:] = [reviser]
    list(coder.make_plan("b", "add a chime sound step after N1", revise=True))
    pl2 = coder.load_plan("b")
    assert "Current plan" in seen["msg"] and '"N2"' in seen["msg"] and "add a chime" in seen["msg"]
    assert [(s["title"], s["status"]) for s in pl2["steps"]] == [("N1", "done"), ("N1b sound", "todo"), ("N2", "todo")]
    assert pl2["request"] == "something else" and pl2["revisions"] == ["add a chime sound step after N1"]
    assert pl2["id"] != pl["id"]
    coder.save_plan("b", {})
    evs = list(coder.make_plan("b", "x", revise=True))
    assert any("no plan to revise" in str(e.get("v")) for e in evs)
    print("  plans OK (edits during a build kept; a new plan stops the old build cleanly; Revise keeps goal + done steps)")


def test_sound_failure_marks_review():
    from studio import sound
    coder.save_plan("b", {"goal": "g", "steps": [{"title": "Add the chime", "detail": "", "status": "todo"}]})
    SCRIPT[:] = [lambda m, t: [("text", 'Adding it.\n<<<SOUND\n{"target": "audio/se/Chime.ogg", "prompt": "chime", '
                                        '"seconds": 1}\n>>>END\n<<<STEP DONE>>>')]]
    orig = sound.generate

    def nope(*a, **k):
        raise RuntimeError("The sound model isn't downloaded yet (Sound tab > Download)")
    sound.generate = nope
    try:
        evs = list(coder.build_plan("b"))
    finally:
        sound.generate = orig
    st = coder.load_plan("b")["steps"][0]["status"]
    assert st == "review", st
    art_ev = [e for e in evs if e["t"] == "art"][0]["v"]
    assert "isn't downloaded" in art_ev[0]["error"]
    assert any("didn't get made" in str(e.get("v")) for e in evs if e["t"] == "status")
    # Qwen is told up front when the sound model is missing
    assert "sound model is NOT downloaded" in coder.system_prompt("b")
    print("  sound failure OK (shown, step marked review instead of done; Qwen warned when the model is missing)")


def test_edit_tool():
    p = projects.pdir("b")
    src = p / "game" / "www" / "js" / "plugins"
    src.mkdir(parents=True, exist_ok=True)
    (src / "Big.js").write_text("// header\nconst max = 10;   \r\nfunction a() {\n  return 1;\n}\nfunction b() {\n  return 1;\n}\n")
    reply = ("<<<EDIT game/www/js/plugins/Big.js\n<<<<<<< SEARCH\nconst max = 10;\n=======\nconst max = 20;\n>>>>>>> REPLACE\n"
             "<<<<<<< SEARCH\nfunction b() {\n  return 1;\n=======\nfunction b() {\n  return 2;\n>>>>>>> REPLACE\n>>>END")
    ch = coder.apply_blocks("b", reply)
    assert ch == [{"path": "mod/files/www/js/plugins/Big.js", "kind": "edit", "ok": True}], ch
    out = (p / "mod/files/www/js/plugins/Big.js").read_text()
    assert "const max = 20;" in out and "return 2;" in out and out.count("return 1;") == 1
    assert (src / "Big.js").read_text().count("10") == 1                       # original untouched
    # second edit works on the mod version; ambiguous / missing SEARCH text is reported, nothing written
    ch = coder.apply_blocks("b", "<<<EDIT mod/files/www/js/plugins/Big.js\n<<<<<<< SEARCH\n  return 1;\n=======\n  return 3;\n"
                                 ">>>>>>> REPLACE\n>>>END")
    assert ch[0]["ok"] and "return 3;" in (p / "mod/files/www/js/plugins/Big.js").read_text()
    ch = coder.apply_blocks("b", "<<<EDIT mod/files/www/js/plugins/Big.js\n<<<<<<< SEARCH\nnope\n=======\nx\n>>>>>>> REPLACE\n>>>END")
    assert not ch[0]["ok"] and "wasn't found" in ch[0]["error"]
    try:
        coder.apply_edit("a\na\n", "<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE")
        raise AssertionError
    except ValueError as e:
        assert "2 times" in str(e)
    # GML: edits the decompiled original into mod/gml
    (p / "work/code/gml").mkdir(parents=True, exist_ok=True)
    (p / "work/code/gml/gml_Script_hp.gml").write_text("hp = 100\n")
    ch = coder.apply_blocks("b", "<<<EDIT work/code/gml/gml_Script_hp.gml\n<<<<<<< SEARCH\nhp = 100\n=======\nhp = 150\n"
                                 ">>>>>>> REPLACE\n>>>END")
    assert ch[0]["path"] == "mod/gml/gml_Script_hp.gml" and (p / "mod/gml/gml_Script_hp.gml").read_text() == "hp = 150\n"
    assert "<<<EDIT" in coder.system_prompt("b")
    # a failed EDIT is reported back to Qwen, even if it said the step was done
    KW.clear()
    SCRIPT[:] = [lambda m, t: [("text", "<<<EDIT mod/files/www/js/plugins/Big.js\n<<<<<<< SEARCH\nzzz\n=======\ny\n"
                                        ">>>>>>> REPLACE\n>>>END\n<<<STEP DONE>>>")],
                 lambda m, t: [("text", "fixed <<<STEP DONE>>>")]]
    list(coder.turn("b", "edit it", check=False, done_marker=coder.STEP_DONE))
    assert len(KW) == 2 and "FAILED and were NOT written" in str(KW[1][0][-1]["content"])
    print("  EDIT OK (search/replace on originals or mod versions; whitespace forgiven; misses reported)")


def test_cutoff_continuation():
    import urllib.error
    KW.clear()
    part1 = "Here it is.\n<<<FILE mod/files/www/js/plugins/Long.js\nline1\nline2\n"
    part2 = "line3\n>>>END\nDone."
    SCRIPT[:] = [lambda m, t: [("think", "plan"), ("text", part1), ("finish", "length")],
                 lambda m, t: [("text", part2), ("finish", "stop")]]
    evs = list(coder.turn("b", "write Long.js", check=False))
    p = projects.pdir("b")
    assert (p / "mod/files/www/js/plugins/Long.js").read_text() == "line1\nline2\nline3\n"
    msgs, kw = KW[1]
    assert kw.get("extra") == {"continue_final_message": True, "add_generation_prompt": False}
    assert msgs[-1] == {"role": "assistant", "content": part1}
    assert any("hit the length limit" in str(e.get("v")) for e in evs if e["t"] == "status")
    # a server that can't continue in place: falls back to asking for the rest in a new message
    KW.clear()

    def reject(m, t):
        raise urllib.error.HTTPError("u", 400, "bad", {}, None)
        yield
    SCRIPT[:] = [lambda m, t: [("text", part1.replace("Long", "Long2")), ("finish", "length")], reject,
                 lambda m, t: [("text", part2), ("finish", "stop")]]
    list(coder.turn("b", "write Long2.js", check=False))
    assert (p / "mod/files/www/js/plugins/Long2.js").read_text() == "line1\nline2\nline3\n"
    assert KW[2][0][-1]["role"] == "user" and "cut off" in KW[2][0][-1]["content"] and KW[2][1].get("extra") is None
    # still cut off after the continuations: the unfinished file isn't written and Qwen is told
    KW.clear()
    SCRIPT[:] = [lambda m, t: [("text", "<<<FILE mod/files/Never.js\nabc"), ("finish", "length")]] + \
        [lambda m, t: [("text", "def"), ("finish", "length")]] * coder.MAX_CONTINUE + \
        [lambda m, t: [("text", "ok, redoing with EDIT later")]]
    list(coder.turn("b", "x", check=False))
    assert not (p / "mod/files/Never.js").exists()
    assert any("cut off by the length limit" in str(m["content"]) for m, kw in KW[-1:] for m in m)
    # llm: the server's finish reason is passed through; no fixed max_tokens cap
    raw = [b'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":null}]}',
           b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}', b"data: [DONE]"]
    assert list(llm._stream_chunks(raw, False)) == [("text", "hi"), ("finish", "length")]
    print("  continuation OK (cut-off replies continued in place, fallback when unsupported, unfinished files ignored)")


def test_review_after_build():
    coder.save_plan("b", {"goal": "g", "steps": [{"title": "Only step", "detail": "", "status": "todo"}]})
    KW.clear()
    SCRIPT[:] = [lambda m, t: [("text", "Done. <<<STEP DONE>>>")],
                 lambda m, t: [("text", "Checked everything; nothing to fix.")]]
    evs = list(coder.build_plan("b", review_after=True))
    steps = [e["v"] for e in evs if e["t"] == "step"]
    assert [s["title"] for s in steps] == ["Only step", "Review for crashes"] and steps[1]["index"] == -1
    assert "REVIEW FOR CRASHES" in str(KW[1][0][-1]["content"])
    assert evs[0]["v"]["todo"] == 2                                      # progress counts the review step
    # nothing built (all done) -> no review
    KW.clear()
    list(coder.build_plan("b", review_after=True))
    assert not KW
    print("  review after build OK (runs as a last step only when something was built)")


def test_turn_jobs():
    import json as _json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from studio import server
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Req)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def post(path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", _json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "X-Key": "k"})
        return _json.loads(urllib.request.urlopen(req).read())

    def wait(jid):
        for _ in range(200):
            if projects.JOBS[jid].done:
                return projects.JOBS[jid]
            time.sleep(0.05)
        raise AssertionError("job didn't finish")

    def slow(m, t):
        time.sleep(0.6)
        return [("text", "hello")]
    SCRIPT[:] = [slow]
    r = post("/api/turn", {"project": "b", "kind": "chat", "text": "add a shop to the village please"})
    assert r["kind"] == "qwen"
    j = projects.JOBS[r["job"]]
    assert j.state["title"] == "Chat: add a shop to the village please"
    busy = post("/api/turn", {"project": "b", "kind": "review"})          # one Qwen task at a time
    assert busy.get("already_running") and busy["job"] == r["job"]
    act = _json.loads(urllib.request.urlopen(urllib.request.Request(
        f"http://127.0.0.1:{port}/api/jobs/active?project=b&kind=builder", headers={"X-Key": "k"})).read())
    assert act["job"] == r["job"] and act["kind"] == "qwen"
    wait(r["job"])
    assert any(e["t"] == "text" for e in j.events) and j.state["round"] == 1
    SCRIPT[:] = [lambda m, t: [("text", "Reviewed; nothing to fix.")]]
    r = post("/api/turn", {"project": "b", "kind": "review"})
    assert projects.JOBS[r["job"]].state["title"] == "Reviewing the mod for crashes"
    wait(r["job"])
    SCRIPT[:] = [lambda m, t: [("text", "fixed")]]
    r = post("/api/turn", {"project": "b", "kind": "crash", "text": "ERROR in\nat gml_Object_obj_x_Step_0", "when": "on load"})
    wait(r["job"])
    sent = [str(k[0][-1]["content"]) for k in KW[-3:]]
    assert any("CRASHED" in c and "on load" in c for c in sent)
    assert "did NOT change any file" in sent[-1]                    # "fixed" with no change gets pushed back
    SCRIPT[:] = [lambda m, t: [("text", '<<<PLAN\n{"goal": "shop", "steps": [{"title": "A", "detail": "x"}]}\n>>>END')]]
    r = post("/api/turn", {"project": "b", "kind": "plan", "text": "a shop"})
    wait(r["job"])
    assert coder.load_plan("b")["goal"] == "shop" and any(e["t"] == "plan" for e in projects.JOBS[r["job"]].events)
    srv.shutdown()
    print("  turn jobs OK (chat / review / crash / plan run as background jobs with progress; one at a time)")


if __name__ == "__main__":
    setup()
    print("done marker"); test_done_marker_stops_verification_reads()
    print("round limit"); test_endless_reads_hit_limit_and_move_on()
    print("loop guard"); test_loop_guard_and_retry_without_thinking()
    print("background"); test_background_job_stop_and_reconnect()
    print("art progress"); test_art_progress_and_timeout()
    print("progress"); test_progress_state_skip_and_stall()
    print("plans"); test_edit_replace_and_revise()
    print("sound failure"); test_sound_failure_marks_review()
    print("edit"); test_edit_tool()
    print("continuation"); test_cutoff_continuation()
    print("review"); test_review_after_build()
    print("turn jobs"); test_turn_jobs()
    print("ALL BUILD TESTS PASSED")
