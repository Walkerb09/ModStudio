#!/bin/bash
# Mod Studio: Vast provisioning script (Vast runs it on the instance's first boot via PROVISIONING_SCRIPT).
# It holds nothing private: it fetches YOUR install bundle from YOUR private Hugging Face repo with YOUR token
# (both set in Vast, never in this file), checks its SHA-256, and starts the normal installer in the background.
# Needs (Vast account or template environment variables):
#   HF_TOKEN                 your Hugging Face token (Vast: Account > Environment Variables)
#   MODSTUDIO_HF_REPO        your private repo with the bundle, e.g.  yourname/modstudio-private
#   MODSTUDIO_BACKUP_REPO    optional, e.g. yourname/modstudio-backups: big uploads, exports and 30-minute project
#                            backups go there, and a fresh instance restores your projects' work from it
#                            (HF_TOKEN then needs write access)
#   MODSTUDIO_KEY            optional: the studio password (otherwise a random one is made: /workspace/modstudio/key.txt)
#   MODSTUDIO_INSTALL_FLAGS  optional, default "" (Qwen3.6 27B Heretic). --huihui for the Director's 27B Abliterated;
#                            --no-art, --no-renpy, --no-gamemaker, --no-unity to skip parts; --model REPO for any other
# It returns to Vast AT ONCE and does its work in the background: Vast holds its own apps (Jupyter, the Instance
# Portal) until provisioning ends, so a script that waits here locks you out.
# Ports (template Docker options: -p 7861:7861 -p 7862:7862):
#   PORTAL_CONFIG += |localhost:7861:17861:/:Mod Studio   a "Mod Studio" button in Vast's Instance Portal (Vast login, no key)
#   7862 direct (studio key): Unity/XUnity live translation from your PC, or opening by IP:port
# Log: /workspace/modstudio_provision.log, then the installer's own /workspace/modstudio_install.log
set -uo pipefail
# --- Ubuntu package servers: never let an outage there hold up the install (V0.9.98 / V0.24.5) ------------------
# archive.ubuntu.com / security.ubuntu.com sometimes fail (e.g. Cloudflare 521). Then: switch apt to the kernel.org
# mirror of the same packages; if that's down too, make apt give up fast so nothing waits on it.
apt_heal() {
  command -v apt-get >/dev/null || return 0
  local SUDO=""; [ "$(id -u)" = 0 ] || SUDO="sudo"
  printf 'Acquire::http::Timeout "20";\nAcquire::https::Timeout "20";\nAcquire::Retries "1";\n' \
    | $SUDO tee /etc/apt/apt.conf.d/99-studio-timeouts >/dev/null 2>&1 || true
  local CODENAME; CODENAME=$(. /etc/os-release 2>/dev/null; echo "${VERSION_CODENAME:-noble}")
  ok2() { curl -fsS -o /dev/null --max-time 15 "$1/dists/$CODENAME/InRelease" 2>/dev/null; }
  if ok2 http://archive.ubuntu.com/ubuntu; then echo "Ubuntu package server: OK"; return 0; fi
  local M=http://mirrors.edge.kernel.org/ubuntu
  if ok2 "$M"; then
    echo "Ubuntu package server is down; using the kernel.org mirror of the same packages ($M)"
    for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
      [ -f "$f" ] && grep -qE "(archive|security)\.ubuntu\.com" "$f" || continue
      $SUDO cp -n "$f" "$f.studio-orig" 2>/dev/null
      $SUDO sed -i -E "s#https?://(archive|security)\.ubuntu\.com/ubuntu/?#$M/#g" "$f"
    done
  else
    echo "Ubuntu package servers and the kernel.org mirror are both unreachable: skipping system packages (apt gives up fast)"
    printf 'Acquire::http::Timeout "5";\nAcquire::https::Timeout "5";\nAcquire::Retries "0";\n' \
      | $SUDO tee /etc/apt/apt.conf.d/99-studio-timeouts >/dev/null 2>&1 || true
  fi
}

modstudio_provision_main() {
mkdir -p /workspace
echo "== Mod Studio provisioning started $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
fail() { echo "MODSTUDIO_PROVISION_STOPPED: $*"; exit 1; }
[ -n "${MODSTUDIO_HF_REPO:-}" ] || fail "MODSTUDIO_HF_REPO is not set (add it to the template's environment variables)"
[ -n "${HF_TOKEN:-}" ] || fail "HF_TOKEN is not set (add it in Vast: Account > Environment Variables)"
FLAGS="${MODSTUDIO_INSTALL_FLAGS:-}"
apt_heal || true
PY=/venv/main/bin/python
# The PyTorch template may still be setting up its Python on first boot: wait for it (up to 10 minutes).
for _ in $(seq 1 60); do [ -x "$PY" ] && break; sleep 10; done
[ -x "$PY" ] || PY="$(command -v python3)" || fail "no Python found (use Vast's PyTorch template as the base)"
"$PY" -c "import huggingface_hub" 2>/dev/null || "$PY" -m pip install -q "huggingface_hub>=0.35" \
  || "$PY" -m pip install -q --break-system-packages "huggingface_hub>=0.35" || fail "could not install huggingface_hub"
mkdir -p /workspace/.cache/huggingface
(umask 077; printf '%s' "$HF_TOKEN" > /workspace/.cache/huggingface/token)
DL=/workspace/ModStudioProvision; mkdir -p "$DL"
ZIP=$(HF_HOME=/workspace/.cache/huggingface DL="$DL" "$PY" - <<'PY'
import hashlib, json, os, sys
from huggingface_hub import hf_hub_download
repo, dl = os.environ['MODSTUDIO_HF_REPO'], os.environ['DL']
try:
    meta = json.load(open(hf_hub_download(repo, 'latest.json', local_dir=dl)))
    name, want = meta['file'], meta['sha256'].lower()
    if '/' in name or not name.startswith('ModStudio_FreshVast_FullInstall_') or not name.endswith('.zip'):
        raise ValueError('latest.json names an unexpected file: ' + repr(name))
    path = hf_hub_download(repo, name, local_dir=dl)
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''): h.update(block)
    if h.hexdigest() != want: raise ValueError('SHA-256 mismatch for ' + name)
except Exception as e:
    print('DOWNLOAD_FAILED', type(e).__name__, str(e)[:300], file=sys.stderr); sys.exit(1)
print(path)
PY
) || fail "could not fetch the bundle from $MODSTUDIO_HF_REPO (is the token allowed to read it?)"
echo "Bundle verified: $(basename "$ZIP")"
T=/workspace/ModStudioFullInstall
rm -rf "$T.new" && "$PY" -c "import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$ZIP" "$T.new" \
  || fail "could not unpack the bundle"
rm -rf "$T" && mv "$T.new" "$T"
# Keep the Vast variables for the studio itself (supervisor starts it without the template's environment).
mkdir -p /workspace/modstudio
{
  [ -n "${MODSTUDIO_BACKUP_REPO:-}" ] && echo "MODSTUDIO_BACKUP_REPO=$MODSTUDIO_BACKUP_REPO"
  [ -n "${MODSTUDIO_KEY:-}" ] && echo "MODSTUDIO_KEY=$MODSTUDIO_KEY"
  [ -n "${MODSTUDIO_PORT:-}" ] && echo "MODSTUDIO_PORT=$MODSTUDIO_PORT"
  [ -n "${MODSTUDIO_PORTAL_PORT:-}" ] && echo "MODSTUDIO_PORTAL_PORT=$MODSTUDIO_PORTAL_PORT"
  [ -n "${REFUSELESS_API_KEY:-}" ] && echo "REFUSELESS_API_KEY=$REFUSELESS_API_KEY"   # optional: DeepSeek online
  [ -n "${VENICE_API_KEY:-}" ] && echo "VENICE_API_KEY=$VENICE_API_KEY"               # optional: Venice online
  [ -n "${BRAVE_API_KEY:-}" ] && echo "BRAVE_API_KEY=$BRAVE_API_KEY"                 # optional: Brave web search
  [ -n "${MODSTUDIO_GPU_UTIL:-}" ] && echo "MODSTUDIO_GPU_UTIL=$MODSTUDIO_GPU_UTIL"     # optional: vLLM's GPU share
  [ -n "${MODSTUDIO_CTX:-}" ] && echo "MODSTUDIO_CTX=$MODSTUDIO_CTX"                   # optional: vLLM's context
  true
} > /workspace/modstudio/vast.env
chmod 600 /workspace/modstudio/vast.env
[ -n "${MODSTUDIO_BACKUP_REPO:-}" ] && echo "Backups set to $MODSTUDIO_BACKUP_REPO (projects' work comes back once the studio runs)"
echo "Starting the installer: install.sh $FLAGS"
# shellcheck disable=SC2086
HF_TOKEN="$HF_TOKEN" bash "$T/install.sh" $FLAGS </dev/null || fail "install.sh did not start"
echo "== Provisioning handed over to the installer. Watch: tail -f /workspace/modstudio_install.log"
echo "   When it says FULL INSTALL COMPLETED, the studio starts by itself. Check: python3 $T/check_ready.py"
}
# 🩺 GPU check BEFORE anything downloads (about 20 s, in the foreground so Vast's own log shows it too).
# A held-back GPU (clock far below its max under load), a card that claims full power while staying cool, or no working
# CUDA = a bad host: provisioning stops before the big downloads. Force it on anyway: MODSTUDIO_SKIP_GPU_CHECK=1.
modstudio_gpu_precheck() {
  if [ "${MODSTUDIO_SKIP_GPU_CHECK:-}" = "1" ]; then echo "🩺 GPU check skipped (MODSTUDIO_SKIP_GPU_CHECK=1)"; return 0; fi
  local PYC=/venv/main/bin/python
  for _ in $(seq 1 30); do [ -x "$PYC" ] && break; sleep 2; done
  [ -x "$PYC" ] || PYC=python3
  timeout 150 "$PYC" - <<'PY'
import re, statistics, subprocess, sys, threading, time
HELD_BACK, COOL_C = 0.50, 55
FIELDS = ['clocks.sm', 'clocks.max.sm', 'power.draw', 'power.limit', 'temperature.gpu', 'utilization.gpu', 'name', 'memory.total']
def num(x):
    m = re.search(r'[-+]?\d+(\.\d+)?', str(x)); return float(m.group()) if m else None
def snap():
    fields = list(FIELDS)
    for _ in range(len(FIELDS)):
        try: r = subprocess.run(['nvidia-smi', '--query-gpu=' + ','.join(fields), '--format=csv,noheader,nounits', '-i', '0'], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired): return None
        if r.returncode == 0 and r.stdout.strip():
            d = dict(zip(fields, [v.strip() for v in r.stdout.strip().splitlines()[0].split(',')]))
            return {k: (d[k] if k == 'name' else num(d[k])) for k in d}
        m = re.search(r'"([a-z_.]+)" is not a valid field', r.stdout + r.stderr)
        drop = m.group(1) if m and m.group(1) in fields else next((f for f in ('power.limit', 'clocks.max.sm', 'utilization.gpu', 'temperature.gpu', 'power.draw', 'memory.total') if f in fields), None)
        if not drop: return None
        fields.remove(drop)
    return None
res = {}
def load(seconds, stop):
    try: import torch
    except Exception as e: res['note'] = 'torch not ready yet (' + type(e).__name__ + '): clock read without a load'; return
    try:
        if not torch.cuda.is_available(): res['bad'] = 'CUDA is not usable on this machine (PyTorch sees no GPU: driver / CUDA mismatch)'; return
        a = torch.randn(8192, 8192, device='cuda', dtype=torch.bfloat16); b = torch.randn_like(a)
        t_end = time.time() + seconds; n = 0; torch.cuda.synchronize(); t0 = time.time()
        while time.time() < t_end and not stop.is_set():
            for _ in range(8): a @ b
            torch.cuda.synchronize(); n += 8
        res['tflops'] = round(n * 2 * 8192 ** 3 / max(time.time() - t0, 1e-6) / 1e12, 1)
    except Exception as e: res['bad'] = 'the GPU fails a basic CUDA job (' + type(e).__name__ + ': ' + str(e)[:100] + ')'
s0 = snap()
if s0 is None: print('🩺 GPU check: nvidia-smi not found, GPU not checked'); sys.exit(0)
stop = threading.Event(); th = threading.Thread(target=load, args=(10, stop), daemon=True); th.start(); time.sleep(2.5)
samples = []
for _ in range(7):
    s = snap()
    if s: samples.append(s)
    time.sleep(1.0)
stop.set(); th.join(timeout=60)
name = s0.get('name') or 'GPU'
if res.get('bad'):
    print('=' * 78); print(f'BAD HOST: {res["bad"]}.'); print('Destroy this instance and rent another (nothing was downloaded).'); print('=' * 78); sys.exit(3)
mem = s0.get('memory.total')
if mem and mem < 40000:
    print(f'🩺 Note: the {name} has {mem / 1024:.0f} GB. The default 27B model needs a 48 GB card or bigger; set --model in MODSTUDIO_INSTALL_FLAGS for a smaller one.')
busy = [s for s in samples if (s.get('utilization.gpu') or 0) >= 80] or samples
med = lambda k: statistics.median([s[k] for s in busy if s.get(k) is not None]) if any(s.get(k) is not None for s in busy) else None
clk, mx, pw, lim, temp = med('clocks.sm'), s0.get('clocks.max.sm'), med('power.draw'), s0.get('power.limit'), med('temperature.gpu')
tf = f", {res['tflops']} TFLOPS bf16" if res.get('tflops') else ''
if clk and mx and clk < HELD_BACK * mx:
    why = ''
    if pw and lim and pw >= 0.95 * lim and temp is not None and temp < COOL_C:
        why = f' It reports {pw:.0f} W (its limit) yet stays at {temp:.0f} °C, so its power reading or power delivery is off.'
    elif temp is not None and temp >= 85: why = f' It is at {temp:.0f} °C: the host cools it badly.'
    print('=' * 78)
    print(f'BAD HOST: the {name} is held back: {clk:.0f} MHz under load of a possible {mx:.0f} MHz (about {100 * clk / mx:.0f}%){tf}.')
    print(f'The model would answer roughly {mx / max(clk, 1):.1f}x slower than it should.{why}')
    print('Destroy this instance, note the machine ID, report it to Vast, and rent another (nothing was downloaded).')
    print('To install here anyway: MODSTUDIO_SKIP_GPU_CHECK=1 in the template, or run the provisioning script again with it.')
    print('=' * 78); sys.exit(3)
state = f'{clk:.0f} of {mx:.0f} MHz under load ({100 * clk / mx:.0f}%)' if clk and mx else 'clock not readable'
print(f'🩺 GPU check: {name} looks healthy: {state}{tf}' + (f', {temp:.0f} °C' if temp is not None else '') + (f'. ({res["note"]})' if res.get('note') else '.'))
PY
}
mkdir -p /workspace
modstudio_gpu_precheck 2>&1 | tee -a /workspace/modstudio_provision.log
if [ "${PIPESTATUS[0]}" = "3" ]; then echo "MODSTUDIO_PROVISION_STOPPED: bad host (see above)" | tee -a /workspace/modstudio_provision.log; exit 0; fi
if [ "${MODSTUDIO_PROVISION_FOREGROUND:-}" = "1" ]; then modstudio_provision_main >>/workspace/modstudio_provision.log 2>&1; exit $?; fi
# Detach: a new session, so it keeps running after Vast's provisioning step ends and nothing waits on it.
setsid bash -c "$(declare -f apt_heal modstudio_provision_main); modstudio_provision_main" </dev/null >>/workspace/modstudio_provision.log 2>&1 &
echo "Mod Studio provisioning continues in the background (PID $!). Watch it: tail -f /workspace/modstudio_provision.log"
exit 0
