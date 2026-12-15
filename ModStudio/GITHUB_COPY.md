# Mod Studio V0.25.1: GitHub copy

The full Mod Studio source (the studio in `studio/`, the Vast install and patch scripts, the Vast template, the tools
and the tests). It's the same code as the V0.25.1 release zips. Use those zips to install on Vast; this copy is for
keeping the code and its history.

Not in this copy (and kept out by `.gitignore`): projects and game files, models, Godot itself (installed on the
instance from the 🎮 Make a game tab), generated art/sound/video, logs, and keys.

Keep the repository PRIVATE. No keys are in it; never add any (they live in Vast's environment variables only:
`HF_TOKEN`, `REFUSELESS_API_KEY`, `VENICE_API_KEY`, `MODSTUDIO_KEY`).

## Putting it on GitHub

1. On github.com: **New repository** → name `mod-studio` → **Private** → don't add a README → Create.
2. In a terminal, in this folder (use your GitHub no-reply email, from github.com → Settings → Emails, so your real
   email isn't in the commits):

```
git init -b main
git config user.name "Walkerb09"
git config user.email "<your-id>+Walkerb09@users.noreply.github.com"
git add .
git commit -m "Mod Studio V0.25.1"
git remote add origin https://github.com/Walkerb09/mod-studio.git
git push -u origin main
```

When it asks for a password, use a fine-grained token limited to this one repository (Contents: read and write),
and delete the token afterwards.

Later versions: unzip the new GitHub copy over this folder, then `git add . && git commit -m "Mod Studio V0.xx" && git push`.
