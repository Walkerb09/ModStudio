"""Runtime settings. Everything can be overridden with environment variables."""
import os
import secrets
from pathlib import Path

ROOT = Path(os.environ.get("MODSTUDIO_HOME", "/workspace/modstudio"))
PROJECTS = ROOT / "projects"
DATA = ROOT / "data"
TOOLS = Path(os.environ.get("MODSTUDIO_TOOLS", str(ROOT / "tools")))
for _p in (ROOT, PROJECTS, DATA):
    _p.mkdir(parents=True, exist_ok=True)

HOST = os.environ.get("MODSTUDIO_HOST", "0.0.0.0")
# Direct port (public, needs the studio key): for opening by IP:port and for Unity/XUnity live translation.
PORT = int(os.environ.get("MODSTUDIO_PORT", "7862"))
# Portal port (127.0.0.1 only, no key): Vast's Instance Portal proxies its "Mod Studio" button here after
# Vast's own login, so nothing outside the machine can reach it directly. 0 turns it off.
PORTAL_PORT = int(os.environ.get("MODSTUDIO_PORTAL_PORT", "17861"))

# OpenAI-compatible endpoint (vLLM by default, started by start.sh)
LLM_URL = os.environ.get("MODSTUDIO_LLM_URL", "http://127.0.0.1:8000/v1")
LLM_MODEL = os.environ.get("MODSTUDIO_LLM_MODEL", "modstudio")
LLM_KEY = os.environ.get("MODSTUDIO_LLM_KEY", "none")
LLM_TIMEOUT = float(os.environ.get("MODSTUDIO_LLM_TIMEOUT", "900"))
# Online brain (optional, per project): DeepSeek V4.1 Flash, abliterated (uncensored), through Refuseless.
# The key comes ONLY from the REFUSELESS_API_KEY environment variable (Vast account env var); it is sent only to
# REFUSELESS_URL and never written to a project, a backup or a log.
REFUSELESS_URL = os.environ.get("REFUSELESS_URL", "https://api.refuseless.com/v1")
REFUSELESS_API_KEY = os.environ.get("REFUSELESS_API_KEY", "")
# Venice (optional, per project): only its PRIVATE (zero-retention) UNCENSORED models are offered. Key only from the
# VENICE_API_KEY environment variable (Vast account), sent only to VENICE_URL.
VENICE_URL = os.environ.get("VENICE_URL", "https://api.venice.ai/api/v1")
VENICE_API_KEY = os.environ.get("VENICE_API_KEY", "")
TRANSLATE_BATCH = int(os.environ.get("MODSTUDIO_BATCH", "40"))
TRANSLATE_WORKERS = int(os.environ.get("MODSTUDIO_WORKERS", "6"))

# Image model for the Art tab (loaded lazily, only when first used)
ART_MODEL = os.environ.get("MODSTUDIO_ART_MODEL", "stabilityai/stable-diffusion-xl-base-1.0")
ART_PIXEL_LORA = os.environ.get("MODSTUDIO_PIXEL_LORA", "nerijs/pixel-art-xl")

# Hugging Face sync for large files and backups
HF_TOKEN = os.environ.get("HF_TOKEN", "")
if not HF_TOKEN:
    _tok = Path(os.environ.get("HF_HOME", "/workspace/.cache/huggingface")) / "token"
    HF_TOKEN = _tok.read_text().strip() if _tok.exists() else ""
# private dataset repo for big uploads, exports and backups (e.g. yourname/modstudio-backups)
HF_SYNC_REPO = os.environ.get("MODSTUDIO_BACKUP_REPO", "")

# Access key. Protects the UI and the XUnity endpoint when the port is exposed directly.
_key_file = ROOT / "key.txt"
STUDIO_KEY = os.environ.get("MODSTUDIO_KEY", "")
if STUDIO_KEY:
    _key_file.write_text(STUDIO_KEY)
else:
    if _key_file.exists():
        STUDIO_KEY = _key_file.read_text().strip()
    else:
        STUDIO_KEY = secrets.token_urlsafe(12)
        _key_file.write_text(STUDIO_KEY)
