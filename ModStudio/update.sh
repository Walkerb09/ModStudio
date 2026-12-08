#!/usr/bin/env bash
# Update an instance that already has Mod Studio installed, without re-running the full install.
# Keeps the model environment and downloads; updates the studio code, scripts and fonts, then restarts.
#   cd /workspace && unzip -o ModStudio_FreshVast_FullInstall_V0xx.zip -d ModStudioFullInstall && bash ModStudioFullInstall/update.sh
set -uo pipefail
export HOME="${HOME:-/root}"
HERE="$(cd "$(dirname "$0")" && pwd)"
MS=/workspace/modstudio; APP=$MS/app; VENV=$MS/venv; TOOLS=$MS/tools
[ -x "$VENV/bin/python" ] || { echo "No existing install at $MS: run install.sh instead."; exit 1; }
echo "== Updating Mod Studio to $(cat "$HERE/VERSION")"
if [ -d "$APP" ]; then
  OLD="$MS/backups/app_$(cat "$APP/VERSION" 2>/dev/null || echo old)_$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$MS/backups" && cp -r "$APP" "$OLD" && echo "previous app kept in $OLD"
fi
# a running start.sh keeps reading its old file: move it aside instead of overwriting it in place
[ -f "$APP/start.sh" ] && mv -f "$APP/start.sh" "$APP/.start.sh.old"
mkdir -p "$APP" && cp -r "$HERE/." "$APP/" && cp "$APP/tools/"*.csx "$TOOLS/"
export PATH="$HOME/.local/bin:$PATH"
C=$(mktemp); uv pip freeze --python "$VENV/bin/python" | grep -iE '^(torch|torchvision|torchaudio|triton|transformers|vllm)==' > "$C"
uv pip install --python "$VENV/bin/python" -q -c "$C" fonttools pillow datasets tensorboard bitsandbytes soundfile torchsde 2>/dev/null \
  || "$VENV/bin/python" -m pip install -q fonttools pillow datasets tensorboard bitsandbytes soundfile torchsde
command -v ffmpeg >/dev/null || { command -v apt-get >/dev/null && DEBIAN_FRONTEND=noninteractive ${SUDO:-} apt-get install -y -qq ffmpeg >/dev/null 2>&1; } || true
mkdir -p "$TOOLS/fonts"
G=https://raw.githubusercontent.com/google/fonts/main/ofl
get_font() {
  local name="$1"; shift
  [ -s "$TOOLS/fonts/$name" ] && return 0
  for u in "$@"; do
    if curl -sSfL "$u" -o "/tmp/$name" 2>/dev/null && \
       "$VENV/bin/python" -c "import sys; from PIL import ImageFont; ImageFont.truetype(sys.argv[1], 16)" "/tmp/$name" 2>/dev/null; then
      mv "/tmp/$name" "$TOOLS/fonts/$name"; echo "font: $name"; return 0
    fi
  done
  echo "font not downloaded: $name"
}
get_font NotoSans.ttf "$G/notosans/NotoSans%5Bwdth%2Cwght%5D.ttf" \
  "https://github.com/notofonts/notofonts.github.io/raw/main/fonts/NotoSans/hinted/ttf/NotoSans-Regular.ttf"
get_font NotoSansJP.ttf "$G/notosansjp/NotoSansJP%5Bwght%5D.ttf"
get_font NotoSansSC.ttf "$G/notosanssc/NotoSansSC%5Bwght%5D.ttf"
get_font PixelifySans.ttf "$G/pixelifysans/PixelifySans%5Bwght%5D.ttf"
get_font PressStart2P-Regular.ttf "$G/pressstart2p/PressStart2P-Regular.ttf"
if command -v supervisorctl >/dev/null && supervisorctl status modstudio >/dev/null 2>&1; then
  supervisorctl restart modstudio >/dev/null && echo "Restarted. The model reloads in a few minutes; the studio is back in seconds."
else
  bash "$APP/start.sh"
fi
echo "UPDATE COMPLETED ($(cat "$APP/VERSION")). GameMaker projects: click Prepare again so the Fonts tool can read the game's fonts."
