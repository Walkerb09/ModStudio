#!/usr/bin/env bash
# Mod Studio: tools for "Test in the cloud" (run the game's Windows .exe under Wine on a virtual screen).
# Run once on an instance:   bash /workspace/modstudio/app/install_testing.sh      (about 1-2 GB, a few minutes)
set -uo pipefail
SUDO=""; [ "$(id -u)" != 0 ] && command -v sudo >/dev/null && SUDO=sudo
export DEBIAN_FRONTEND=noninteractive
echo "== Installing Wine + virtual screen for cloud testing"
$SUDO dpkg --add-architecture i386 2>/dev/null || true
$SUDO apt-get update -qq || { echo "apt-get update failed"; exit 1; }
# 64-bit and 32-bit Wine (older GameMaker games are 32-bit), software OpenGL for both, a virtual X screen,
# key presses (xdotool) and a screenshot fallback (imagemagick)
$SUDO apt-get install -y -qq --no-install-recommends wine wine64 wine32:i386 fonts-wine \
  libgl1-mesa-dri libgl1-mesa-dri:i386 libglx-mesa0 libglx-mesa0:i386 \
  xvfb xdotool x11-utils mesa-utils imagemagick cabextract >/dev/null \
  || $SUDO apt-get install -y -qq --no-install-recommends wine wine64 xvfb xdotool libgl1-mesa-dri imagemagick >/dev/null \
  || { echo "!! couldn't install Wine; see the apt output above"; exit 1; }
# Vulkan (software "lavapipe" + the loader, both arches) so games can draw through DXVK when Wine's OpenGL path shows
# black screens (GameMaker games use Direct3D 11)
$SUDO apt-get install -y -qq --no-install-recommends libvulkan1 libvulkan1:i386 mesa-vulkan-drivers \
  mesa-vulkan-drivers:i386 vulkan-tools >/dev/null \
  || $SUDO apt-get install -y -qq --no-install-recommends libvulkan1 mesa-vulkan-drivers vulkan-tools >/dev/null \
  || echo "!! couldn't install Vulkan; tests will only use Wine's OpenGL renderer"
# DXVK: Direct3D 9/10/11 -> Vulkan (1.10.3 only needs Vulkan 1.1, which the software driver has)
MSD="${MODSTUDIO_HOME:-/workspace/modstudio}"; DX="$MSD/dxvk"
if [ ! -f "$DX/x64/d3d11.dll" ]; then
  echo "== Getting DXVK"
  T=$(mktemp -d)
  if curl -fsSL -o "$T/dxvk.tar.gz" https://github.com/doitsujin/dxvk/releases/download/v1.10.3/dxvk-1.10.3.tar.gz \
     && tar -xzf "$T/dxvk.tar.gz" -C "$T"; then
    mkdir -p "$DX" && cp -r "$T"/dxvk-1.10.3/x64 "$T"/dxvk-1.10.3/x32 "$DX"/ && echo "DXVK ok"
  else
    $SUDO apt-get install -y -qq dxvk dxvk-wine64 >/dev/null 2>&1 && echo "DXVK from apt" \
      || echo "!! couldn't get DXVK; tests will try Wine's own renderers"
  fi
  rm -rf "$T"
fi
command -v wine >/dev/null && wine --version
command -v Xvfb >/dev/null && echo "Xvfb ok"
# self-check: the virtual screen must offer OpenGL (Wine draws Direct3D games through it)
if command -v glxinfo >/dev/null; then
  Xvfb :79 -screen 0 1280x720x24 +extension GLX +render -noreset -nolisten tcp >/dev/null 2>&1 & XP=$!; sleep 2
  DISPLAY=:79 LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe glxinfo -B 2>&1 | grep -E "OpenGL (renderer|version)" \
    || echo "!! no OpenGL on the virtual screen: games may show black screens in tests"
  kill $XP 2>/dev/null
fi
if command -v vulkaninfo >/dev/null; then
  LP=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json 2>/dev/null | tr '\n' ':')
  VK_ICD_FILENAMES="$LP" vulkaninfo --summary 2>/dev/null | grep -m1 -E "deviceName" || echo "!! software Vulkan not working"
fi
# RPG Maker MV/MZ: the game's web build in headless Chromium (Playwright), in the studio's Python
VENV="$MSD/venv"
if [ -x "$VENV/bin/python" ]; then
  if ! "$VENV/bin/python" -c "import playwright" 2>/dev/null; then
    echo "== Installing the headless browser for RPG Maker tests"
    export PATH="$HOME/.local/bin:${HOME:-/root}/.local/bin:$PATH"
    uv pip install --python "$VENV/bin/python" -q playwright 2>/dev/null || "$VENV/bin/python" -m pip install -q playwright
  fi
  "$VENV/bin/python" -m playwright install --with-deps chromium >/dev/null 2>&1 \
    || "$VENV/bin/python" -m playwright install chromium >/dev/null 2>&1 \
    || echo "!! couldn't install Chromium for RPG Maker tests"
  "$VENV/bin/python" -c "import playwright; print('browser for RPG Maker tests: ok')" 2>/dev/null
fi
# Pixel Game Maker MV: the open-source Linux player with the decoder for encrypted games (nosini/PGMMV-decrypt,
# MIT; built on Gotcha Gotcha Games' open-source player). Without it, tests run the game's player.exe under Wine.
PG="$MSD/tools/pgmmv-player"
if [ ! -x "$PG/bin/pgmmv-player" ]; then
  echo "== Getting the Pixel Game Maker MV Linux player"
  $SUDO apt-get install -y -qq --no-install-recommends libgtk-3-0 libcurl4 libsqlite3-0 libglu1-mesa libxrandr2 \
    libxinerama1 libxcursor1 libxi6 libfontconfig1 libopenal1 >/dev/null 2>&1 || true
  T=$(mktemp -d)
  URL=$(curl -fsSL https://api.github.com/repos/nosini/PGMMV-decrypt/releases/latest 2>/dev/null \
        | grep -oE '"browser_download_url": *"[^"]*x86_64\.tar\.gz"' | head -1 | sed -E 's/.*"(https[^"]+)"/\1/')
  if [ -n "$URL" ] && curl -fsSL -o "$T/p.tar.gz" "$URL" && tar -xzf "$T/p.tar.gz" -C "$T"; then
    D=$(dirname "$(find "$T" -path '*/bin/pgmmv-player' | head -1)")
    if [ -n "$D" ] && [ "$D" != "." ]; then
      rm -rf "$PG" && mkdir -p "$(dirname "$PG")" && cp -r "$(dirname "$D")" "$PG" && chmod +x "$PG/bin/"* \
        && echo "Pixel Game Maker MV Linux player ok"
    else
      echo "!! the Pixel Game Maker MV player download didn't have bin/pgmmv-player (tests will use Wine)"
    fi
  else
    echo "!! couldn't download the Pixel Game Maker MV Linux player (tests will use Wine)"
  fi
  rm -rf "$T"
fi
echo "== Cloud testing tools installed. The first test also sets up Wine itself (about a minute)."
