#!/usr/bin/env bash
# One command for a fresh Vast instance:   bash install.sh            (options: see install_core.sh --help)
# Runs in the background (safe if your terminal disconnects), logs to /workspace/modstudio_install.log,
# and can simply be run again: finished steps and downloads are kept, partial downloads resume.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; SELF="$HERE/$(basename "$0")"     # absolute: works from any folder
cd "$HERE"
LOG=/workspace/modstudio_install.log
mkdir -p /workspace
# Hugging Face token: saved where every download (HF_HOME=/workspace/.cache/huggingface) looks for it, so the
# background run always has it. From HF_TOKEN if set (Vast account env), else asked here (hidden). Never printed or logged.
TOKF=/workspace/.cache/huggingface/token
if [ "${1:-}" != "--foreground" ]; then
  if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then exec bash "$HERE/install_core.sh" --help; fi
  if [ -n "${HF_TOKEN:-}" ]; then mkdir -p "$(dirname "$TOKF")"; (umask 077; printf '%s' "$HF_TOKEN" > "$TOKF")
  elif [ ! -s "$TOKF" ] && [ -t 0 ]; then
    read -rsp "HuggingFace token (paste it, then Enter; just Enter to skip): " T || T=""; echo
    if [ -n "$T" ]; then mkdir -p "$(dirname "$TOKF")"; (umask 077; printf '%s' "$T" > "$TOKF"); echo "Token saved for the downloads."; fi
  fi
  if pgrep -f "ModStudioFullInstall_RUNNING" >/dev/null 2>&1; then
    echo "An install is already running: tail -f $LOG"
    echo "(To restart it, e.g. with a new token: pkill -f ModStudioFullInstall_RUNNING   then run this again.)"; exit 0; fi
  nohup bash "$SELF" --foreground "${@}" > "$LOG" 2>&1 &
  echo "Installing in the background. Watch it with:  tail -f $LOG"
  echo "First install downloads ~65 GB of models. When it says FULL INSTALL COMPLETED, check it with:"
  echo "  python3 $HERE/check_ready.py"
  exit 0
fi
shift || true
export ModStudioFullInstall_RUNNING=1
exec -a ModStudioFullInstall_RUNNING bash "$HERE/install_core.sh" "$@"
