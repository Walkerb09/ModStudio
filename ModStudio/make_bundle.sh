#!/usr/bin/env bash
# Builds ModStudio_FreshVast_FullInstall_V<version>.zip next to this folder (for upload_to_hf.py).
#   bash make_bundle.sh            uses the VERSION file (0.2.0 -> V020)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
V="$(tr -d ' \n' < "$HERE/VERSION")"; TAG="V${V//./}"
OUT="$(dirname "$HERE")/ModStudio_FreshVast_FullInstall_${TAG}.zip"
rm -f "$OUT"
(cd "$HERE" && find . -name __pycache__ -prune -exec rm -rf {} + && \
  python3 - "$OUT" <<'PY'
import os, sys, zipfile
out = sys.argv[1]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, dirs, files in os.walk("."):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            p = os.path.join(root, f)
            info = zipfile.ZipInfo.from_file(p, p[2:])
            if f.endswith(".sh") or f.endswith(".py"):
                info.external_attr = 0o755 << 16
            with open(p, "rb") as fh:
                z.writestr(info, fh.read(), zipfile.ZIP_DEFLATED)
print(out)
PY
)
