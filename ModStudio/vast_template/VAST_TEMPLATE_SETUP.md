# Mod Studio on Vast with one click: your own template

After this one-time setup, a new instance installs the whole Mod Studio by itself on first boot:
rent from your template → wait → click **Mod Studio** in Vast's Instance Portal. It also starts by itself on every later boot.

## One-time setup (about 15 minutes, plus one upload)

**1. Put the install bundle in a PRIVATE Hugging Face repo.** On any machine with Python and your token saved
(`hf auth login`, or a running Vast instance), upload the bundle:

    python3 ModStudioFullInstall/vast_template/upload_to_hf.py YOURNAME/modstudio-private ModStudio_FreshVast_FullInstall_V061.zip

- It creates `YOURNAME/modstudio-private` as **private** if it doesn't exist, and refuses to upload if that repo is public.
- Your token needs **write** access for this step (huggingface.co > Settings > Access Tokens). Instances only need read,
  unless you use backups (`MODSTUDIO_BACKUP_REPO`, which uploads, so it needs write).
- It also writes `latest.json` (the file name and SHA-256), which is how new instances know which bundle to install.

**2. Put the provisioning script somewhere public.** `modstudio_provision.sh` holds nothing private (no token, no repo name).
Easiest: gist.github.com → paste the file → name it `modstudio_provision.sh` → **Create secret gist** → click **Raw** and
copy that URL. (A "secret" gist is unlisted but readable by link, which is what Vast needs.)

**3. Add your token to Vast once.** If you did this for the Director, it's already there. Otherwise cloud.vast.ai →
**Account** → **Environment Variables**: add `HF_TOKEN` with your token. Optional: add `REFUSELESS_API_KEY` (Refuseless) and/or
`VENICE_API_KEY` (Venice) to let projects use an uncensored online model instead of the local Qwen (Project tab →
Brain). Optional: add `BRAVE_API_KEY` (Brave Search API) so Qwen's web research uses Brave instead of
DuckDuckGo, which sometimes blocks searches from cloud servers. Like `HF_TOKEN`, it lives only
in your Vast account, never in the template or a repo.

**4. Make the template.** Vast → **Templates** → find the **PyTorch** template (`vastai/pytorch`) → **Edit** (this saves a
copy as your own) and set:

| Setting | Value |
|---|---|
| Docker options / ports | add `-p 7861:7861 -p 7862:7862` at the end (keep everything already there) |
| `PORTAL_CONFIG` | keep its value and add `\|localhost:7861:17861:/:Mod Studio` to the end (this makes the portal button) |
| `PROVISIONING_SCRIPT` | the gist's Raw URL from step 2 |
| `MODSTUDIO_HF_REPO` | `YOURNAME/modstudio-private` |
| `MODSTUDIO_BACKUP_REPO` | recommended: `YOURNAME/modstudio-backups` (private dataset, made automatically). Big game uploads, finished exports, 30-minute project backups and Qwen's memory (your habits + training data) go there, and a fresh instance restores your projects' work and the memory from it. `HF_TOKEN` then needs **write** access |
| `MODSTUDIO_KEY` | recommended: the studio password (otherwise a new random one each instance, in `/workspace/modstudio/key.txt`) |
| `MODSTUDIO_INSTALL_FLAGS` | empty = Qwen3.6 27B Heretic. `--huihui` = huihui's Qwen3.6 27B Abliterated (the one the Director uses). Add `--no-art`, `--no-renpy`, `--no-gamemaker`, `--no-unity` to skip parts; `--model REPO` for any other model |
| Launch mode | keep the template's Jupyter + SSH (you use the Jupyter terminal) |
| Disk | **300 GB** (model ~56 GB + SDXL ~7 GB + tools ~3 GB + the Animate tab's video model ~75 GB + your games and exports; 200 GB is enough without animation) |

Name it e.g. "Mod Studio", and save.

**The two ports:** 7861 is the **Mod Studio button** in Vast's Instance Portal. Vast's login protects it, so the studio
doesn't ask for its own key there. 7862 is the **direct port**, which needs `MODSTUDIO_KEY`. Use it for Unity live
translation from your PC (XUnity can't log in through the portal), or to open the studio by IP and port.

Example `PORTAL_CONFIG` after the change (yours may list other apps; keep them):

    localhost:1111:11111:/:Instance Portal|localhost:8080:18080:/:Jupyter|localhost:7861:17861:/:Mod Studio

## Every time

1. Rent an RTX PRO 6000 (96 GB) from **your** template. A 48 GB card (A6000, L40S, RTX 6000 Ada) also works
   (FP8 model, shorter context).
2. Watch it: `tail -f /workspace/modstudio_provision.log` then `tail -f /workspace/modstudio_install.log`.
   The first boot downloads ~65 GB, so it takes a while (depends on the host's connection).
3. When it says `FULL INSTALL COMPLETED`, the studio starts by itself. Give the model 3–5 minutes to load, then:
   `python3 /workspace/modstudio/app/check_ready.py`
4. Instance card → **Open** (the Instance Portal) → **Mod Studio**. No key needed there.
   Direct address instead: instance card → **IP & port info** → the line for `7862/tcp`
   (e.g. `203.0.113.5:41234 -> 7862/tcp`) → open `http://203.0.113.5:41234` and enter your `MODSTUDIO_KEY`.

## New Mod Studio versions

Build the new bundle and upload it with step 1 again. Instances started after that get it. On an instance that is
already running: `cd /workspace && unzip -o ModStudio_FreshVast_FullInstall_V0xx.zip -d ModStudioFullInstall && bash ModStudioFullInstall/install.sh`
(finished downloads are kept; the previous app is moved to `/workspace/modstudio/backups/`).

## Everyday commands (Jupyter terminal)

    python3 /workspace/modstudio/app/check_ready.py     # what's ready, what isn't
    bash /workspace/modstudio/app/start.sh               # restart the model + studio
    supervisorctl status modstudio                       # is it running
    tail -f /workspace/modstudio/logs/vllm.log           # model server
    tail -f /workspace/modstudio/logs/studio.log         # studio

## If something stops

- `modstudio_provision.log` ends with `MODSTUDIO_PROVISION_STOPPED:` and the reason (no token, repo not readable, SHA
  mismatch, bad host). Fix it, then run it by hand: `MODSTUDIO_PROVISION_FOREGROUND=1 bash /path/to/modstudio_provision.sh`
  (that needs `MODSTUDIO_HF_REPO` and `HF_TOKEN` set in the terminal), or just `bash /workspace/ModStudioFullInstall/install.sh`.
- `BAD HOST` in the GPU check: the card is held back or CUDA is broken. Destroy the instance and rent another; nothing
  big was downloaded. `MODSTUDIO_SKIP_GPU_CHECK=1` forces the install anyway.
- `modstudio_install.log` ends with `INSTALL_STOPPED:` and the reason. The installer can always be run again: finished
  downloads and tools are kept.
- Optional parts (GameMaker, Unity decompiler, Ren'Py SDK, art) only warn when they fail; `check_ready.py` lists them.
