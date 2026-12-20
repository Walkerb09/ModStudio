#!/usr/bin/env bash
# Mod Studio full installer (the part install.sh runs in the background). Safe to run again.
#   bash install_core.sh [--huihui] [--model REPO] [--no-art] [--no-renpy] [--no-gamemaker] [--no-unity]
#                        [--no-start] [--skip-models]
#   --huihui        use huihui-ai/Huihui-Qwen3.6-27B-abliterated (the same 27B the Director uses; shares its download)
#   --model REPO    any Hugging Face model vLLM can serve
#   --no-art        skip the image models (SDXL + pixel-art LoRA ~7 GB, Animagine XL 4.0 anime model)
#   --no-anime      skip only the NoobAI-XL anime image model (Animagine stays a one-click download in the Art tab)
#   --no-sound      skip the Stable Audio Open sound-effects model (gated: accept its license on Hugging Face first)
#   --no-testing    skip Wine + virtual screen (Build tab > Test in the cloud)
#   --no-renpy      skip the Ren'Py SDK + unrpyc
#   --no-gamemaker  skip UndertaleModTool CLI
#   --no-unity      skip ILSpy + Cpp2IL
#   --no-start      install only; don't start the services
set -uo pipefail
export HOME="${HOME:-/root}"   # supervisor may start us without HOME; .NET lives under it
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WS=/workspace
MS=$WS/modstudio
APP=$MS/app
VENV=$MS/venv
TOOLS=$MS/tools
export HF_HOME=$WS/.cache/huggingface HF_XET_HIGH_PERFORMANCE=1
MODEL="${MODSTUDIO_MODEL:-trohrbaugh/Qwen3.6-27B-heretic}"
ART=1; ANIME=1; SOUND=1; TESTING=1; RENPY=1; GM=1; UNITY=1; START=1; MODELS=1
RENPY_VERSION="${RENPY_VERSION:-8.3.7}"
while [ $# -gt 0 ]; do
  case "$1" in
    --huihui) MODEL=huihui-ai/Huihui-Qwen3.6-27B-abliterated ;;
    --model) shift; MODEL="$1" ;;
    --no-art) ART=0 ;;
    --no-anime) ANIME=0 ;;
    --no-sound) SOUND=0 ;;
    --no-testing) TESTING=0 ;;
    --no-renpy) RENPY=0 ;;
    --no-gamemaker) GM=0 ;;
    --no-unity) UNITY=0 ;;
    --no-start) START=0 ;;
    --skip-models) MODELS=0 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
  esac
  shift
done
log(){ echo; echo ">>> $*"; }
stop(){ echo; echo "INSTALL_STOPPED: $*"; exit 1; }
warn(){ echo "WARNING: $*"; WARNINGS+=("$*"); }
WARNINGS=()
VERSION="$(cat "$HERE/VERSION" 2>/dev/null || echo dev)"
echo "== Mod Studio $VERSION full install started $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "   model: $MODEL   art:$ART renpy:$RENPY gamemaker:$GM unity:$UNITY"
[ -s "$HF_HOME/token" ] && echo "HF_TOKEN found" || echo "HF_TOKEN NOT SET (public models still download; your private repos and backups won't work)"

# --- checks before anything big ------------------------------------------------
command -v nvidia-smi >/dev/null || stop "no nvidia-smi: this needs an NVIDIA GPU instance"
VRAM=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1 | tr -d ' ')
echo "GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1) (${VRAM} MB)"
[ "$VRAM" -ge 40000 ] || warn "GPU has ${VRAM} MB; the 27B needs about 30 GB even in FP8. Use --model with a smaller model."
FREE=$(df -B1 --output=avail $WS | tail -1)
NEED=$(( (MODELS ? 62 : 0) + (ART ? 8 : 0) + 6 ))
[ "$FREE" -ge $((NEED * 1000000000)) ] || stop "only $((FREE / 1000000000)) GB free on /workspace; this install needs about ${NEED} GB plus room for games (use a 200 GB disk)"

# --- system packages --------------------------------------------------------------
log "System packages"
if command -v apt-get >/dev/null; then
  SUDO=""; [ "$(id -u)" = 0 ] || SUDO="sudo"
  ($SUDO apt-get update -qq && DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq \
     git curl unzip bzip2 p7zip-full innoextract libicu-dev nodejs poppler-utils >/dev/null) || warn "apt-get failed; continuing with what's installed"
fi
command -v git >/dev/null || stop "git is missing"

# --- app code (older copy kept in backups) ------------------------------------------
log "Mod Studio $VERSION app -> $APP"
mkdir -p "$MS" "$TOOLS" "$MS/backups"
if [ "$HERE" != "$APP" ]; then
  if [ -d "$APP" ] && ! diff -rq "$HERE/studio" "$APP/studio" >/dev/null 2>&1; then
    OLD="$MS/backups/app_$(cat "$APP/VERSION" 2>/dev/null || echo old)_$(date +%Y%m%d-%H%M%S)"
    mv "$APP" "$OLD" && echo "previous app moved to $OLD"
  fi
  mkdir -p "$APP"
  cp -r "$HERE/." "$APP/"
fi
cp "$APP/tools/"*.csx "$TOOLS/"

# --- Python environment -----------------------------------------------------------------
log "Python environment ($VENV): vLLM, diffusers, tools"
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh || stop "could not install uv"
[ -x "$VENV/bin/python" ] || uv venv --python 3.12 "$VENV" || stop "could not create $VENV"
UVP=(uv pip install --python "$VENV/bin/python")
# vLLM chooses its exact torch. --torch-backend=auto picks the PyTorch build that matches THIS host's GPU driver
# (the template's own CUDA version doesn't matter: everything here comes from pip wheels).
# Blackwell and newer (compute capability 10+, e.g. RTX PRO 6000 / RTX 50xx / B200) need a CUDA 12.8+ PyTorch build:
# ask for it directly instead of letting uv guess from the driver.
GPUINFO=$(nvidia-smi --query-gpu=name,driver_version,compute_cap --format=csv,noheader 2>/dev/null | head -1)
CC=$(echo "$GPUINFO" | awk -F', ' '{print $3}'); TB=auto
case "$CC" in 1[0-9].*|[2-9][0-9].*) TB=cu128 ;; esac
echo "GPU: ${GPUINFO:-unknown} -> PyTorch backend: $TB"
"${UVP[@]}" --torch-backend=$TB -U vllm "huggingface_hub[hf_xet]>=0.35" \
  || { warn "uv without --torch-backend (old uv?)"; "${UVP[@]}" -U vllm "huggingface_hub[hf_xet]>=0.35"; } \
  || stop "vLLM install failed"
# Freeze what vLLM chose (torch family + transformers) so the extras below can never change it.
uv pip freeze --python "$VENV/bin/python" | grep -iE '^(torch|torchvision|torchaudio|triton|transformers|vllm)==' \
  | sed -E 's/\+[A-Za-z0-9.]+$//' > "$MS/vllm-constraints.txt"
# Does this PyTorch build have kernels for THIS GPU? ("no kernel image is available" otherwise.) If not, reinstall the
# same version from the CUDA 12.8 / 12.9 / 13.0 channel until one does.
torch_arch() {
  "$VENV/bin/python" - <<'PY' 2>/dev/null | tail -1
import torch
if not torch.cuda.is_available():
    print("NOGPU")
else:
    maj, mi = torch.cuda.get_device_capability(0)
    arch = f"sm_{maj}{mi}"
    have = torch.cuda.get_arch_list()
    # a card runs kernels built for its own arch, for an older minor of the same major (sm_80 code runs on sm_86 /
    # sm_89, e.g. L40S, A6000, RTX 6000 Ada), or PTX (compute_XY) it can compile itself. The real test is running one.
    def num(a):
        try:
            return int(a.split("_")[1])
        except Exception:
            return -1
    compat = arch in have or any(a.startswith("sm_") and num(a) // 10 == maj and num(a) % 10 <= mi for a in have) \
        or any(a.startswith("compute_") and 0 <= num(a) <= maj * 10 + mi for a in have)
    ran = False
    if compat:
        try:
            x = torch.randn(256, 256, device="cuda", dtype=torch.float16)
            y = torch.nn.functional.conv2d(torch.randn(1, 3, 32, 32, device="cuda"), torch.randn(4, 3, 3, 3, device="cuda"))
            torch.cuda.synchronize()
            ran = bool(torch.isfinite((x @ x).float().sum()).item()) and y.shape[1] == 4
        except Exception as e:
            print(f"kernel test failed: {str(e)[:120]}")
    print("OK" if ran else f"MISSING {arch} (torch {torch.__version__}, CUDA {torch.version.cuda}, has {' '.join(have)})")
PY
}
A=$(torch_arch); echo "PyTorch kernels for this GPU: $A"
case "$A" in MISSING*)
  grep -iE '^(torch|torchvision|torchaudio)==' "$MS/vllm-constraints.txt" > "$MS/torch-pins.txt"
  for cu in cu128 cu129 cu130; do
    warn "this PyTorch build has no kernels for this GPU ($A): reinstalling the same version from the $cu channel"
    "${UVP[@]}" --reinstall -c "$MS/torch-pins.txt" $(cut -d= -f1 "$MS/torch-pins.txt") \
      --index-url "https://download.pytorch.org/whl/$cu" --extra-index-url https://pypi.org/simple \
      && A=$(torch_arch) && echo "PyTorch kernels for this GPU: $A" && [ "$A" = OK ] && break
  done
  [ "$A" = OK ] || stop "no PyTorch build with kernels for this GPU ($A). Send Claude the lines above."
esac
echo "pinned: $(tr '\n' ' ' < "$MS/vllm-constraints.txt")"
EXTRAS=(diffusers accelerate peft safetensors pillow fonttools datasets tensorboard bitsandbytes "rembg[cpu]" unrpa
        soundfile torchsde ftfy)
# all at once (fast); if any one fails, one by one so a single bad package can't take diffusers down with it
if ! "${UVP[@]}" --torch-backend=$TB -c "$MS/vllm-constraints.txt" "${EXTRAS[@]}" \
   && ! "${UVP[@]}" -c "$MS/vllm-constraints.txt" "${EXTRAS[@]}"; then
  log "Installing the art/tool packages one by one"
  for p in "${EXTRAS[@]}"; do
    "${UVP[@]}" --torch-backend=$TB -c "$MS/vllm-constraints.txt" "$p" >/tmp/ms_pkg.log 2>&1 \
      || "${UVP[@]}" -c "$MS/vllm-constraints.txt" "$p" >/tmp/ms_pkg.log 2>&1 \
      || { warn "package $p failed to install: $(tail -n 2 /tmp/ms_pkg.log | tr '\n' ' ' | cut -c1-300)"; }
  done
fi
"${UVP[@]}" gdown >/dev/null 2>&1 || warn "gdown not installed (only Google Drive link imports need it)"
# Enigma Virtual Box unpacker: optional, installed on its own so it can never block the art packages
"$VENV/bin/python" -c "import evbunpack" 2>/dev/null || "${UVP[@]}" evbunpack >/dev/null 2>&1 \
  || "${UVP[@]}" "git+https://github.com/mos9527/evbunpack" >/dev/null 2>&1 \
  || warn "evbunpack not installed (only games packed with Enigma Virtual Box need it)"
"$VENV/bin/python" -c "import diffusers, accelerate, peft" 2>/dev/null \
  || warn "ART WILL BE OFF: diffusers/accelerate/peft are not importable (see the package warnings above)"
"${UVP[@]}" -c "$MS/vllm-constraints.txt" controlnet_aux \
  || warn "controlnet_aux not installed (layout references will use the built-in line finder)"
"$VENV/bin/python" - <<'PY' || stop "vLLM does not start in this environment (see the error above)"
import importlib.util, torch
assert torch.cuda.is_available(), "PyTorch sees no GPU (driver too old for this PyTorch build?)"
x = torch.ones(256, 256, device="cuda") @ torch.ones(256, 256, device="cuda")
if importlib.util.find_spec("torchaudio"):
    import torchaudio  # noqa: F401  (raises if its CUDA build differs from torch's)
import transformers.processing_utils  # noqa: F401  (imports torchaudio the way vLLM does)
import vllm.engine.arg_utils  # noqa: F401  (the import that failed before)
import vllm
print("VLLM_READY", vllm.__version__, "TORCH", torch.__version__, "CUDA", torch.version.cuda,
      "GPU", torch.cuda.get_device_name(0))
PY

# --- cloud testing tools ------------------------------------------------------------------
if [ "$TESTING" = 1 ]; then
  log "Installing Wine + virtual screen (cloud testing)"
  bash "$HERE/install_testing.sh" || warn "cloud testing tools not installed (run install_testing.sh later)"
fi

# --- models -------------------------------------------------------------------------------
if [ "$MODELS" = 1 ]; then
  log "Downloading $MODEL (~56 GB; resumes if interrupted)"
  "$VENV/bin/hf" download "$MODEL" --exclude "*.gguf" --exclude "original/*" >/dev/null || stop "model download failed for $MODEL"
  echo "MODEL_READY $MODEL"
  if [ "$ART" = 1 ]; then
    log "Downloading SDXL + pixel-art LoRA (~7 GB)"
    "$VENV/bin/hf" download stabilityai/stable-diffusion-xl-base-1.0 \
      --include "*.json" --include "*fp16.safetensors" --include "tokenizer*/*" --include "*.txt" >/dev/null || warn "SDXL download failed (Art tab off)"
    "$VENV/bin/hf" download nerijs/pixel-art-xl >/dev/null || warn "pixel-art LoRA download failed"
    if [ "$ANIME" = 1 ]; then
      log "Downloading NoobAI-XL 1.1 Epsilon (anime image model, ~7 GB)"
      "$VENV/bin/hf" download Laxhar/noobai-XL-1.1 --include model_index.json --include "unet/*" \
        --include "vae/*" --include "text_encoder/*" --include "text_encoder_2/*" --include "tokenizer/*" \
        --include "tokenizer_2/*" --include "scheduler/*" >/dev/null || warn "NoobAI download failed (Art tab > Download retries)"
    fi
  fi
  if [ "$SOUND" = 1 ]; then
    log "Downloading Stable Audio Open 1.0 (sound effects, ~5 GB; gated - needs its license accepted on Hugging Face)"
    "$VENV/bin/hf" download stabilityai/stable-audio-open-1.0 --include model_index.json --include "scheduler/*" \
      --include "text_encoder/*" --include "tokenizer/*" --include "transformer/*" --include "vae/*" \
      --include "projection_model/*" >/dev/null \
      || warn "Sound model not downloaded: accept the license at https://huggingface.co/stabilityai/stable-audio-open-1.0 then use Sound tab > Download"
  fi
fi

# --- engine tools ---------------------------------------------------------------------------
export DOTNET_ROOT="$HOME/.dotnet" PATH="$HOME/.dotnet:$HOME/.dotnet/tools:$PATH" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
if [ "$GM" = 1 ] || [ "$UNITY" = 1 ]; then
  log ".NET 10 SDK (GameMaker tools, Unity decompiler, BepInEx plugin builds)"
  if ! "$HOME/.dotnet/dotnet" --list-sdks 2>/dev/null | grep -q '^10\.'; then
    curl -sSL https://dot.net/v1/dotnet-install.sh -o /tmp/dotnet-install.sh \
      && bash /tmp/dotnet-install.sh --channel 10.0 --install-dir "$HOME/.dotnet" >/dev/null || warn ".NET install failed"
  fi
fi
if [ "$GM" = 1 ] && ! [ -x "$TOOLS/utmt/UndertaleModCli" ]; then
  log "UndertaleModTool CLI (GameMaker data.win): latest release, Linux build"
  URL=$(curl -s https://api.github.com/repos/UnderminersTeam/UndertaleModTool/releases/latest | "$VENV/bin/python" -c "
import json,re,sys
for a in json.load(sys.stdin).get('assets',[]):
    if re.match(r'UTMT_CLI_.*Ubuntu\.zip$', a['name']): print(a['browser_download_url']); break
" 2>/dev/null || true)
  if [ -n "$URL" ] && curl -sSfL "$URL" -o /tmp/utmt.zip; then
    rm -rf "$TOOLS/utmt" && mkdir -p "$TOOLS/utmt" && "$VENV/bin/python" -c "import sys,zipfile;zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" /tmp/utmt.zip "$TOOLS/utmt"
    EXE=$(find "$TOOLS/utmt" -type f -name UndertaleModCli | head -1)
    if [ -n "$EXE" ]; then
      chmod +x "$EXE"; [ "$EXE" = "$TOOLS/utmt/UndertaleModCli" ] || ln -sf "$EXE" "$TOOLS/utmt/UndertaleModCli"
      echo "UTMT_READY $(basename "$URL")"
    fi
  fi
  if ! [ -x "$TOOLS/utmt/UndertaleModCli" ]; then
    echo "release download didn't work; building from source with .NET 10 ..."
    rm -rf /tmp/utmt-src && git clone -q --depth 1 --recurse-submodules --shallow-submodules \
        https://github.com/UnderminersTeam/UndertaleModTool /tmp/utmt-src \
      && (cd /tmp/utmt-src && dotnet publish UndertaleModCli -c Release --no-self-contained -o "$TOOLS/utmt" >/tmp/utmt-build.log 2>&1) \
      && echo "UTMT_READY (built)" \
      || warn "UndertaleModTool CLI not installed (see /tmp/utmt-build.log): compiled GameMaker games won't work"
  fi
  if [ -x "$TOOLS/utmt/UndertaleModCli" ]; then
    "$TOOLS/utmt/UndertaleModCli" --help >/dev/null 2>&1 || warn "UndertaleModCli is installed but won't run (missing .NET runtime?)"
  fi
fi
if [ "$UNITY" = 1 ]; then
  log "ILSpy (Unity Mono) + Cpp2IL (Unity IL2CPP)"
  [ -x "$HOME/.dotnet/tools/ilspycmd" ] || dotnet tool install -g ilspycmd > /tmp/ilspy-install.log 2>&1 \
    || warn "ilspycmd install failed (see /tmp/ilspy-install.log)"
  if [ ! -e "$TOOLS/cpp2il/Cpp2IL" ]; then
    URL=$(curl -s https://api.github.com/repos/SamboyCoding/Cpp2IL/releases | "$VENV/bin/python" -c "
import json,sys
for rel in json.load(sys.stdin):
    for a in rel.get('assets',[]):
        n=a['name'].lower()
        if 'linux' in n and not n.endswith(('.zip','.pdb')) and 'netframework' not in n:
            print(a['browser_download_url']); raise SystemExit
" 2>/dev/null || true)
    if [ -n "$URL" ]; then mkdir -p "$TOOLS/cpp2il" && curl -sSL "$URL" -o "$TOOLS/cpp2il/Cpp2IL" && chmod +x "$TOOLS/cpp2il/Cpp2IL" && echo "CPP2IL_READY"
    else warn "Cpp2IL not found: IL2CPP Unity games won't be decompiled"; fi
  fi
fi
if [ "$RENPY" = 1 ]; then
  log "Ren'Py SDK $RENPY_VERSION + unrpyc"
  if [ ! -e "$TOOLS/renpy-sdk/renpy.sh" ]; then
    curl -sSfL "https://www.renpy.org/dl/$RENPY_VERSION/renpy-$RENPY_VERSION-sdk.tar.bz2" -o /tmp/renpy.tar.bz2 \
      && tar -xjf /tmp/renpy.tar.bz2 -C "$TOOLS" && mv "$TOOLS/renpy-$RENPY_VERSION-sdk" "$TOOLS/renpy-sdk" && echo "RENPY_READY" \
      || warn "Ren'Py SDK download failed (set RENPY_VERSION to a current release)"
  fi
  [ -d "$TOOLS/unrpyc" ] || git clone -q --depth 1 https://github.com/CensoredUsername/unrpyc "$TOOLS/unrpyc" || warn "unrpyc clone failed"
fi

# --- fonts for Fonts & Fit (all SIL Open Font License) ---------------------------------------------
log "Fonts (Noto Sans, Noto Sans JP/SC for leftover CJK, pixel fonts)"
if command -v apt-get >/dev/null; then
  DEBIAN_FRONTEND=noninteractive ${SUDO:-} apt-get install -y -qq fonts-noto-core fonts-noto-cjk fonts-dejavu-core ffmpeg >/dev/null 2>&1 \
    && echo "system fonts installed" || echo "system font packages unavailable; using downloads only"
fi
mkdir -p "$TOOLS/fonts"
G=https://raw.githubusercontent.com/google/fonts/main/ofl
get_font() {   # get_font <file name> <url> [<url> ...]: first URL that downloads a real font wins
  local name="$1"; shift
  [ -s "$TOOLS/fonts/$name" ] && return 0
  for u in "$@"; do
    if curl -sSfL --connect-timeout 15 --max-time 180 --retry 2 "$u" -o "/tmp/$name" 2>/dev/null && \
       "$VENV/bin/python" -c "import sys; from PIL import ImageFont; ImageFont.truetype(sys.argv[1], 16)" "/tmp/$name" 2>/dev/null; then
      mv "/tmp/$name" "$TOOLS/fonts/$name"; echo "font: $name"; return 0
    fi
  done
  echo "font not downloaded: $name (system fonts or your own uploads still work)"
}
get_font NotoSans.ttf "$G/notosans/NotoSans%5Bwdth%2Cwght%5D.ttf" \
  "https://github.com/notofonts/notofonts.github.io/raw/main/fonts/NotoSans/hinted/ttf/NotoSans-Regular.ttf"
get_font NotoSansJP.ttf "$G/notosansjp/NotoSansJP%5Bwght%5D.ttf"
get_font NotoSansSC.ttf "$G/notosanssc/NotoSansSC%5Bwght%5D.ttf"
get_font PixelifySans.ttf "$G/pixelifysans/PixelifySans%5Bwght%5D.ttf"
get_font PressStart2P-Regular.ttf "$G/pressstart2p/PressStart2P-Regular.ttf"

# --- settings + autostart on every boot ----------------------------------------------------------
log "Settings and autostart"
{
  echo "MODSTUDIO_MODEL=$MODEL"
  [ "$ART" = 1 ] || echo "MODSTUDIO_NO_ART=1"
} > "$MS/install.env"
touch "$MS/.installed"
if command -v supervisorctl >/dev/null && [ -d /etc/supervisor/conf.d ]; then
  cat > /etc/supervisor/conf.d/modstudio.conf <<EOF
[program:modstudio]
command=/bin/bash $APP/start.sh --foreground
autostart=true
autorestart=true
startretries=50
stopasgroup=true
killasgroup=true
stdout_logfile=$MS/logs/supervisor.log
redirect_stderr=true
EOF
  mkdir -p "$MS/logs"
  supervisorctl reread >/dev/null && supervisorctl update >/dev/null && echo "AUTOSTART supervisor (starts on every boot)" \
    || warn "supervisor registration failed; start by hand after reboots: bash $APP/start.sh"
  SUPERVISED=1
else
  echo "No supervisor on this image: after a reboot run  bash $APP/start.sh"
  SUPERVISED=0
fi

echo
if [ ${#WARNINGS[@]} -gt 0 ]; then echo "Finished with ${#WARNINGS[@]} warning(s):"; printf '  - %s\n' "${WARNINGS[@]}"; fi
echo "FULL INSTALL COMPLETED (Mod Studio $VERSION, model $MODEL)"
if [ "$START" = 1 ]; then
  if [ "$SUPERVISED" = 1 ]; then supervisorctl restart modstudio >/dev/null; else bash "$APP/start.sh"; fi
  echo "Starting. The model takes a few minutes to load. Check with:  python3 $APP/check_ready.py"
fi
echo "Open: Vast instance card > Open > Instance Portal > Mod Studio  (or the 7862/tcp address with the key: cat $MS/key.txt)"
