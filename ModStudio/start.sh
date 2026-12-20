#!/usr/bin/env bash
# Starts the model server (vLLM) and Mod Studio, sized to the GPU.
#   bash start.sh               restart everything (via supervisor if registered, else in the background)
#   bash start.sh --foreground  run both and stay attached (what supervisor uses)
set -uo pipefail
export HOME="${HOME:-/root}"   # supervisor may start us without HOME; .NET lives under it
APP="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MS=${MODSTUDIO_DIR:-/workspace/modstudio}
VENV=$MS/venv
LOGS=$MS/logs; mkdir -p "$LOGS"
[ -f "$MS/install.env" ] && set -a && . "$MS/install.env" && set +a
[ -f "$MS/vast.env" ] && set -a && . "$MS/vast.env" && set +a          # saved by the provisioning script
if [ -f /etc/environment ]; then                     # Vast account/template env vars (keep our PATH)
  _P="$PATH"; set -a; . /etc/environment 2>/dev/null; set +a; PATH="$_P:${PATH:-}"
fi
MODEL="${MODSTUDIO_MODEL:-trohrbaugh/Qwen3.6-27B-heretic}"
# Instances made before V0.2.2 only expose 7861: keep the studio there (and no portal listener) so it stays reachable.
if [ -z "${MODSTUDIO_PORT:-}" ] && [ -z "${VAST_TCP_PORT_7862:-}" ] && [ -n "${VAST_TCP_PORT_7861:-}" ] \
   && ! grep -q "localhost:7861:17861" /etc/portal.yaml /etc/environment 2>/dev/null; then
  export MODSTUDIO_PORT=7861 MODSTUDIO_PORTAL_PORT=0
fi
export MODSTUDIO_HOME=$MS HF_HOME=/workspace/.cache/huggingface DOTNET_ROOT="$HOME/.dotnet"
export PATH="$HOME/.dotnet:$HOME/.dotnet/tools:$VENV/bin:$PATH" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
export MODSTUDIO_TOOLS=$MS/tools RENPY_SDK=$MS/tools/renpy-sdk MODSTUDIO_UTMT=$MS/tools/utmt/UndertaleModCli
[ -s "$HF_HOME/token" ] && [ -z "${HF_TOKEN:-}" ] && export HF_TOKEN="$(cat "$HF_HOME/token")"

if [ "${1:-}" != "--foreground" ]; then
  if command -v supervisorctl >/dev/null && supervisorctl status modstudio >/dev/null 2>&1; then
    supervisorctl restart modstudio && echo "Restarted (supervisor). Logs: $LOGS"
  else
    pkill -f "start.sh --foreground" 2>/dev/null; pkill -f "vllm serve" 2>/dev/null; pkill -f "studio.server" 2>/dev/null; sleep 2
    nohup bash "$APP/start.sh" --foreground > "$LOGS/start.log" 2>&1 &
    echo "Started in the background. Logs: $LOGS"
  fi
  echo "Studio key: $(cat "$MS/key.txt" 2>/dev/null || echo '(created on first start)')"
  exit 0
fi

VRAM_MB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
NGPU=$(nvidia-smi -L 2>/dev/null | wc -l)
case "$VRAM_MB" in ''|*[!0-9]*) echo "$(date -u '+%F %T') can't read the GPU (nvidia-smi failed); retrying in 30 s"; sleep 30; exit 1 ;; esac
EXTRA=()
if   [ "$VRAM_MB" -ge 80000 ]; then UTIL=0.72; CTX=131072                                   # 96 GB: BF16, long context
elif [ "$VRAM_MB" -ge 44000 ]; then UTIL=0.80; CTX=65536;  EXTRA+=(--quantization fp8)      # 48 GB: FP8 (0.74 left too little KV cache for 64K)
else UTIL=0.88; CTX=16384; EXTRA+=(--quantization fp8); export MODSTUDIO_NO_ART=1; fi
[ "$NGPU" -gt 1 ] && EXTRA+=(--tensor-parallel-size "$NGPU") && UTIL=0.80
UTIL="${MODSTUDIO_GPU_UTIL:-$UTIL}"; CTX="${MODSTUDIO_CTX:-$CTX}"; export MODSTUDIO_CTX="$CTX"

# stop any old model server, including vLLM's worker process (it holds the GPU memory), and wait until the GPU is
# really free; otherwise the new one finds no room and keeps failing
stop_vllm() {
  pkill -f "vllm serve" 2>/dev/null; pkill -f "VLLM::EngineCore" 2>/dev/null; pkill -f "vllm.entrypoints" 2>/dev/null
  for i in $(seq 1 45); do
    pgrep -f "vllm serve|VLLM::EngineCore|vllm.entrypoints" >/dev/null || break
    [ "$i" = 20 ] && { pkill -9 -f "vllm serve" 2>/dev/null; pkill -9 -f "VLLM::EngineCore" 2>/dev/null; pkill -9 -f "vllm.entrypoints" 2>/dev/null; }
    sleep 1
  done
}
wait_gpu_free() {   # until at least $1 MB are free (max 120 s), killing leftover vLLM workers on the way
  for i in $(seq 1 60); do
    FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | sort -n | head -1)
    case "$FREE" in ''|*[!0-9]*) return 0 ;; esac
    [ "$FREE" -ge "$1" ] && return 0
    [ "$i" = 1 ] && echo "$(date -u '+%F %T') waiting for GPU memory to be freed (${FREE} MB free, need $1 MB)"
    for pid in $(nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader 2>/dev/null | grep -i vllm | cut -d, -f1); do
      kill -9 "$pid" 2>/dev/null
    done
    sleep 2
  done
  echo "$(date -u '+%F %T') GPU still busy (${FREE} MB free); starting anyway. Check: nvidia-smi"
}
NEED_MB=$(awk -v t="$VRAM_MB" -v u="$UTIL" 'BEGIN{printf "%d", t*u}')
stop_vllm; pkill -f "studio.server" 2>/dev/null; sleep 1
# The studio stays up on its own; only the model server is restarted if it crashes, so uploads, imports and
# exports are never cut off by a model problem.
(
  n=0
  MM=(--limit-mm-per-prompt '{"image": 8}')   # several images per message (Build tab vision)
  # vLLM 0.2x + transformers 5.x: the multimodal processor cache makes Qwen3.x vision models crash at startup ("Found 1
  # <|image_pad|> tokens in the text but no images were passed"). Turning that cache off avoids it; images still work.
  MMC=(--mm-processor-cache-gb 0)
  # A pause flag left by training that a restart cut off would keep Qwen off forever: no trainer running = stale.
  trainer_alive() { pgrep -f "train_text_to_image_lora" >/dev/null 2>&1; }
  if [ -f "$MS/pause_vllm" ] && ! trainer_alive; then
    echo "$(date -u '+%F %T') removing a leftover training pause (no training is running)"; rm -f "$MS/pause_vllm"
  fi
  while true; do
    if [ -f "$MS/pause_vllm" ]; then           # style training needs the GPU: wait until it's done
      echo "$(date -u '+%F %T') Qwen paused for style training"
      idle=0
      while [ -f "$MS/pause_vllm" ]; do
        sleep 5
        if trainer_alive; then idle=0; else idle=$((idle + 5)); fi
        if [ "$idle" -ge 600 ]; then           # 10 min with no trainer: training died without cleaning up
          echo "$(date -u '+%F %T') no training running for 10 min; removing the pause"; rm -f "$MS/pause_vllm"
        fi
      done
      echo "$(date -u '+%F %T') training done, starting Qwen again"
      n=0
    fi
    n=$((n + 1))
    stop_vllm; wait_gpu_free "$NEED_MB"
    echo "$(date -u '+%F %T') vLLM start #$n: $MODEL (GPU ${VRAM_MB}MB x$NGPU, util $UTIL, ctx $CTX ${EXTRA[*]})"
    "$VENV/bin/vllm" serve "$MODEL" --served-model-name modstudio --host 127.0.0.1 --port 8000 \
      --gpu-memory-utilization "$UTIL" --max-model-len "$CTX" --enable-prefix-caching \
      --reasoning-parser qwen3 --max-num-seqs 32 "${MM[@]}" "${MMC[@]}" "${EXTRA[@]}" ${MODSTUDIO_VLLM_ARGS:-} < /dev/null >> "$LOGS/vllm.log" 2>&1
    rc=$?
    if [ ${#MMC[@]} -gt 0 ] && tail -n 80 "$LOGS/vllm.log" | grep -qiE "unrecognized arguments.*mm.processor.cache|no such option.*mm.processor.cache"; then
      MMC=(); echo "$(date -u '+%F %T') this vLLM has no --mm-processor-cache-gb; starting without it"
    fi
    # only a real "this option doesn't exist / bad value" error drops it: vLLM also prints its own settings
    # (including this option) into the log, and a normal stop (e.g. the training pause) must not drop it
    if [ ${#MM[@]} -gt 0 ] && tail -n 80 "$LOGS/vllm.log" | grep -qiE "(unrecognized arguments|no such option|invalid|error: argument).*limit.mm.per.prompt"; then
      MM=(); echo "$(date -u '+%F %T') this vLLM rejects --limit-mm-per-prompt; starting without it"
    fi
    echo "$(date -u '+%F %T') vLLM exited (code $rc); restarting in $((n < 6 ? 15 * n : 120)) s. See $LOGS/vllm.log"
    sleep $((n < 6 ? 15 * n : 120))
  done
) &
VLOOP=$!
trap 'kill $VLOOP 2>/dev/null; stop_vllm; pkill -f "studio.server" 2>/dev/null; rm -f "$MS/.studio_loop"; exit 0' TERM INT
cd "$APP"
echo "Mod Studio: Instance Portal button (portal port ${MODSTUDIO_PORTAL_PORT:-17861}) and direct port ${MODSTUDIO_PORT:-7862} (key in $MS/key.txt)"
# stdin from /dev/null: under supervisor stdin is a pipe that never closes, and tools the studio runs
# (UndertaleModTool, the Ren'Py SDK, dotnet) would wait on it forever.
# The studio restarts on its own if it exits (e.g. a patch: pkill -f studio.server); the model keeps running.
touch "$MS/.studio_loop"
k=0
while true; do
  PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True "$VENV/bin/python" -m studio.server < /dev/null >> "$LOGS/studio.log" 2>&1 &
  SPID=$!
  wait $SPID; rc=$?; k=$((k + 1))         # (a background child + wait lets a stop signal through right away)
  echo "$(date -u '+%F %T') studio exited (code $rc); restarting it (the model keeps running)" >> "$LOGS/studio.log"
  kill -0 $VLOOP 2>/dev/null || { echo "model loop gone; exiting so supervisor restarts everything"; exit 1; }
  sleep $((k < 5 ? 2 : 10))
done
