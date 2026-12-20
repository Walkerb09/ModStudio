"""Anima LoRAs (the ones made for Anima in ComfyUI / diffusion-pipe / sd-scripts, Civitai base model "Anima").

Anima's diffusers pipeline has no LoRA loader of its own, so the studio blends a LoRA's weights straight into the
model's layers, the way ComfyUI does: W += strength * (alpha / rank) * up @ down. The LoRA files name layers the
original Cosmos way (blocks.3.self_attn.q_proj); diffusers' model names them its own way
(transformer_blocks.3.attn1.to_q). The rename rules are diffusers' own, from its Cosmos Predict2 conversion script
(TRANSFORMER_KEYS_RENAME_DICT_COSMOS_2_0): plain substring renames, Q/K/V separate, nothing fused or split.

The original weights of every layer a LoRA touches are kept (on the CPU) so a different set of LoRAs can be applied
without reloading the model. Layers of the LLM adapter or text encoder are skipped and reported.

Check a LoRA file without a GPU:  python -m studio.anima_lora check path/to/lora.safetensors
"""
import json
import re
import struct
import sys

# diffusers' Cosmos 2.0 renames, in its order (original -> diffusers)
RENAMES = [
    ("t_embedder.1", "time_embed.t_embedder"),
    ("t_embedding_norm", "time_embed.norm"),
    ("blocks", "transformer_blocks"),
    ("adaln_modulation_self_attn.1", "norm1.linear_1"),
    ("adaln_modulation_self_attn.2", "norm1.linear_2"),
    ("adaln_modulation_cross_attn.1", "norm2.linear_1"),
    ("adaln_modulation_cross_attn.2", "norm2.linear_2"),
    ("adaln_modulation_mlp.1", "norm3.linear_1"),
    ("adaln_modulation_mlp.2", "norm3.linear_2"),
    ("self_attn", "attn1"),
    ("cross_attn", "attn2"),
    ("q_proj", "to_q"),
    ("k_proj", "to_k"),
    ("v_proj", "to_v"),
    ("output_proj", "to_out.0"),
    ("q_norm", "norm_q"),
    ("k_norm", "norm_k"),
    ("mlp.layer1", "ff.net.0.proj"),
    ("mlp.layer2", "ff.net.2"),
    ("x_embedder.proj.1", "patch_embed.proj"),
    ("final_layer.adaln_modulation.1", "norm_out.linear_1"),
    ("final_layer.adaln_modulation.2", "norm_out.linear_2"),
    ("final_layer.linear", "proj_out"),
]
PREFIXES = ("diffusion_model.", "model.diffusion_model.", "transformer.", "base_model.model.", "net.", "model.",
            "lora_unet_", "lora_transformer_", "unet.")
SKIP = ("llm_adapter", "text_encoder", "lora_te", "te1", "te2", "text_conditioner")
DOWN = (".lora_down.weight", ".lora_A.weight", ".lora_A.default.weight", ".lora.down.weight")
UP = (".lora_up.weight", ".lora_B.weight", ".lora_B.default.weight", ".lora.up.weight")


def to_diffusers(orig):
    """blocks.3.self_attn.q_proj -> transformer_blocks.3.attn1.to_q"""
    out = orig
    for a, b in RENAMES:
        out = out.replace(a, b)
    return out


def _flat(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _strip(key):
    k = key
    changed = True
    while changed:
        changed = False
        for p in PREFIXES:
            if k.startswith(p):
                k, changed = k[len(p):], True
    return k


def groups(keys):
    """LoRA keys -> {layer name (as written in the file): {"down": key, "up": key, "alpha": key}}"""
    out = {}
    for k in keys:
        for kind, ends in (("down", DOWN), ("up", UP), ("alpha", (".alpha",))):
            for e in ends:
                if k.endswith(e):
                    out.setdefault(k[: -len(e)], {})[kind] = k
                    break
    return {k: v for k, v in out.items() if "down" in v and "up" in v}


def expected_layers(n_blocks=28):
    """The original-style names of the Linear layers a Cosmos Predict2 2B (Anima) LoRA can touch."""
    names = []
    for i in range(n_blocks):
        for att in ("self_attn", "cross_attn"):
            names += [f"blocks.{i}.{att}.{p}" for p in ("q_proj", "k_proj", "v_proj", "output_proj")]
        names += [f"blocks.{i}.mlp.layer1", f"blocks.{i}.mlp.layer2"]
        for a in ("self_attn", "cross_attn", "mlp"):
            names += [f"blocks.{i}.adaln_modulation_{a}.1", f"blocks.{i}.adaln_modulation_{a}.2"]
    names += ["t_embedder.1.linear_1", "t_embedder.1.linear_2", "x_embedder.proj.1",
              "final_layer.linear", "final_layer.adaln_modulation.1", "final_layer.adaln_modulation.2"]
    return names


def build_index(module_names):
    """diffusers module names -> a lookup by every spelling a LoRA file may use (dotted, kohya underscores, either
    naming scheme). module_names: names of the model's Linear layers (transformer.named_modules())."""
    idx = {}
    dif = set(module_names)
    for orig in expected_layers(64):
        d = to_diffusers(orig)
        if d in dif:
            idx[_flat(orig)] = d
    for d in dif:
        idx.setdefault(_flat(d), d)
    return idx


def match(lora_keys, module_names):
    """-> (pairs [(file layer, diffusers module, group)], skipped (text side), unmatched)"""
    idx = build_index(module_names)
    pairs, skipped, unmatched = [], [], []
    for layer, g in groups(lora_keys).items():
        base = _strip(layer)
        if any(s in base.lower() for s in SKIP) or any(s in layer.lower() for s in SKIP):
            skipped.append(layer)
            continue
        d = idx.get(_flat(base))
        if d:
            pairs.append((layer, d, g))
        else:
            unmatched.append(layer)
    return pairs, skipped, unmatched


# --- reading a .safetensors header without torch (for the check and for spotting Anima LoRAs) -------------------------
def header(path):
    with open(path, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        if n > 100_000_000:
            raise ValueError("not a safetensors file")
        h = json.loads(f.read(n))
    meta = h.pop("__metadata__", {}) or {}
    return h, meta


def looks_like_anima(keys, meta=None):
    meta = meta or {}
    base = " ".join(str(meta.get(k, "")) for k in ("ss_base_model_version", "modelspec.architecture",
                                                   "ss_sd_model_name", "base_model")).lower()
    if "anima" in base or "cosmos" in base:
        return True
    names = list(groups(keys)) or list(keys)
    hits = sum(1 for k in names if re.search(r"blocks[._]\d+[._](self_attn|cross_attn|mlp[._]layer|adaln_modulation)",
                                             k) or "llm_adapter" in k)
    return hits >= max(4, len(names) // 3)


def check(path):
    """A report on how this LoRA file's layers map onto Anima (no GPU or model needed)."""
    h, meta = header(path)
    names = [to_diffusers(n) for n in expected_layers()]
    pairs, skipped, unmatched = match(list(h), names)
    g = groups(list(h))
    ranks = sorted({int(h[v["down"]]["shape"][0]) for v in g.values() if h.get(v["down"], {}).get("shape")})
    lines = [f"file: {path}", f"tensors: {len(h)}, LoRA layers: {len(g)}, ranks: {ranks}",
             f"looks like an Anima LoRA: {looks_like_anima(list(h), meta)}",
             f"maps onto Anima's model: {len(pairs)}  text-side (skipped): {len(skipped)}  unknown: {len(unmatched)}"]
    lines += ["sample keys:"] + [f"  {k}" for k in list(h)[:6]]
    lines += ["sample mapping:"] + [f"  {a}  ->  {b}" for a, b, _ in pairs[:6]]
    if unmatched:
        lines += ["unknown layers (send these to fix the mapping):"] + [f"  {u}" for u in unmatched[:12]]
    base = meta.get("ss_base_model_version") or meta.get("modelspec.architecture") or ""
    if base:
        lines.append(f"trained for: {base}")
    return "\n".join(lines)


# --- applying LoRAs to a loaded model --------------------------------------------------------------------------------
def transformer_of(pipe):
    for get in (lambda p: p.transformer, lambda p: p.components["transformer"], lambda p: p.get_component("transformer")):
        try:
            t = get(pipe)
            if t is not None:
                return t
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("couldn't find the Anima model's transformer in the pipeline")


def apply(pipe, loras, say=lambda *_: None):
    """Blend [(file path, strength)] into the pipeline's transformer. Restores the original weights first, so the
    model always holds exactly this set. Returns a short report per LoRA."""
    want = tuple((str(f), round(float(w), 3)) for f, w in loras)
    if not want and not getattr(pipe, "_ms_lora_used", False):
        return []                                  # never had a LoRA: nothing to apply or undo
    import torch
    from safetensors.torch import load_file
    pipe._ms_lora_used = True
    tr = transformer_of(pipe)
    state = getattr(tr, "_ms_lora", None)
    if state is None:
        state = tr._ms_lora = {"backup": {}, "applied": ()}
    if state["applied"] == want:
        return []
    mods = {n: m for n, m in tr.named_modules() if isinstance(m, torch.nn.Linear)}
    with torch.no_grad():
        for n, w0 in state["backup"].items():                 # back to the plain model
            mods[n].weight.copy_(w0.to(mods[n].weight.device, mods[n].weight.dtype))
        state["applied"] = ()
        reports = []
        for path, strength in want:
            sd = load_file(path)
            pairs, skipped, unmatched = match(list(sd), list(mods))
            if not pairs:
                raise RuntimeError(f"{path.rsplit('/', 1)[-1]}: none of its {len(groups(list(sd)))} layers match "
                                   "Anima's model, so it isn't an Anima LoRA (or uses a layout the studio doesn't know: "
                                   "run python -m studio.anima_lora check <file> and send the output)")
            for layer, name, g in pairs:
                m = mods[name]
                down, up = sd[g["down"]].float(), sd[g["up"]].float()
                rank = down.shape[0]
                alpha = float(sd[g["alpha"]]) if "alpha" in g else float(rank)
                delta = (up.flatten(1) @ down.flatten(1)) * (alpha / rank) * strength
                if delta.shape != m.weight.shape:
                    raise RuntimeError(f"{layer}: the LoRA's shape {tuple(delta.shape)} doesn't fit the model's "
                                       f"{tuple(m.weight.shape)}: this LoRA was made for a different model size")
                if name not in state["backup"]:
                    state["backup"][name] = m.weight.detach().to("cpu", copy=True)
                m.weight.add_(delta.to(m.weight.device, m.weight.dtype))
            reports.append(f"{path.rsplit('/', 2)[-2] if '/' in path else path}: {len(pairs)} layers at {strength:g}"
                           + (f", {len(skipped)} text-side layers skipped" if skipped else "")
                           + (f", {len(unmatched)} unknown layers skipped" if unmatched else ""))
            del sd
        state["applied"] = want
    for r in reports:
        say("Anima LoRA: " + r)
    return reports


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "check":
        print(check(sys.argv[2]))
    else:
        print("usage: python -m studio.anima_lora check path/to/lora.safetensors")
