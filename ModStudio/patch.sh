#!/usr/bin/env bash
# Quick patch for an instance that already runs Mod Studio: copies the new studio code over the existing install
# (adds new files, replaces changed ones, keeps everything else: projects, models, settings, memory), then restarts
# the studio. No package or font downloads. Use update.sh instead if a release note says new packages are needed.
#   cd /workspace && unzip -o ModStudio_Patch_V0xx.zip -d ms_patch && bash ms_patch/patch.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MS=${MODSTUDIO_DIR:-/workspace/modstudio}; APP=$MS/app; VENV=$MS/venv; TOOLS=$MS/tools
[ -d "$APP/studio" ] || { echo "No Mod Studio install at $APP: use the full install (or update.sh) instead."; exit 1; }
FROM=$(cat "$APP/VERSION" 2>/dev/null || echo "?"); TO=$(cat "$HERE/VERSION")
echo "== Patching Mod Studio $FROM -> $TO"
BK="$MS/backups/app_${FROM}_$(date +%Y%m%d-%H%M%S)"
mkdir -p "$MS/backups" && cp -r "$APP" "$BK" && echo "previous code kept in $BK (to undo: rm -rf $APP && cp -r $BK $APP)"
cp -r "$HERE/studio/." "$APP/studio/"
[ -d "$HERE/tools" ] && { mkdir -p "$APP/tools" "$TOOLS"; cp -r "$HERE/tools/." "$APP/tools/"; cp "$HERE/tools/"*.csx "$TOOLS/" 2>/dev/null; }
# scripts are replaced via a new file + rename: a running start.sh keeps reading its old copy safely
for f in VERSION update.sh patch.sh start.sh check_ready.py README.md install_testing.sh install_core.sh install.sh; do
  [ -f "$HERE/$f" ] && cp "$HERE/$f" "$APP/.$f.new" && mv -f "$APP/.$f.new" "$APP/$f"
done
chmod +x "$APP"/*.sh 2>/dev/null
find "$APP/studio" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null
# packages a newer studio expects: install only if missing (fast when they're there)
"$VENV/bin/python" -c "import soundfile, torchsde" 2>/dev/null || {
  echo "installing soundfile + torchsde ..."
  export PATH="$HOME/.local/bin:${HOME:-/root}/.local/bin:$PATH"
  C=$(mktemp); uv pip freeze --python "$VENV/bin/python" 2>/dev/null | grep -iE '^(torch|torchvision|torchaudio|triton|transformers|vllm)==' > "$C"
  uv pip install --python "$VENV/bin/python" -q -c "$C" soundfile torchsde 2>/dev/null \
    || "$VENV/bin/python" -m pip install -q soundfile torchsde; }
# cloud-testing renderers (V0.9.3+): software OpenGL + Vulkan + DXVK, installed only if something is missing
if command -v wine >/dev/null || command -v wine64 >/dev/null; then
  if [ ! -f "$MS/dxvk/x64/d3d11.dll" ] || ! "$VENV/bin/python" -c "import playwright" 2>/dev/null \
     || ! ls /usr/share/vulkan/icd.d/lvp_icd*.json >/dev/null 2>&1 \
     || [ ! -x "$MS/tools/pgmmv-player/bin/pgmmv-player" ] \
     || ! ls /usr/lib/x86_64-linux-gnu/dri/swrast_dri.so /usr/lib/x86_64-linux-gnu/dri/*llvmpipe* >/dev/null 2>&1; then
    echo "installing the test tools (OpenGL/Vulkan/DXVK + the RPG Maker test browser, a few minutes) ..."
    MODSTUDIO_HOME="$MS" bash "$APP/install_testing.sh" 2>&1 | grep -E "==|!!|ok|OpenGL|deviceName" || true
  fi
fi
# an independent Pixel Game Maker MV decoder to cross-check the studio's own against (V0.11.1+, optional)
"$VENV/bin/python" -c "import pgmm_decrypt" 2>/dev/null || \
  "$VENV/bin/python" -m pip install -q "git+https://github.com/blluv/pgmm_decrypt.git" 2>/dev/null || \
  echo "(pgmm_decrypt not installed: Pixel Game Maker MV games use the studio's decoder without a cross-check)"
# packed-exe unpacking (V0.11.4+): Enigma Virtual Box (evbunpack), Inno Setup installers (innoextract), 7-Zip
"$VENV/bin/python" -c "import evbunpack" 2>/dev/null || uv pip install --python "$VENV/bin/python" -q evbunpack 2>/dev/null \
  || uv pip install --python "$VENV/bin/python" -q "git+https://github.com/mos9527/evbunpack" 2>/dev/null \
  || "$VENV/bin/python" -m pip install -q "git+https://github.com/mos9527/evbunpack" 2>/dev/null \
  || echo "(evbunpack not installed: games packed with Enigma Virtual Box can't be unpacked)"
"$VENV/bin/python" -c "import gdown" 2>/dev/null || uv pip install --python "$VENV/bin/python" -q gdown 2>/dev/null || true
# art packages missing (an older install's batch failed on evbunpack): install them one by one
"$VENV/bin/python" -c "import diffusers, accelerate, peft" 2>/dev/null || for p in diffusers accelerate peft safetensors \
    pillow fonttools datasets tensorboard bitsandbytes "rembg[cpu]" unrpa soundfile torchsde controlnet_aux; do
  uv pip install --python "$VENV/bin/python" -q -c "$MS/vllm-constraints.txt" "$p" 2>/dev/null || echo "(package $p failed to install)"
done
# animation (V0.22.0+): Wan 2.2 needs a recent diffusers (first + last frame, two experts) and ftfy for its prompts
"$VENV/bin/python" -c "import ftfy" 2>/dev/null || uv pip install --python "$VENV/bin/python" -q ftfy 2>/dev/null \
  || "$VENV/bin/python" -m pip install -q ftfy 2>/dev/null || echo "(ftfy not installed: animation prompts can't be cleaned)"
"$VENV/bin/python" - <<'PYCHK' 2>/dev/null || { echo "updating diffusers for the Animate tab (Wan 2.2) ..."
import inspect, diffusers
from diffusers import WanImageToVideoPipeline
assert "last_image" in inspect.signature(WanImageToVideoPipeline.__call__).parameters
assert "load_into_transformer_2" in inspect.getsource(WanImageToVideoPipeline.load_lora_weights)
PYCHK
  uv pip install --python "$VENV/bin/python" -q -U -c "$MS/vllm-constraints.txt" diffusers 2>/dev/null \
    || "$VENV/bin/python" -m pip install -q -U diffusers 2>/dev/null || echo "(diffusers update failed: the Animate tab will say so)"; }
command -v innoextract >/dev/null && command -v 7z >/dev/null || { SUDO=""; [ "$(id -u)" != 0 ] && command -v sudo >/dev/null && SUDO=sudo
  $SUDO apt-get install -y -qq innoextract p7zip-full >/dev/null 2>&1 || true; }
# the PDF reader for the Pixel Game Maker MV spec (V0.11.0+)
command -v pdftotext >/dev/null || { SUDO=""; [ "$(id -u)" != 0 ] && command -v sudo >/dev/null && SUDO=sudo
  $SUDO apt-get install -y -qq poppler-utils >/dev/null 2>&1 || "$VENV/bin/python" -m pip install -q pypdf 2>/dev/null || true; }
# layout references (V0.9.5+): pose / line-art detectors. Optional: without them the studio uses its own line finder
"$VENV/bin/python" -c "import controlnet_aux" 2>/dev/null || {
  echo "installing controlnet_aux (pose + line-art detectors for layout references) ..."
  export PATH="$HOME/.local/bin:${HOME:-/root}/.local/bin:$PATH"
  C=$(mktemp); uv pip freeze --python "$VENV/bin/python" 2>/dev/null | grep -iE '^(torch|torchvision|torchaudio|triton|transformers|vllm|diffusers|numpy|huggingface.hub)==' > "$C"
  uv pip install --python "$VENV/bin/python" -q -c "$C" controlnet_aux 2>/dev/null \
    || "$VENV/bin/python" -m pip install -q -c "$C" controlnet_aux 2>/dev/null \
    || echo "  (controlnet_aux not installed: layouts use the built-in line finder)"; }
"$VENV/bin/python" -c "import sys; sys.path.insert(0, '$APP'); import studio.server" \
  || { echo "!! the patched code doesn't import; restoring the previous version"; rm -rf "$APP"; cp -r "$BK" "$APP"; exit 1; }
if [ -f "$MS/.studio_loop" ] && pgrep -f "studio.server" >/dev/null; then
  pkill -f "studio.server" && echo "studio restarted with the new code (Qwen stays loaded)"
elif command -v supervisorctl >/dev/null && supervisorctl status modstudio >/dev/null 2>&1; then
  supervisorctl restart modstudio >/dev/null && echo "studio restarted; Qwen is loading again (3-6 minutes). From now on, patches won't reload Qwen."
else
  echo "restart the studio to load the patch (start.sh)"
fi
echo "== Patched to $TO. Hard-refresh the studio page (Ctrl+F5)."
