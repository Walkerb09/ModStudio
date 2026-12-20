"""Imported character LoRAs: a character LoRA someone already trained (Civitai, Hugging Face, your own file) used
next to the game's trained style, by name, in the Art tab and in Qwen's ART tool.

Safety: only .safetensors files are accepted (.ckpt/.pt/.bin pickles can run code when loaded). The header is read
and checked as plain JSON before anything is stored or loaded, the file must be an SDXL-family LoRA (the studio's
image models are all SDXL), and downloads only start from huggingface.co or civitai.com through the same
public-address checks as web research. Tokens come from the environment (CIVITAI_TOKEN, HF_TOKEN), are sent only to
the site they belong to and never follow a redirect to another host.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, projects

MAX_BYTES = 2 * 1024 ** 3
MAX_HEADER = 64 * 1024 ** 2
HOSTS = ("huggingface.co", "civitai.com")
EXT = ".safetensors"
_lock = threading.Lock()


def root():
    d = config.DATA / "charloras"
    d.mkdir(parents=True, exist_ok=True)
    return d


def slug(s):
    s = re.sub(r"[^a-z0-9]+", "_", str(s).strip().lower()).strip("_")
    return s[:40] or "character"


# --- reading a .safetensors header without loading it ---------------------------------------------------------------
def read_header(path):
    """-> (tensors {name: {"shape": [...], ...}}, metadata {}) from the file's JSON header. Raises if it isn't one."""
    with open(path, "rb") as f:
        raw = f.read(8)
        if len(raw) != 8:
            raise ValueError("not a .safetensors file (too short)")
        n = int.from_bytes(raw, "little")
        if not 2 <= n <= MAX_HEADER:
            raise ValueError("not a .safetensors file (bad header size)")
        try:
            hdr = json.loads(f.read(n).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("not a .safetensors file (unreadable header)") from None
    if not isinstance(hdr, dict):
        raise ValueError("not a .safetensors file")
    meta = hdr.pop("__metadata__", None) or {}
    return hdr, meta if isinstance(meta, dict) else {}


def inspect(path):
    """What kind of LoRA this is: {"arch": sdxl|sd15|sd2|flux|other, "lora": bool, "tags": [...], "base": str, "rank": n}"""
    tensors, meta = read_header(path)
    keys = list(tensors)
    low = [k.lower() for k in keys]
    lora = any(("lora" in k) or ("alpha" in k) or (".down" in k) or ("_a.weight" in k) for k in low)
    from . import anima_lora
    if any(x in k for k in low for x in ("double_blocks", "single_blocks", "single_transformer_blocks")):
        arch = "flux"
    elif anima_lora.looks_like_anima(keys, meta):
        arch = "anima"
    elif any(("te2" in k) or ("text_encoder_2" in k) or ("add_embedding" in k) or ("label_emb" in k) for k in low):
        arch = "sdxl"
    else:
        arch, ctx = "other", None
        for k, v in tensors.items():                        # cross-attention width tells SD1.5 / SD2 / SDXL apart
            kl = k.lower()
            if ("attn2" in kl and "to_k" in kl and any(d in kl for d in ("down", "lora_a"))
                    and isinstance(v, dict) and len(v.get("shape") or []) == 2):
                ctx = v["shape"][1]
                break
        if ctx == 2048:
            arch = "sdxl"
        elif ctx == 768:
            arch = "sd15"
        elif ctx == 1024:
            arch = "sd2"
        elif any(k.startswith(("lora_unet", "unet.", "lora_te")) for k in low):
            arch = "sd15"
    rank = 0
    for k, v in tensors.items():
        if any(d in k.lower() for d in ("lora_down", "lora_a")) and isinstance(v, dict) and v.get("shape"):
            rank = int(v["shape"][0])
            break
    tags = {}
    try:
        for d in json.loads(meta.get("ss_tag_frequency") or "{}").values():
            for t, c in d.items():
                t = str(t).strip()
                if t:
                    tags[t] = tags.get(t, 0) + int(c)
    except Exception:  # noqa: BLE001
        tags = {}
    top = [t for t, _ in sorted(tags.items(), key=lambda x: -x[1])][:16]
    base = str(meta.get("ss_base_model_version") or meta.get("modelspec.architecture") or meta.get("ss_sd_model_name")
               or "")
    return {"arch": arch, "lora": lora, "tags": top, "base": base[:80], "rank": rank, "tensors": len(keys)}


def _check(info):
    if not info["lora"]:
        raise ValueError("this file isn't a LoRA (it looks like a full model or something else)")
    if info["arch"] not in ("sdxl", "anima"):
        what = {"sd15": "Stable Diffusion 1.5", "sd2": "Stable Diffusion 2", "flux": "Flux"}.get(info["arch"], "an unknown")
        raise ValueError(f"this is {what} LoRA; the studio's image models take SDXL-family LoRAs (SDXL, "
                         "NoobAI/Illustrious, Animagine, Pony) or Anima LoRAs: pick one of those versions of the LoRA")


def kind(m):
    """'anima' or 'sdxl' for a stored LoRA."""
    return (m.get("info") or {}).get("arch") or "sdxl"


# --- the library ---------------------------------------------------------------------------------------------------
def _meta_path(s):
    return root() / s / "meta.json"


def get(s):
    p = _meta_path(slug(s))
    if not p.exists():
        raise FileNotFoundError(f"no imported LoRA {s}")
    m = json.loads(p.read_text(encoding="utf-8"))
    m["file"] = str(root() / m["slug"] / "lora.safetensors")
    return m


def list_all():
    out = []
    for d in sorted(root().iterdir()):
        if (d / "meta.json").exists() and (d / "lora.safetensors").exists():
            try:
                out.append(get(d.name))
            except Exception:  # noqa: BLE001
                pass
    return out


def _split(v):
    if isinstance(v, list):
        items = v
    else:
        items = str(v or "").split(",")
    return list(dict.fromkeys(t.strip() for t in items if str(t).strip()))


def add(name, src, triggers=None, look=None, weight=0.8, source="", log=print, always=False):
    """Store a checked .safetensors LoRA under the character's name. src: a file path (it's copied)."""
    name = str(name or "").strip()
    if not name:
        raise ValueError("give the character a name (the one you'll type in Characters)")
    src = Path(src)
    if src.stat().st_size > MAX_BYTES:
        raise ValueError("that file is over 2 GB: a character LoRA is usually 20-400 MB")
    info = inspect(src)
    _check(info)
    s = slug(name)
    d = root() / s
    with _lock:
        tmp = root() / f".{s}.{os.getpid()}.part"
        h = hashlib.sha256()
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            for chunk in iter(lambda: fi.read(8 * 1024 * 1024), b""):
                h.update(chunk)
                fo.write(chunk)
        d.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, d / "lora.safetensors")
        trig = _split(triggers)
        meta = {"slug": s, "name": name, "triggers": trig or info["tags"][:2], "look": _split(look),
                "weight": max(0.0, min(1.5, float(weight or 0.8))), "source": str(source)[:500],
                "sha256": h.hexdigest(), "size": (d / "lora.safetensors").stat().st_size, "info": info,
                "always": bool(always),
                "added": time.strftime("%Y-%m-%d %H:%M")}
        _meta_path(s).write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    log(f"imported {name}: {'Anima' if info['arch'] == 'anima' else 'SDXL'} LoRA, {meta['size'] // 1024 // 1024} MB, "
        f"sha256 {meta['sha256'][:12]}...")
    if not trig and info["tags"]:
        log(f"  trigger words taken from its training tags: {', '.join(meta['triggers'])} (edit them if the LoRA's "
            "page lists different ones)")
    elif not trig:
        log("  no trigger words given and the file doesn't list its training tags: copy them from the LoRA's page")
    return get(s)


def update(s, **kw):
    m = get(s)
    for k in ("triggers", "look"):
        if k in kw and kw[k] is not None:
            m[k] = _split(kw[k])
    if kw.get("weight") is not None:
        m["weight"] = max(0.0, min(1.5, float(kw["weight"])))
    if kw.get("name"):
        m["name"] = str(kw["name"]).strip()
    if kw.get("always") is not None:
        m["always"] = bool(kw["always"])
    m.pop("file", None)
    _meta_path(m["slug"]).write_text(json.dumps(m, indent=1, ensure_ascii=False), encoding="utf-8")
    return get(m["slug"])


def delete(s):
    d = root() / slug(s)
    if not (d / "meta.json").exists():
        raise FileNotFoundError(f"no imported LoRA {s}")
    shutil.rmtree(d)
    for pd in config.PROJECTS.iterdir() if config.PROJECTS.exists() else []:
        try:
            st = projects.settings(pd.name)
            if slug(s) in (st.get("char_loras") or []):
                projects.save_settings(pd.name, {"char_loras": [x for x in st["char_loras"] if x != slug(s)]})
        except Exception:  # noqa: BLE001
            pass


# --- per project ---------------------------------------------------------------------------------------------------
def enabled(name):
    try:
        on = projects.settings(name).get("char_loras") or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for s in on:
        try:
            out.append(get(s))
        except FileNotFoundError:
            pass
    return out


def set_enabled(name, s, on):
    cur = [x for x in (projects.settings(name).get("char_loras") or []) if x != slug(s)]
    if on:
        get(s)
        cur.append(slug(s))
    projects.save_settings(name, {"char_loras": cur})
    return cur


def for_characters(name, characters, arch=None):
    """The project's imported LoRAs for the requested characters (matched by name, case-insensitive).
    arch: only that kind ('sdxl' or 'anima')."""
    want = {str(c).strip().lower() for c in characters or [] if str(c).strip()}
    return [m for m in enabled(name) if (m["name"].lower() in want or m["slug"] in want)
            and (arch is None or kind(m) == arch)]


def always_on(name, arch):
    """The project's enabled LoRAs marked "always on" (style LoRAs) of that kind."""
    return [m for m in enabled(name) if m.get("always") and kind(m) == arch]


def prompt_tags(m, one=True):
    return m["triggers"] + (m["look"][:8] if one else [])


# --- downloading -----------------------------------------------------------------------------------------------------
def _host_ok(host):
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in HOSTS)


def resolve_url(url, get_json=None):
    """A LoRA page or file link -> (direct download url, token env var or None)."""
    u = urllib.parse.urlparse(url.strip())
    if u.scheme != "https" or not _host_ok(u.hostname):
        raise ValueError("paste an https link from huggingface.co or civitai.com (or upload the .safetensors file)")
    host = u.hostname.lower()
    if host.endswith("huggingface.co"):
        path = u.path.replace("/blob/", "/resolve/")
        if "/resolve/" not in path or not path.lower().endswith(EXT):
            raise ValueError("on Hugging Face, link the .safetensors file itself (open it in Files and versions, copy "
                             "the link)")
        return f"https://huggingface.co{path}", "HF_TOKEN"
    q = urllib.parse.parse_qs(u.query)
    m = re.match(r"^/api/download/models/(\d+)", u.path)
    if m:
        return f"https://civitai.com/api/download/models/{m.group(1)}", "CIVITAI_TOKEN"
    if q.get("modelVersionId"):
        return f"https://civitai.com/api/download/models/{int(q['modelVersionId'][0])}", "CIVITAI_TOKEN"
    m = re.match(r"^/models/(\d+)", u.path)
    if m:                                            # model page without a version: take its newest version
        info = (get_json or _get_json)(f"https://civitai.com/api/v1/models/{m.group(1)}")
        vers = info.get("modelVersions") or []
        if not vers:
            raise ValueError("that Civitai model has no downloadable versions")
        return f"https://civitai.com/api/download/models/{int(vers[0]['id'])}", "CIVITAI_TOKEN"
    raise ValueError("couldn't find the download in that Civitai link: open the LoRA's page and copy its address")


def _opener():
    from . import web
    return urllib.request.build_opener(web._SafeRedirect)


def _get_json(url):
    from . import web
    web.check_url(url)
    with _opener().open(urllib.request.Request(url, headers={"User-Agent": "ModStudio"}), timeout=30) as r:
        return json.loads(r.read(5_000_000))


def download(url, name, triggers=None, look=None, weight=0.8, log=print, cancel=None, opener=None, get_json=None):
    from . import web
    direct, tok_env = resolve_url(url, get_json)
    web.check_url(direct)
    req = urllib.request.Request(direct, headers={"User-Agent": "ModStudio"})
    tok = os.environ.get(tok_env or "", "")
    if tok:
        req.add_unredirected_header("Authorization", f"Bearer {tok}")   # never forwarded to a redirect's host
    log(f"downloading the LoRA from {urllib.parse.urlparse(direct).hostname} ...")
    fd, tmp = tempfile.mkstemp(suffix=EXT, dir=root())
    os.close(fd)
    try:
        try:
            r = (opener or _opener()).open(req, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError("the site wants you signed in for this download: add your "
                                   f"{tok_env} as a Vast account environment variable (never in the template), restart, "
                                   "or download the file yourself and upload it") from None
            raise
        with r, open(tmp, "wb") as f:
            cd = r.headers.get("Content-Disposition") or ""
            fn = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', cd)
            fname = urllib.parse.unquote(fn.group(1)) if fn else urllib.parse.urlparse(r.geturl()).path
            if not fname.lower().endswith(EXT):
                raise ValueError(f"that download is {Path(fname).suffix or 'not a .safetensors file'}: only .safetensors "
                                 "LoRAs are accepted (.ckpt/.pt files can run code when loaded)")
            n, last = 0, time.time()
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("cancelled")
                chunk = r.read(4 * 1024 * 1024)
                if not chunk:
                    break
                n += len(chunk)
                if n > MAX_BYTES:
                    raise ValueError("the download is over 2 GB: that's not a character LoRA")
                f.write(chunk)
                if time.time() - last > 5:
                    log(f"  {n // 1024 // 1024} MB ...")
                    last = time.time()
        return add(name, tmp, triggers, look, weight, source=url, log=log)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
