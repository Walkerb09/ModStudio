#!/usr/bin/env bash
# Build ModStudio_Patch_V<version>.zip next to this folder: the studio code + tools + patch.sh (small; applied
# over an existing install with: unzip -o ModStudio_Patch_V0xx.zip -d ms_patch && bash ms_patch/patch.sh).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
V="$(tr -d ' \n' < "$HERE/VERSION")"; TAG="V${V//./}"
OUT="$(dirname "$HERE")/ModStudio_Patch_${TAG}.zip"
rm -f "$OUT"
(cd "$HERE" && python3 - "$OUT" <<'PY'
import os, sys, zipfile
out = sys.argv[1]
keep = ["studio", "tools", "VERSION", "patch.sh", "update.sh", "start.sh", "check_ready.py", "README.md", "install_testing.sh",
        "install_core.sh", "install.sh"]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for top in keep:
        paths = [top] if os.path.isfile(top) else [os.path.join(r, f) for r, ds, fs in os.walk(top)
                                                    for f in fs if "__pycache__" not in r and not f.endswith(".pyc")]
        for p in paths:
            info = zipfile.ZipInfo.from_file(p, p)
            if p.endswith((".sh", ".py")):
                info.external_attr = 0o755 << 16
            with open(p, "rb") as fh:
                z.writestr(info, fh.read(), zipfile.ZIP_DEFLATED)
print(out)
PY
)
