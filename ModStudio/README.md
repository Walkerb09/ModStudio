# Mod Studio

A self-hosted game translation and modding studio for a Vast.ai GPU box. Upload a game zip, let it
detect the engine and analyze it, then translate, rewrite, code, write new content and make art with a
local uncensored model, and download the complete modded game as one zip.

- **Model:** `trohrbaugh/Qwen3.6-27B-heretic` (Qwen3.6 27B, decensored with Heretic, tuned toward
  agentic coding). Change it with `MODSTUDIO_MODEL`, e.g. `huihui-ai/Huihui-Qwen3.6-27B-abliterated`.
- **Art:** pick per project in the Art tab: SDXL base + `nerijs/pixel-art-xl` LoRA (general / pixel art), or
  NoobAI-XL 1.1 Epsilon (anime, the default anime model; tag-style prompts, the model card's settings applied
  automatically), or Animagine XL 4.0. Qwen checks every image against the request and the characters' game art
  and retries with fixes.
- **Online brain (optional, per project):** DeepSeek V4.1 Flash **abliterated** (uncensored) through Refuseless
  (`https://api.refuseless.com/v1`, 1M-token context, reads pictures). Project tab → *Brain*. Only the abliterated
  models are offered; the key comes only from the `REFUSELESS_API_KEY` environment variable (Vast account), is sent
  only to Refuseless, and is never saved in a project, backup or log. A DeepSeek project sends its prompts, code and
  pictures to refuseless.com. Thinking mode maps to `reasoning_effort` high/off. DeepSeek replies don't use the GPU,
  so the Animate queue doesn't wait for them.
  **Venice** (`https://api.venice.ai/api/v1`, key in `VENICE_API_KEY`) is offered the same way, with only its models
  marked both *Private* (zero data retention) and uncensored: DeepSeek V4.1 Flash uncensored (default, reads
  pictures), DeepSeek V4.1 Flash 1017 uncensored, Qwen 3.8 27B, GLM 5.3 Flash uncensored. Its *Anonymized* models
  (the provider sees and may keep the prompt) and E2EE models are left out. Venice's own system prompt and web
  search are switched off, so Qwen's instructions and Mod Studio's research tools stay in charge.
  Online brains are left to do their thing (1M-token context, no GPU to share): up to 120 tool rounds per chat
  turn instead of 14 (80 per plan step instead of 8) as a runaway guard only, up to 40 tool calls per reply, 32k
  tokens of room per reply (continued up to 8 times in a new message when that's not enough), 10 minutes of quiet
  thinking allowed, a loop guard that ignores long lists of searches, and ~200k tokens of the turn kept instead of ~36k, so what they already read isn't trimmed away and looked up again (each
  round resends that history, which is what it costs). Every brain also has `<<<MODMAP>>>`: everything the mod has
  changed so far (files, sizes, dates, the request that made each, which ones you edited since, the plan) in one
  call. When a turn still hits its limit, *Keep going* carries on from where it stopped.
  **Qwen learns from them:** after an online brain changes code, it writes down its *method* (how it found the
  hook, the pattern and why, a pitfall it avoided) as 0 to 3 lessons with a short generic example, in the building
  library (Memory tab, marked "from DeepSeek/Venice"). Qwen only sees a method once it's proven: a cloud test passes
  or you click "This version works", and you didn't rewrite the files it came from (then it's held back). The
  library goes to your backup repo with the rest of the memory, so every new instance has it.
- **Animate:** Wan 2.2 Image-to-Video A14B (first + last frame) with the lightx2v Lightning LoRA (4 steps). ~75 GB
  on disk, downloaded from the Animate tab when you first want it.
- **Sound:** Stable Audio Open 1.0 for sound effects and ambience loops (gated on Hugging Face: accept the license
  once at https://huggingface.co/stabilityai/stable-audio-open-1.0).
- **Serving:** vLLM (OpenAI-compatible, on 127.0.0.1:8000). The studio itself only needs Python's standard library.

## Recommended GPU

| GPU | What you get |
|---|---|
| **RTX PRO 6000 96 GB (recommended)** | Full BF16 model, 128k context, art model loaded at the same time |
| 48 GB (A6000 / L40S / RTX 6000 Ada) | FP8 model, 64k context, art fits alongside |
| 24 GB | Not enough for the 27B; set `MODSTUDIO_MODEL` to a smaller model |

Disk: **200 GB** (model ~56 GB, SDXL ~7 GB, tools ~2 GB, plus your games and exports ×2); **300 GB** with the
Animate tab's video model (~75 GB).
`start.sh` reads the GPU memory and picks precision/context automatically.

## Install

**One click (recommended):** set up your own Vast template once, following
**`vast_template/VAST_TEMPLATE_SETUP.md`**. Every new instance then installs and starts Mod Studio by itself.

**By hand on a running instance:** upload this zip to `/workspace`, then in the Jupyter terminal:

    cd /workspace && unzip -o ModStudio_FreshVast_FullInstall_V061.zip -d ModStudioFullInstall && bash ModStudioFullInstall/install.sh

- It asks for your **Hugging Face token** (hidden; Enter alone skips it) unless `HF_TOKEN` is already set, and saves it in
  `/workspace/.cache/huggingface/token` (the same place the Director uses, so the token and any shared model downloads are reused).
- It runs **in the background**, so it's safe if your terminal disconnects: `tail -f /workspace/modstudio_install.log`.
- When it prints `FULL INSTALL COMPLETED`, the studio starts by itself (and on every reboot, via supervisor). Then:

      python3 /workspace/modstudio/app/check_ready.py

- Options: `--no-anime` skips the NoobAI-XL anime model download; `bash install.sh --huihui` (the Director's Qwen3.6 27B Abliterated instead of Heretic), `--model REPO`,
  `--no-art`, `--no-renpy`, `--no-gamemaker`, `--no-unity`. Run it again any time: finished steps are kept.
- Update a running instance: unzip the new bundle and run `bash ModStudioFullInstall/update.sh` (keeps the model).
- New version: `bash make_bundle.sh` builds the zip; `vast_template/upload_to_hf.py` publishes it for your template.

## Getting big games in

1. **Upload in the studio:** chunked and resumable. If it drops, pick the same zip again and it continues.
2. **Private HF dataset repo (best for multi-GB games):** from your PC run
   `hf upload you/modstudio-backups MyGame.zip games/MyGame.zip --repo-type dataset`, then in the studio's
   Project tab → *List files* → click the zip. It downloads at datacenter speed and imports.
3. **Path on the machine:** anything you put on the box (Jupyter upload, Vast Cloud Sync from
   Google Drive/S3/Dropbox, `wget`) can be imported by path, zip or folder.

Size isn't a problem for the model: it never reads whole files. The studio extracts the text and code
and sends it in batches.

## Workflow

**Project tab:** create a project, upload the zip. It unpacks, detects the engine and shows an analysis
(files, text entries, code, art, engine notes). *AI overview* has the model explain the game's layout
and suggest mods. *Prepare* runs engine tools (unpack .rpa, decompile .rpyc, dump GameMaker strings and code,
decompile Unity C# with ILSpy, or Cpp2IL for IL2CPP games, decrypt Pixel Game Maker MV games).

**Pixel Game Maker MV:** Prepare decrypts the game for modding (the game key from `data/info.json`; the
encrypted originals are kept in `work/pgmmv/encrypted/` and go back into the export untouched, changed files are
re-encrypted with the game's key) and writes readable views of `data/project.json` for Qwen in
`work/pgmmv/views/` (every list with ids and JSON pointers, all texts, one file per object and scene, every
embedded script). Qwen reads items with `READ <file.json> /json/pointer`, changes them with PATCHes, writes
plug-ins against the Agtk API (the official spec is downloaded as its manual, plus a built-in quick reference),
and the crash scan checks plug-ins, embedded scripts, ids and file references. Cloud tests add a test plug-in and
run the game in the open-source Linux player (or the game's `player.exe` under Wine).

**Translate tab:** set languages, glossary and lore notes → *Extract text* → *Translate*. Engine codes
(`\C[2]`, `{b}`, `[name]`, `%1`, `<Alias=Player>`, line breaks) are masked so the model can't break them;
lines where codes changed are flagged as *issues*. Everything goes into translation memory, so re-runs
and repeated lines cost nothing. *Rewrite* changes text by instruction (tone, censorship removal,
localization style) on the filtered rows. Edit any line in the grid by hand.

**Fonts & fit (Translate tab):** for Japanese/Chinese/Korean games going to English (or any Latin-script
language). Text fit turns on by itself for those: full-width punctuation (`！？「」`) becomes normal, and the
original line breaks, which were placed for Japanese widths, are reflowed. **Swap fonts on export** puts in a
proper font, with a Japanese/Chinese fallback for anything left untranslated:
- GameMaker: rebuilds the game's font images from the font you pick, sized to the original, smooth or crisp
  pixel style (Prepare reads the game's fonts first).
- RPG Maker MV/MZ: swaps the font file and adds `MS_FontFit.js`, a pixel-accurate word-wrap plugin.
- Pixel Game Maker MV: the player never wraps text, so lines are wrapped by real pixel width to the message
  window; image (bitmap) fonts that lack the translation's letters are switched to a TTF automatically.
- Ren'Py: sets the font and Western line breaking for your translation language only.
- Unity: sets XUnity.AutoTranslator's `OverrideFont` and UI resizing.
Bundled fonts: Noto Sans, Noto Sans JP/SC, Pixelify Sans, Press Start 2P; or upload any .ttf/.otf. **Check**
lists characters a font can't draw, and **Preview** shows a translated line in the chosen font.

**Build tab:** describe a mod in plain words. **Plan it** makes the model explore the game (search,
list, read with line ranges), then propose a step-by-step plan you can edit and approve; **Build plan**
implements one step at a time, on the server: closing the tab or a dropped connection doesn't stop it, and
reopening the page reconnects. Each step ends when Qwen signals it's done (or after 8 rounds, marked *review*);
**Stop build** and per-step **Mark done** are there if you need them. **Send** is the quicker chat for small changes. Either way, every file
it writes is checked automatically (JSON, JavaScript, Python, Ren'Py basics, plugin registration,
GameMaker dry-run compile, C# build) and errors go back to the model to fix, up to 3 times.
The chat can read the project's files and write mod files:
new items, quests, characters, mechanics, plugins, GML code, Ren'Py routes. It writes full files into
`mod/files/` (copied over the game on export) and JSON data edits as patches (applied on top of the
translation, so neither overwrites the other). Click files to attach them, search all text files, edit
in the built-in editor, attach screenshots (the model can see images). *Build C# plugins* compiles
BepInEx projects with .NET 8.

**Art from the Build chat:** ask Qwen for art in plain words ("make a new healing potion sprite that matches
the others"). It looks at the game's existing images first (it can see pictures it opens), then uses the ART tool:
the studio generates the image, sizes it exactly, removes the background, puts it in the game and shows Qwen the
result so it can redo it if it doesn't fit. It then writes any code or data that uses the new art.

**Game style (Art tab):** make new art look exactly like the game's.
- *Style references* (★ up to 4 game images): every image copies their look, using IP-Adapter in style-only mode
  (InstantStyle), so the content isn't copied. No training.
- *Train game style*: select 15-60 of the game's images (CGs, portraits, sprites) and give each the character(s) in
  it ("Lumi", or "Lumi, Aria" for scenes together). Qwen captions them and a LoRA is trained (diffusers' SDXL LoRA
  script, ~10-30 min) that learns the game's style AND each character, together, so characters can appear and
  interact in new scenes. Qwen's ART requests then just name the characters (`"characters": ["Lumi", "Aria"]`) and
  describe the scene. If the GPU is too full next to Qwen, Qwen pauses during training and comes back after.
  One character per image is the most reliable; with several, Qwen spells out who is where so they don't blend.
- *Find characters in game files* labels the images for you: RPG Maker's actor table (each actor's face is cut
  out of its face sheet, plus battlers, walking sprites and pictures named after them), Ren'Py's `Character()` and
  `image` definitions, or, for GameMaker, Qwen matching sprite names to the game's character names. Names come out
  translated via your glossary and translations. Then **+ Name** or **Add all to training** adds up to 12 of the
  best images per character, labelled.
The trained style is saved with the project's backup.

**GameMaker sprites:** Prepare exports every sprite to `work/sprites/<sprite>/<frame>.png` (sizes and origins in
`sprites.json`). New or replaced sprites go in `mod/sprites/<sprite>/` (from the chat, or the Art tab's Place with
`sprite:<name>`), and are imported into `data.win` on export with frames, origin and a collision mask, before your
code is compiled so code can use new sprite names. Replacing a sprite keeps the game's original size.

**Art tab:** sprites, portraits, icons and textures. Output size, palette reduction and background
removal for game-ready assets; img2img to restyle an existing game image. *Place* puts an image at a
game path (encrypting it automatically for encrypted RPG Maker MV/MZ games).
*Manga effects* add anime effects to a still: pop-up symbols (! ? !? heart, music note, …, anger vein, sweat drop,
sparkles, light bulb, Zzz, as a manga symbol or an RPG Maker-style balloon), surprise and focus lines, blush,
tears, gloom, and speech/shout/thought/whisper bubbles. Qwen finds each character's head first. Overlay mode draws
crisply on top; painted mode redraws the image lightly so they're in the art style. An effects-only transparent
PNG is saved too.

**Animate tab:** short animations between two pictures. Pick a start and an end picture from the Art gallery (or a
game image as the start), say what moves, and Wan 2.2 fills in the frames between; leave the end empty for a
seamless loop. Character LoRAs are still-image (NoobAI-XL) LoRAs that a video model can't load, so they work through
the two pictures: make both in the Art tab with the character, and the character is on-model at both ends.
*Make end from start* opens the Art tab with the start as the img2img picture, for small changes (a blink, a raised
arm). Out come a looping WebM (VP9; RPG Maker's Play Movie: place it at `movies/Name.webm`), a sprite sheet + single
frames at the size you ask (8 frames a second by default, optional background removal, palette and pixel snap;
place it at any image path, encrypted for encrypted RPG Maker games, or `sprite:spr_name` for GameMaker frames), and
an animated GIF / WebP. A transparent start picture keeps its transparency (transparent WebM too). Qwen pauses while
an animation runs and comes back after; "fast" (Lightning, 4 steps) takes about a minute for 2 s at ~480p on a 96 GB
card, "best" runs 40 steps. Needs about 75 GB more disk: rent 300 GB if you use it.
Qwen can animate too: in the Build tab it writes an ANIMATE request (start and end picture, what moves, where
to put each output). Because Qwen has to be paused while the video model runs, the request is queued and made
once Qwen is idle (its reply, any plan build and other Qwen jobs finished); everything queued is made in one go,
placed where Qwen said, and Qwen is told the results at the start of its next turn. The queue is shown in the
Animate tab (remove an item, or *Start now*), survives a restart, and is checked every minute.

**Sound tab:** describe a sound, get trimmed, faded, normalised OGG clips (or seamless loops for ambience), listen,
and place them: RPG Maker `audio/se/...` (encrypted `.rpgmvo`/`.ogg_` and MV `.m4a` twins handled), Ren'Py
`game/audio/...`, or GameMaker `sound:snd_name` (replaces the embedded sound in data.win, or adds a new one, on
export). The right panel lists and plays the game's own sounds. In the Build tab Qwen can make sounds too.

**Memory tab:** Qwen remembers.
- *Game notes* (per project): facts about how the game is built that Qwen saves while it works, so it doesn't
  re-search next time.
- *Your habits* (every project): rules from things you tell it ("from now on…") and from what you correct: files you
  edit after Qwen wrote them, translations you rewrite, plan steps you change. **Learn now** (or automatically after
  5 corrections) turns corrections into rules; a learned rule is used once it's been seen twice. Every rule shows
  where it came from and can be edited, switched off or deleted. Translation habits go into the translator too.
- *Training data*: every request, Qwen's output and your corrections, as JSONL for a future fine-tune.
Habits and training data sync to `MODSTUDIO_BACKUP_REPO` (`memory/`) and come back on every new instance; game notes
travel with each project's backup.

**Export tab:** *Build full game zip* merges original → translated files → your mod files, compiles
GameMaker code into data.win, and gives you the full game as one download. Push big exports to your
HF repo to download them from there. Project work (settings, text, chat, mod files, art) is backed up
to the HF dataset repo every 30 minutes when `MODSTUDIO_BACKUP_REPO` is set, and a fresh instance restores it automatically.

## Anima Aesthetic loading fix (V0.25.6)

The Aesthetic conversion is packaged for SD.Next (its setup names a pipeline diffusers doesn't have), so it now runs
on the official Anima Base pipeline with only its fine-tuned transformer weights swapped in. Picking it downloads
Base (if missing) plus just Aesthetic's `transformer` folder. Errors now show the diffusers version and only suggest
upgrading when diffusers really lacks Anima.

## Anima LoRAs (V0.25.5)

Anima projects can now use **Anima LoRAs** (Civitai base model "Anima", made for ComfyUI): upload one on the Art tab's
LoRA card (or paste a link, or let Qwen find one with `LORASEARCH` on an Anima project). The studio tells Anima and
SDXL LoRAs apart and only uses the right kind for the project's model. Tick **always on** for a style LoRA that should
apply to every Anima image; character LoRAs apply when you name the character, with their trigger words.

The LoRA is blended into the model's weights the way ComfyUI does it (diffusers' own Cosmos layer names), and the
originals are kept so a different set of LoRAs never needs a model reload. To check how a file maps without a GPU:
`/workspace/modstudio/venv/bin/python -m studio.anima_lora check /path/to/lora.safetensors` (run from
`/workspace/modstudio/app`).

## Anima 1.0 image models (V0.25.4)

The Art tab (and Qwen's `ARTMODEL`) can now pick **Anima 1.0 Base** (`anima`, the official diffusers release
circlestone-labs/Anima-Base-v1.0-Diffusers) or **Anima 1.0 Aesthetic** (`anima_aesthetic`, a community diffusers
conversion; nicer default look). Anima is a 2B anime/illustration model (CircleStone Labs + Comfy Org, built on NVIDIA
Cosmos-Predict2 with a Qwen3 text encoder): Danbooru-style tags, plain English, or both; artist tags need an `@`.

- **Text-to-image only.** It isn't SDXL, so SDXL LoRAs, style training, style reference images, pose / line-art
  layouts, img2img and inpainting don't work with it: those give a clear "switch to NoobAI" message. (Anima's own
  LoRAs work from V0.25.5.)
- **Online LoRAs are unchanged** for NoobAI / Illustrious / SDXL / Pony; `LORASEARCH` on an Anima project tells Qwen
  to switch the project to NoobAI first.
- Needs diffusers 0.39 or newer (new installs get it). On an existing instance:
  `/workspace/modstudio/venv/bin/python -m pip install -U diffusers && supervisorctl restart modstudio`.
- License: CircleStone Labs Non-Commercial (the model weights); generated images can be used for anything.

## Brave web search and install fixes (V0.25.3)

- **Brave Search:** add `BRAVE_API_KEY` to your Vast account's environment variables (or to
  `/workspace/modstudio/vast.env` on a running instance, then `supervisorctl restart modstudio`) and Qwen's web research
  uses Brave's Search API. Without a key, or if Brave fails, it uses DuckDuckGo as before. The key is only sent to Brave.
- **48 GB GPUs (L40S, A6000, RTX 6000 Ada):** vLLM now gets 80% of the GPU (was 74%), so the 27B model loads with its
  full 64K context. Override with `MODSTUDIO_GPU_UTIL` / `MODSTUDIO_CTX` (Vast variables are now passed through too).
- **Install:** font downloads have time limits, so one slow download can't freeze the install.
- **check_ready.py** looks for the model where the installer puts it (no more false "0 files").
- **Godot install** shows download progress for the templates, and a second click says it's already installing.

## GLM 5.3 on Refuseless (V0.25.2)

Project tab > Brain > **Refuseless** now also offers **GLM 5.3, uncensored** (Z.ai's flagship, strongest at coding and
long agent work, about 5x DeepSeek's price) and **GLM 5.3 Flash, uncensored**. Both are abliterated, like the
DeepSeek models there, and use the same `REFUSELESS_API_KEY`.

## Online brains: rate limits (V0.25.1)

When an online brain (Refuseless or Venice) answers **HTTP 429 Too Many Requests**, meaning your key is calling the
model too often or the model is overloaded, Mod Studio now waits as long as the provider asks (or backs off 5 s, 15 s,
30 s, 60 s), shows "waiting Ns" in the Build tab, and sends the same request again. If it still gets 429 after about
2½ minutes, the step stops with a message naming the provider and model; wait a few minutes or pick another model
(Project tab > Brain). Errors from online brains no longer blame Qwen or point at the vLLM log.

## Make a game (Godot)

The **🎮 Make a game** tab builds new games from scratch with [Godot](https://godotengine.org) 4.7.2 (free, open
source), instead of modding an existing one.

1. **Install Godot** once (button on the tab, or `python3 -m studio.godot install` in the Jupyter terminal from
   `/workspace/modstudio/app`, with the venv's python). It downloads the Linux editor (run headless) and only the export
   templates the studio uses, about 120 MB, into `/workspace/modstudio/tools/godot`.
2. **New game:** pick a skeleton (first one: *Turn-based battle*: title screen, a party with HP/MP and skills,
   enemies, speed-ordered turns, a chain of battles; all the content is in `data/battle.json`) and a name. The
   skeleton already works and passes its auto-test.
3. **Build tab:** describe what you want ("add a dragon boss after the cave", "a shop between battles", "make
   sprites for the party"). Qwen writes the GDScript and the data (JSON through patches, art with ART into
   `res://art/`). After every change the studio checks it: Godot 3 habits are caught at once (`onready`, `yield`,
   `connect("x", self, "y")`, `KinematicBody2D`...), then Godot imports the project, loads every script on its own
   (errors come back with the file and line), and the game **plays itself headless** (`-- --autotest`: auto-picked
   actions, no waiting, `MS_TEST:` checkpoints, ends with `MS_TEST: DONE`). Problems go back to Qwen to fix before the
   step counts as done. A game that waits for input or loops forever is stopped after 30 s of silence. Type
   `test:` (or click **Auto-test**) to run it on demand; Qwen can run it with `<<<GODOTCHECK>>>`.
4. **▶ Build & play here** exports the Web build (single-threaded, so no special server headers) and plays it in
   the page. **Windows .exe**, **Linux** and **Godot project** (open `project.godot` in Godot 4.7 to keep editing by
   hand) are downloads in the Export tab. The web zip uploads to itch.io as an HTML game.

## Engines

| Engine | Translation | Modding |
|---|---|---|
| RPG Maker MV/MZ | Database, maps, common events, troops, System terms, speaker names | JS plugins (registered in plugins.js), JSON data patches, encrypted images |
| Ren'Py | Official `game/tl/<lang>` files (generated by Prepare with the Ren'Py SDK), dialogue + UI strings | New `.rpy` routes/screens |
| GameMaker (compiled `data.win`) | Strings via UndertaleModTool CLI (asset/variable names filtered out) | Decompiled GML in `work/code/gml`, edits compiled back from `mod/gml` |
| GameMaker Studio source (`.yyp`) | String literals in `.gml` | Edit `.gml` directly |
| Unity | XUnity.AutoTranslator **live** (endpoint below) or batch on its text files | BepInEx 5 + HarmonyX plugins built here |
| Bethesda (FO4/Skyrim/Starfield) | xTranslator XML (export → translate → re-import) | Papyrus scripts, CK/xEdit instructions, xEdit scripts |
| Godot 4 game made here (🎮 Make a game) | Its data files like Generic | GDScript + JSON data written by Qwen, auto-tested headless, Web/Windows/Linux export |
| Unreal / Godot / others | CSV, PO, JSON, key=value TXT (Unreal: export .locres to CSV with UnrealLocres) | Generic file edits |

**Unity live mode:** install BepInEx + XUnity.AutoTranslator in the game, then in
`BepInEx/config/AutoTranslatorConfig.ini` set `Endpoint=CustomTranslate` and under `[Custom]` set
`Url=` to the address shown on the Translate tab (your instance's public IP and the port mapped to 7862). The key is in
the URL. Traffic is plain HTTP, so treat the key as a password and stop the instance when you're done.

## Notes

- Only mod games you own. Sharing translation/mod files is usually fine; sharing whole modded game
  zips usually isn't.
- GameMaker single-exe games (data packed inside the .exe) need the data.win extracted first (7-Zip
  can usually open the exe).
- Papyrus and Creation Kit plugins (.esp) still have to be compiled/saved on Windows; the studio writes
  the scripts and step-by-step CK instructions.
- Tests without a GPU: `python3 tests/test_e2e.py` (uses a fake model server).
