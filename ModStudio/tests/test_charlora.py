"""Imported character LoRAs: file checks, library, prompts, adapter loading, links, downloads and the server routes.
Run: python3 tests/test_charlora.py"""
import io
import json
import os
import pickle
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey", MODSTUDIO_PORT="17866")
sys.path.insert(0, str(ROOT))
from studio import art, artcheck, charlora, coder, projects, style  # noqa: E402


def st_file(path, tensors, meta=None, pad=64):
    hdr = dict(tensors)
    if meta:
        hdr["__metadata__"] = meta
    h = json.dumps(hdr).encode()
    Path(path).write_bytes(len(h).to_bytes(8, "little") + h + b"\0" * pad)
    return Path(path)


def sdxl_lora(path, tags=None):
    t = {"lora_te2_text_model_encoder_layers_0_mlp_fc1.lora_down.weight": {"dtype": "F16", "shape": [16, 1280],
                                                                           "data_offsets": [0, 0]},
         "lora_unet_input_blocks_4_1_transformer_blocks_0_attn2_to_k.lora_down.weight":
             {"dtype": "F16", "shape": [16, 2048], "data_offsets": [0, 0]}}
    meta = {"ss_base_model_version": "sdxl_base_v1-0"}
    if tags:
        meta["ss_tag_frequency"] = json.dumps({"10_kaguya": tags})
    return st_file(path, t, meta)


def test_inspect():
    d = TMP / "f"
    d.mkdir()
    info = charlora.inspect(sdxl_lora(d / "a.safetensors", {"shinomiya kaguya": 40, "black hair": 38, "red eyes": 30}))
    assert info["arch"] == "sdxl" and info["lora"] and info["rank"] == 16
    assert info["tags"][:2] == ["shinomiya kaguya", "black hair"] and info["base"] == "sdxl_base_v1-0"
    # diffusers/peft-style SDXL LoRA without te2 keys: cross-attention width 2048 says SDXL
    peft = st_file(d / "p.safetensors", {"unet.down_blocks.1.attentions.0.transformer_blocks.0.attn2.to_k.lora_A.weight":
                                         {"dtype": "F16", "shape": [8, 2048], "data_offsets": [0, 0]}})
    assert charlora.inspect(peft)["arch"] == "sdxl"
    sd15 = st_file(d / "s.safetensors", {"lora_unet_down_blocks_0_attentions_0_transformer_blocks_0_attn2_to_k.lora_down.weight":
                                         {"dtype": "F16", "shape": [8, 768], "data_offsets": [0, 0]}})
    flux = st_file(d / "x.safetensors", {"lora_unet_double_blocks_0_img_attn_proj.lora_down.weight":
                                         {"dtype": "BF16", "shape": [16, 3072], "data_offsets": [0, 0]}})
    full = st_file(d / "m.safetensors", {"model.diffusion_model.input_blocks.0.0.weight":
                                         {"dtype": "F16", "shape": [320, 4, 3, 3], "data_offsets": [0, 0]},
                                         "conditioner.embedders.1.model.ln_final.weight": {"dtype": "F16", "shape": [1280],
                                                                                            "data_offsets": [0, 0]}})
    for f, msg in ((sd15, "Stable Diffusion 1.5"), (flux, "Flux"), (full, "isn't a LoRA")):
        try:
            charlora.add("Bad", f)
            raise SystemExit(f"accepted {f.name}")
        except ValueError as e:
            assert msg in str(e), (f.name, e)
    # a pickle renamed to .safetensors is refused by the header check, without loading it
    pk = d / "evil.safetensors"
    pk.write_bytes(pickle.dumps({"a": 1}) + b"x" * 100)
    for bad in (pk, ):
        try:
            charlora.add("Evil", bad)
            raise SystemExit("accepted a pickle")
        except ValueError as e:
            assert "not a .safetensors" in str(e), e
    assert not (charlora.root() / "bad").exists() and not (charlora.root() / "evil").exists()
    print("  file checks OK (SDXL accepted; SD1.5, Flux, full models and pickles refused before anything is stored)")


def test_library_and_prompts():
    projects.create("g")
    src = sdxl_lora(TMP / "k.safetensors", {"shinomiya kaguya": 40, "black hair": 38})
    logs = []
    m = charlora.add("Kaguya", src, triggers="", look="black hair, red eyes, folded ponytail", weight=0.75, log=logs.append)
    assert m["triggers"] == ["shinomiya kaguya", "black hair"] and any("training tags" in l for l in logs)
    assert m["weight"] == 0.75 and len(m["sha256"]) == 64 and Path(m["file"]).exists()
    m = charlora.update("kaguya", triggers="shinomiya kaguya, kaguya-sama wa kokurasetai")
    assert m["triggers"] == ["shinomiya kaguya", "kaguya-sama wa kokurasetai"]
    assert charlora.for_characters("g", ["Kaguya"]) == []          # not enabled in this project yet
    charlora.set_enabled("g", "Kaguya", True)
    assert [x["name"] for x in charlora.for_characters("g", ["kaguya", "Lumi"])] == ["Kaguya"]
    pre = style.prompt_prefix("g", "noobai", ["Kaguya"])
    assert pre.startswith("shinomiya kaguya, kaguya-sama wa kokurasetai") and "folded ponytail" in pre
    assert "folded ponytail" not in style.prompt_prefix("g", "noobai", ["Kaguya", "Lumi"])   # several: no looks
    assert style.prompt_prefix("g", "noobai", ["Lumi"]) == ""
    p, dropped = style.drop_conflicts("g", "noobai", "1girl, blonde hair, smiling", ["Kaguya"])
    assert dropped == ["blonde hair"] and "smiling" in p
    assert artcheck.looks("g", ["Kaguya"]) == {"Kaguya": ["black hair", "red eyes", "folded ponytail"]}
    # next to a trained game style: both triggers, the imported look wins
    style.save_config("g", {"use_lora": True, "lora": {"base": "noobai", "file": str(src), "trigger": "g_style",
                                                       "characters": [{"name": "Kaguya", "tag": "kaguya_k1",
                                                                       "look": ["brown hair"]},
                                                                      {"name": "Lumi", "tag": "lumi_a2",
                                                                       "look": ["pink hair"]}]}})
    pre = style.prompt_prefix("g", "noobai", ["Kaguya"])
    assert pre.split(", ")[:2] == ["g_style", "kaguya_k1"] and "shinomiya kaguya" in pre and "brown hair" not in pre
    assert style.known_looks("g", "noobai")["kaguya"][0] == "black hair"
    sysmsg = "\n".join(str(x) for x in [coder.system_prompt("g")]) if hasattr(coder, "system_prompt") else ""
    if sysmsg:
        assert "Imported character LoRAs" in sysmsg and '"characters": ["Kaguya"]' in sysmsg
    style.save_config("g", {"use_lora": False})
    print("  library + prompts OK (trigger words from training tags, per-project switch, looks guard the prompt)")


def test_adapters():
    class Base:
        def __init__(self):
            self.loaded, self.deleted, self.active = [], [], None

        def load_lora_weights(self, folder, weight_name=None, adapter_name=None):
            self.loaded.append(adapter_name)

        def delete_adapters(self, n):
            self.deleted.append(n)

        def set_adapters(self, names, adapter_weights=None):
            self.active = dict(zip(names, adapter_weights))
    b = Base()
    k = charlora.get("kaguya")
    w = art._set_loras(b, "none", None, 0, imported=[k])
    assert b.loaded == ["ic_kaguya"] and w == {"ic_kaguya": 0.75}
    w = art._set_loras(b, "none", None, 0, imported=[])
    assert b.loaded == ["ic_kaguya"] and w == {"ic_kaguya": 0.0}      # stays loaded, switched off
    fakes = [dict(k, slug=f"c{i}", name=f"C{i}", file=f"/x/c{i}.safetensors", sha256=str(i), weight=0.5)
             for i in range(art.MAX_IMPORTED + 1)]
    for f in fakes:
        art._set_loras(b, "none", None, 0, imported=[f])
    on = [n for n in b.__dict__["_ms_loras"] if n.startswith("ic_")]
    assert len(on) <= art.MAX_IMPORTED and "ic_kaguya" in b.deleted and b.active["ic_c6"] == 0.5
    print(f"  adapters OK (loaded once, off when not drawn, at most {art.MAX_IMPORTED} kept)")


class Resp(io.BytesIO):
    def __init__(self, data, headers, url):
        super().__init__(data)
        self.headers, self._url = headers, url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_links_and_download():
    r = charlora.resolve_url
    assert r("https://huggingface.co/u/kaguya-xl/blob/main/kaguya.safetensors") == (
        "https://huggingface.co/u/kaguya-xl/resolve/main/kaguya.safetensors", "HF_TOKEN")
    assert r("https://civitai.com/models/123/kaguya?modelVersionId=456")[0] == "https://civitai.com/api/download/models/456"
    assert r("https://civitai.com/api/download/models/789?type=Model")[0] == "https://civitai.com/api/download/models/789"
    assert r("https://civitai.com/models/123/kaguya", get_json=lambda u: {"modelVersions": [{"id": 999}, {"id": 1}]})[0] \
        == "https://civitai.com/api/download/models/999"
    for bad in ("http://civitai.com/models/1?modelVersionId=2", "https://evil.example/x.safetensors",
                "https://civitai.com.evil.example/models/1", "https://huggingface.co/u/r/blob/main/model.ckpt",
                "https://10.0.0.1/x.safetensors"):
        try:
            r(bad)
            raise SystemExit("accepted " + bad)
        except ValueError:
            pass
    from studio import web
    web.check_url = lambda u: u                                   # no DNS in tests
    seen = {}
    data = sdxl_lora(TMP / "dl.safetensors").read_bytes()

    class Opener:
        def __init__(self, resp=None, err=None):
            self.resp, self.err = resp, err

        def open(self, req, timeout=None):
            seen["auth_unredirected"] = req.unredirected_hdrs.get("Authorization")
            seen["auth_redirected"] = req.headers.get("Authorization")
            if self.err:
                raise self.err
            return self.resp
    os.environ["CIVITAI_TOKEN"] = "secret-token"
    ok = Resp(data, {"Content-Disposition": 'attachment; filename="kaguya_xl.safetensors"'}, "https://cdn.example/f")
    m = charlora.download("https://civitai.com/models/1?modelVersionId=2", "Kaguya2", triggers="kaguya",
                          log=lambda *_: None, opener=Opener(ok))
    assert m["name"] == "Kaguya2" and m["source"].startswith("https://civitai.com")
    assert seen["auth_unredirected"] == "Bearer secret-token" and seen["auth_redirected"] is None
    ck = Resp(b"x" * 100, {"Content-Disposition": 'attachment; filename="kaguya.ckpt"'}, "https://cdn.example/f")
    try:
        charlora.download("https://civitai.com/models/1?modelVersionId=3", "K3", opener=Opener(ck), log=lambda *_: None)
        raise SystemExit("accepted a .ckpt download")
    except ValueError as e:
        assert ".ckpt" in str(e)
    e401 = urllib.error.HTTPError("https://civitai.com/x", 401, "Unauthorized", {}, None)
    try:
        charlora.download("https://civitai.com/models/1?modelVersionId=4", "K4", opener=Opener(err=e401), log=lambda *_: None)
        raise SystemExit("no sign-in message")
    except RuntimeError as e:
        assert "CIVITAI_TOKEN" in str(e) and "secret-token" not in str(e)
    del os.environ["CIVITAI_TOKEN"]
    assert not list(charlora.root().glob("*.safetensors")), "temp files left behind"
    charlora.delete("Kaguya2")
    print("  links + downloads OK (HF/Civitai only, token never follows a redirect, .ckpt refused, temp files cleaned)")


def test_server():
    from studio import server
    threading.Thread(target=server.main, daemon=True).start()
    time.sleep(1.5)

    def call(path, body=None, method=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        rq = urllib.request.Request("http://127.0.0.1:17866" + path, data=data,
                                    method=method or ("POST" if data is not None else "GET"),
                                    headers={"X-Key": "testkey", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rq, timeout=60) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())
    up = sdxl_lora(TMP / "up.safetensors", {"mona": 9}).read_bytes()
    m = call("/api/charlora/upload?project=g&file=mona_xl.safetensors&name=Mona&weight=0.7", raw=up, method="PUT")
    assert m["name"] == "Mona" and m["triggers"] == ["mona"] and m["weight"] == 0.7, m
    bad = call("/api/charlora/upload?project=g&file=mona.ckpt&name=Mona", raw=b"x", method="PUT")
    assert "error" in bad and ".ckpt" in bad["error"]
    lst = call("/api/charlora/list?project=g")
    by = {x["slug"]: x for x in lst["loras"]}
    assert by["mona"]["enabled"] and by["kaguya"]["enabled"] and lst["tokens"]["CIVITAI_TOKEN"] is False
    call("/api/charlora/update", {"slug": "mona", "project": "g", "enabled": False, "look": "purple hair, witch hat"})
    by = {x["slug"]: x for x in call("/api/charlora/list?project=g")["loras"]}
    assert not by["mona"]["enabled"] and by["mona"]["look"] == ["purple hair", "witch hat"]
    call("/api/charlora/delete", {"slug": "mona"})
    assert "mona" not in {x["slug"] for x in call("/api/charlora/list?project=g")["loras"]}
    assert "mona" not in (projects.settings("g").get("char_loras") or [])
    print("  server OK (upload, .ckpt refused, list, switch per project, edit, delete)")


if __name__ == "__main__":
    test_inspect()
    test_library_and_prompts()
    test_adapters()
    test_links_and_download()
    test_server()
    print("ALL IMPORTED LORA TESTS PASSED")
