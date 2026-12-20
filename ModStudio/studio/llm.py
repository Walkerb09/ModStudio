"""Minimal OpenAI-compatible chat client (stdlib only) for vLLM / llama.cpp / any local server."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from . import config

THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


# --- which brain answers: the local Qwen (vLLM) or an online uncensored model, chosen per project ---------------------
# Only uncensored models are offered online: the standard ones keep refusing.
# Refuseless: abliterated (uncensored) DeepSeek V4.1 Flash and GLM 5.3. Its original-weights models are left out.
DEEPSEEK_MODELS = {
    "deepseek-v4.1-flash-abliterated": "DeepSeek V4.1 Flash, uncensored (default)",
    "deepseek-v4.1-flash-abliterated-fast": "DeepSeek V4.1 Flash, uncensored, fast",
    "glm-5.3-abliterated": "GLM 5.3, uncensored (strongest, ~5x the price)",
    "glm-5.3-flash-abliterated": "GLM 5.3 Flash, uncensored",
}
DEEPSEEK_DEFAULT = "deepseek-v4.1-flash-abliterated"
ONLINE_MAX_TOKENS = int(os.environ.get("MODSTUDIO_ONLINE_MAX_TOKENS", "32768"))    # room for one reply (thinking incl.)
# Venice: only models marked BOTH "Private" (zero data retention) and uncensored. Its "Anonymized" models (the
# provider sees and may keep the prompt) and E2EE models (need client-side encryption) are left out on purpose.
VENICE_MODELS = {
    "deepseek-v4-1-flash-uncensored": "DeepSeek V4.1 Flash, uncensored, private (default)",
    "deepseek-v4-1-flash-1017-uncensored": "DeepSeek V4.1 Flash 1017, uncensored, private",
    "qwen-3-8-27b": "Qwen 3.8 27B, uncensored, private (beta)",
    "glm-5-3-flash-uncensored": "GLM 5.3 Flash, uncensored, private",
}
VENICE_DEFAULT = "deepseek-v4-1-flash-uncensored"
PROVIDERS = {   # kind -> (name, url setting, key setting, key env var, models, default)
    "deepseek": ("Refuseless", "REFUSELESS_URL", "REFUSELESS_API_KEY", DEEPSEEK_MODELS, DEEPSEEK_DEFAULT),
    "venice": ("Venice", "VENICE_URL", "VENICE_API_KEY", VENICE_MODELS, VENICE_DEFAULT),
}
_ctx = threading.local()
_LAST_PROJECT = [None]


class for_project:
    """Calls made inside (this thread) use that project's brain; threads without one use the last project used."""
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.prev = getattr(_ctx, "project", None)
        _ctx.project = self.name
        if self.name:
            _LAST_PROJECT[0] = self.name
        return self

    def __exit__(self, *exc):
        _ctx.project = self.prev
        return False


def brain(name=None):
    """{'kind': 'qwen'|'deepseek'|'venice', 'url', 'key', 'key_env', 'model', 'label', 'provider'} for a project."""
    name = name or getattr(_ctx, "project", None) or _LAST_PROJECT[0]
    choice, model = "qwen", ""
    if name:
        try:
            from . import projects
            st = projects.settings(name)
            choice = st.get("llm") or "qwen"
            model = st.get("llm_model") or ""
        except Exception:  # noqa: BLE001
            pass
    if choice in PROVIDERS:
        prov, url_k, key_k, models, default = PROVIDERS[choice]
        if model not in models:                       # never a censored model, whatever the settings say
            model = default
        return {"kind": choice, "provider": prov, "url": getattr(config, url_k), "key": getattr(config, key_k),
                "key_env": key_k, "model": model, "label": f"{models[model]} ({prov})"}
    return {"kind": "qwen", "provider": "local", "url": config.LLM_URL, "key": config.LLM_KEY, "key_env": "",
            "model": config.LLM_MODEL, "label": "Qwen (local)"}


def is_local(name=None):
    return brain(name)["kind"] == "qwen"


def _post(path, payload, stream=False, timeout=None, b=None, rate_state=None):
    b = b or brain()
    remote = b["kind"] != "qwen"
    if remote:
        if not b["key"]:
            raise RuntimeError(f"This project uses {b['provider']} but {b['key_env']} isn't set: add it to your Vast "
                               "account's environment variables and restart the instance, or switch the project back "
                               "to Qwen (Project tab > Brain).")
        payload = _remote_payload(payload, b["model"], b["kind"])
    req = urllib.request.Request(
        b["url"].rstrip("/") + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {b['key']}"},
    )
    state = rate_state if rate_state is not None else {"attempt": 0, "waited": 0.0}
    while True:
        try:
            return urllib.request.urlopen(req, timeout=timeout or config.LLM_TIMEOUT)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                _raise_http(e, b, remote)
            wait = _rate_wait(e, b, remote, state)          # raises RateLimited once the back-off is used up
            if rate_state is not None:                      # the caller sleeps (and tells the user) and calls again
                raise TooMany(wait, f"{b['provider']} said 429 Too Many Requests (rate limit or busy model); "
                                    f"waiting {int(wait)}s, then trying again") from None
            time.sleep(wait)


# 429 "Too Many Requests": the provider is rate-limiting this key, or the model is busy. Wait what it asks for
# (Retry-After), else back off step by step, then send the same request again.
RATE_LIMIT_WAITS = (5, 15, 30, 60)       # back-off steps (seconds) when there's no Retry-After
RATE_LIMIT_MAX_WAIT = 150                # give up after this much waiting in all


class RateLimited(RuntimeError):
    """The provider kept answering 429 after the whole back-off."""


class TooMany(Exception):
    """One 429: wait `wait` seconds and call again (raised only when the caller asked to do the waiting)."""
    def __init__(self, wait, msg):
        super().__init__(msg)
        self.wait = wait


def _retry_after(e):
    try:
        v = float((e.headers or {}).get("Retry-After") or 0)
        return v if 0 < v <= 120 else 0
    except (TypeError, ValueError):
        return 0


def _rate_wait(e, b, remote, state):
    why = _http_reason(e)
    if state["attempt"] >= len(RATE_LIMIT_WAITS) or state["waited"] >= RATE_LIMIT_MAX_WAIT:
        who = f"{b['provider']} ({b['model']})" if remote else "The local model server"
        raise RateLimited(f"{who} kept answering HTTP 429 Too Many Requests after waiting {int(state['waited'])}s"
                          + (f" ({why})" if why and why != "Too Many Requests" else "") + ". It's limiting how often "
                          "your key can call this model, or the model is overloaded. Wait a few minutes and try "
                          "again" + (", or pick another model for this project (Project tab > Brain)." if remote
                                     else ".")) from None
    wait = min(_retry_after(e) or RATE_LIMIT_WAITS[state["attempt"]], RATE_LIMIT_MAX_WAIT - state["waited"])
    state["attempt"] += 1
    state["waited"] += wait
    return wait


def _raise_http(e, b, remote):
    if remote and e.code in (401, 402, 403, 404):
        why = {401: f"the {b['provider']} key was refused (check {b['key_env']})",
               402: f"your {b['provider']} account is out of credits",
               403: f"the {b['provider']} key isn't allowed this",
               404: f"{b['provider']} doesn't know the model {b['model']}"}[e.code]
        raise RuntimeError(f"Model call failed: HTTP {e.code}: {why}") from None
    raise e


def _remote_payload(p, model, kind="deepseek"):
    """Qwen/vLLM-only fields out; thinking on/off in the provider's own words."""
    p = dict(p)
    think = (p.pop("chat_template_kwargs", None) or {}).get("enable_thinking", False)
    for k in ("top_k", "min_p", "repetition_penalty", "guided_json", "guided_regex", "guided_choice",
              "continue_final_message", "add_generation_prompt"):
        p.pop(k, None)
    p["model"] = model
    if not p.get("max_tokens"):          # online APIs otherwise use their own (often short) default and cut replies
        p["max_tokens"] = ONLINE_MAX_TOKENS
    if kind == "venice":
        if think:
            p.setdefault("reasoning_effort", "high")
        else:
            p.setdefault("reasoning", {"enabled": False})
        vp = dict(p.get("venice_parameters") or {})
        vp.setdefault("include_venice_system_prompt", False)    # Mod Studio's own instructions only
        vp.setdefault("enable_web_search", "off")               # web lookups go through Mod Studio's tools
        p["venice_parameters"] = vp
    else:
        p.setdefault("reasoning_effort", "high" if think else "off")
    return p


# Qwen3.6's recommended sampling (model card): thinking mode for precise coding, and instruct (non-thinking) mode.
SAMPLING_CODE = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0}
SAMPLING_INSTRUCT = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5}


def _payload(messages, temperature, max_tokens, think, extra):
    p = {
        "model": config.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        # Qwen3.x: switch thinking on/off per request (ignored by servers that don't support it)
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    if extra:
        p.update(extra)
    return p


def strip_think(text):
    text = THINK_RE.sub("", text or "")
    if "</think>" in text:  # opening tag was eaten by the template
        text = text.split("</think>", 1)[1]
    return text.strip()


_WIDE = re.compile(r"[\u3000-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")


def est_tokens(text):
    """Rough token count: CJK / full-width characters are about one token each, everything else ~3.2 chars a token.
    (A characters-only budget lets Japanese text run ~3x over the real limit.)"""
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    wide = len(_WIDE.findall(text))
    return int(wide * 1.05 + (len(text) - wide) / 3.2) + 4


def msgs_tokens(messages):
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            n += sum(est_tokens(p.get("text", "")) if p.get("type") == "text" else 1200 for p in c)
        else:
            n += est_tokens(c or "")
    return n


def is_context_error(e):
    return "maximum context length" in str(e) or "reduce the length" in str(e)


ACTIVE = [0]            # model calls in flight (the Animate queue waits for 0)
LAST = [0.0]            # when the last one ended


class _busy:
    """Counts calls to the LOCAL Qwen (the Animate queue waits for them; DeepSeek calls don't use the GPU)."""
    def __enter__(self):
        self.local = is_local()
        if self.local:
            ACTIVE[0] += 1

    def __exit__(self, *exc):
        if self.local:
            ACTIVE[0] -= 1
            LAST[0] = time.time()
        return False


def chat(messages, temperature=0.3, max_tokens=4096, think=False, extra=None, retries=3):
    """Blocking chat call. Returns final answer text with any reasoning removed."""
    with _busy():
        return _chat(messages, temperature, max_tokens, think, extra, retries)


def _chat(messages, temperature, max_tokens, think, extra, retries):
    last = None
    for attempt in range(retries):
        try:
            with _post("/chat/completions", _payload(messages, temperature, max_tokens, think, extra)) as r:
                data = json.loads(r.read())
            return strip_think(data["choices"][0]["message"].get("content") or "")
        except urllib.error.HTTPError as e:
            why = _http_reason(e)
            if 400 <= e.code < 500:            # the request itself is wrong: retrying sends the same thing again
                raise RuntimeError(f"Model call failed: HTTP {e.code}: {why}") from None
            last = f"HTTP {e.code}: {why}"
            if attempt + 1 < retries:
                time.sleep(2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as e:
            last = e
            if attempt + 1 < retries:                 # no pointless wait after the last try
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Model call failed: {last}")


def _http_reason(e):
    """vLLM explains a refused request in the response body (e.g. too many images, prompt too long)."""
    try:
        body = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(body)
            msg = (j.get("error") or {}).get("message") if isinstance(j.get("error"), dict) else j.get("message") or j.get("error")
            body = str(msg or body)
        except json.JSONDecodeError:
            pass
        return body.strip()[:400] or e.reason
    except Exception:  # noqa: BLE001
        return str(getattr(e, "reason", e))


class LoopGuard:
    """Spots a model repeating itself (the same passage over and over) so the stream can be cut off."""
    def __init__(self, size=160, repeats=6, window=8000):
        self.buf, self.size, self.repeats, self.window, self.n = "", size, repeats, window, 0

    def feed(self, chunk):
        self.buf = (self.buf + chunk)[-self.window:]
        self.n += len(chunk)
        if self.n < 400 or len(self.buf) < self.size * self.repeats:
            return False
        self.n = 0
        tail = self.buf[-self.size:]
        return len(tail.strip()) > 20 and self.buf.count(tail) >= self.repeats


def chat_stream(messages, temperature=None, max_tokens=None, think=True, extra=None, timeout=None):
    """Yields ("think", text) and ("text", text) chunks as they arrive, and ("loop", where) if the model started
    repeating itself (the stream is then closed, which also stops generation on the server)."""
    samp = dict(SAMPLING_CODE if think else SAMPLING_INSTRUCT)
    if temperature is not None:
        samp["temperature"] = temperature
    # no fixed cap: the server lets a reply use all the room the context has left (loops are cut by LoopGuard)
    payload = _payload(messages, samp.pop("temperature"), max_tokens, think, dict(samp, **(extra or {})))
    if not max_tokens:
        payload.pop("max_tokens", None)
    payload["stream"] = True
    in_think = False
    # online models list many similar SEARCH/READ lines and think at length: only cut a real, long loop there
    guards = ({"think": LoopGuard(), "text": LoopGuard()} if is_local() else
              {"think": LoopGuard(size=300, repeats=12, window=30000), "text": LoopGuard(size=300, repeats=12, window=30000)})
    with _busy():
        state = {"attempt": 0, "waited": 0.0}
        while True:
            try:
                r = _post("/chat/completions", payload, stream=True, timeout=timeout, rate_state=state)
                break
            except TooMany as t:                 # rate-limited: say so, wait, send the same request again
                yield "status", str(t)
                time.sleep(t.wait)
        with r:
            yield from _stream_guarded(r, in_think, guards)


def _stream_guarded(r, in_think, guards):
    if True:
        for kind, chunk in _stream_chunks(r, in_think):
            yield kind, chunk
            if kind == "finish":
                continue
            if guards[kind].feed(chunk):
                yield "loop", kind
                return


def _stream_chunks(r, in_think):
    if True:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                break
            try:
                choice = json.loads(body)["choices"][0]
                delta = choice.get("delta", {}) or {}
            except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                continue
            if choice.get("finish_reason"):
                yield ("finish", choice["finish_reason"])
            rc = delta.get("reasoning_content") or delta.get("reasoning")
            if rc:
                yield ("think", rc)
            c = delta.get("content")
            if not c:
                continue
            # Servers without a reasoning parser send <think> inline
            while c:
                if in_think:
                    if "</think>" in c:
                        a, c = c.split("</think>", 1)
                        yield ("think", a)
                        in_think = False
                    else:
                        yield ("think", c)
                        c = ""
                else:
                    if "<think>" in c:
                        a, c = c.split("<think>", 1)
                        if a:
                            yield ("text", a)
                        in_think = True
                    else:
                        yield ("text", c)
                        c = ""


def health(name=None):
    b = brain(name)
    if b["kind"] != "qwen" and not b["key"]:
        return {"ok": False, "brain": b["kind"], "label": b["label"], "error": f"{b['key_env']} isn't set"}
    try:
        req = urllib.request.Request(b["url"].rstrip("/") + "/models",
                                     headers={"Authorization": f"Bearer {b['key']}"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read())
        ids = [m.get("id") for m in data.get("data", [])]
        out = {"ok": True, "models": ids, "brain": b["kind"], "label": b["label"], "model": b["model"]}
        if b["kind"] != "qwen" and ids and b["model"] not in ids:
            out.update(ok=False, error=f"{b['provider']} doesn't list {b['model']} right now")
        return out
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "brain": b["kind"], "label": b["label"], "error": str(e)}


def extract_json(text):
    """Pull the first JSON object/array out of a model reply (tolerates ```json fences and chatter)."""
    text = strip_think(text)
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON found in model reply")
