#!/usr/bin/env python3
"""Read-only readiness check after the full install. Never starts or changes anything.
   python3 /workspace/modstudio/app/check_ready.py"""
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

MS = Path("/workspace/modstudio")
HF = Path("/workspace/.cache/huggingface")   # where the installer downloads (it sets HF_HOME itself; the
                                             # terminal's own HF_HOME, e.g. Vast's /workspace/.hf_home, is elsewhere)
env = {}
if (MS / "install.env").exists():
    for line in (MS / "install.env").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            env[k] = v
MODEL = os.environ.get("MODSTUDIO_MODEL") or env.get("MODSTUDIO_MODEL") or (
    "huihui-ai/Huihui-Qwen3.6-27B-abliterated" if "--huihui" in os.environ.get("MODSTUDIO_INSTALL_FLAGS", "")
    else "trohrbaugh/Qwen3.6-27B-heretic")
failed = False


def item(ok, label, detail="", optional=False, info=""):
    """detail = what's wrong / how to fix (shown only when not ok); info = shown when ok."""
    global failed
    tag = "OK      " if ok else ("OPTIONAL" if optional else "PROBLEM ")
    print(f"{tag} {label}" + (f"  ({info})" if ok and info else (f"  -> {detail}" if detail and not ok else "")))
    failed |= (not ok and not optional)


print("MOD_STUDIO", (MS / "app" / "VERSION").read_text().strip() if (MS / "app" / "VERSION").exists() else "?")
print("MODEL", MODEL)
item((MS / ".installed").exists(), "install finished", "run: bash /workspace/ModStudioFullInstall/install.sh")
item((MS / "venv/bin/vllm").exists(), "vLLM environment", "reinstall: bash install.sh")
snap = HF / "hub" / ("models--" + MODEL.replace("/", "--")) / "snapshots"
weights = list(snap.rglob("*.safetensors")) if snap.exists() else []
item(bool(weights), f"model weights ({len(weights)} files)", "model not downloaded yet")
sdxl = HF / "hub" / "models--stabilityai--stable-diffusion-xl-base-1.0"
item(sdxl.exists() or env.get("MODSTUDIO_NO_ART") == "1", "art model (SDXL)", "Art tab will be off", optional=True)
item((MS / "tools/utmt/UndertaleModCli").exists(), "GameMaker tools (UndertaleModTool CLI)", "compiled GameMaker games off", optional=True)
ilspy = shutil.which("ilspycmd") or (Path.home() / ".dotnet/tools/ilspycmd").exists()
item(bool(ilspy), "Unity decompiler (ILSpy)", "Unity Prepare off", optional=True)
item((MS / "tools/cpp2il/Cpp2IL").exists(), "Unity IL2CPP (Cpp2IL)", "IL2CPP decompile off", optional=True)
item((MS / "tools/renpy-sdk/renpy.sh").exists(), "Ren'Py SDK", "Ren'Py Prepare can't generate tl files", optional=True)
item(bool(shutil.which("node") or shutil.which("nodejs")), "Node.js (JavaScript checks)", "JS syntax checks off", optional=True)
item((HF / "token").exists() or bool(os.environ.get("HF_TOKEN")), "Hugging Face token", "HF sync/backups off", optional=True)

sup = subprocess.run(["supervisorctl", "status", "modstudio"], capture_output=True, text=True) if shutil.which("supervisorctl") else None
item(bool(sup and "RUNNING" in sup.stdout), "autostart (supervisor)",
     (sup.stdout.strip() or sup.stderr.strip()) if sup else "no supervisor: run start.sh after reboots", optional=True)

try:
    with urllib.request.urlopen("http://127.0.0.1:8000/v1/models", timeout=5) as r:
        models = [m["id"] for m in json.load(r)["data"]]
    item("modstudio" in models, "model server (vLLM) answering", str(models), info=MODEL)
except Exception as e:  # noqa: BLE001
    tail = ""
    lf = MS / "logs/vllm.log"
    if lf.exists():
        tail = lf.read_text(errors="replace").strip().splitlines()[-1:] or [""]
        tail = tail[0][-160:]
    item(False, "model server (vLLM) answering", f"still loading or failed ({type(e).__name__}); last log line: {tail}")

vast = {}
if (MS / "vast.env").exists():
    for line in (MS / "vast.env").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            vast[k] = v
port = os.environ.get("MODSTUDIO_PORT") or vast.get("MODSTUDIO_PORT", "7862")
pport = os.environ.get("MODSTUDIO_PORTAL_PORT") or vast.get("MODSTUDIO_PORTAL_PORT", "17861")
key = (MS / "key.txt").read_text().strip() if (MS / "key.txt").exists() else ""
try:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status", headers={"X-Key": key})
    with urllib.request.urlopen(req, timeout=10) as r:
        st = json.load(r)
    item(True, f"studio direct port {port} (key)", info=f"v{st['version']}")
    item(st["art"].get("available", False), "art ready", st["art"].get("error", ""), optional=True)
except Exception as e:  # noqa: BLE001
    item(False, f"studio direct port {port}", f"not answering ({type(e).__name__}); see /workspace/modstudio/logs/studio.log")
if pport != "0":
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{pport}/api/whoami", timeout=10) as r:
            ok = json.load(r).get("trusted")
        item(bool(ok), f"Instance Portal listener {pport}", "answering but not in portal mode")
    except Exception as e:  # noqa: BLE001
        item(False, f"Instance Portal listener {pport}", f"not answering ({type(e).__name__})", optional=True)
    pc = os.environ.get("PORTAL_CONFIG", "")
    if not pc and Path("/etc/environment").exists():
        pc = next((l.split("=", 1)[1] for l in Path("/etc/environment").read_text(errors="replace").splitlines()
                   if l.startswith("PORTAL_CONFIG=")), "")
    item(f":{pport}:" in pc, "Mod Studio button in Vast's PORTAL_CONFIG",
         f"add |localhost:7861:{pport}:/:Mod Studio to PORTAL_CONFIG in your template", optional=True)

ip, ext = os.environ.get("PUBLIC_IPADDR", ""), os.environ.get(f"VAST_TCP_PORT_{port}", "")
print("STUDIO_URL  Vast instance card > Open > Instance Portal > Mod Studio")
print(f"DIRECT_URL  {'http://' + ip + ':' + ext if ip and ext else 'the address for ' + port + '/tcp on your instance card (IP & port info)'}  (key below)")
print("STUDIO_KEY ", key or "(created on first start)")
print("READY" if not failed else "NEEDS_ATTENTION")
raise SystemExit(1 if failed else 0)
