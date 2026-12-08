// Mod Studio: add or replace sprites in data.win. Reads the plan JSON in MS_IN:
// { "<sprite>": { "png": atlas path, "width": w, "height": h, "frames": [ {"x":..,"y":..}, ... ],
//                 "margins": [left, right, top, bottom], "origin": [x, y] or null, "mask": base64 (w*h bytes, 0/1) } }
// One embedded texture per sprite holding all its frames. Existing sprites get their frames replaced; new names
// create a sprite (as UndertaleModTool's ImportGraphics.csx does) with a precise collision mask from the frames.
// Numeric fields are set by reflection so this works whatever integer type a given UTMT version uses.
using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using UndertaleModLib.Util;

void SetNum(object o, string prop, long v)
{
    var p = o.GetType().GetProperty(prop);
    if (p == null || !p.CanWrite) return;
    var t = Nullable.GetUnderlyingType(p.PropertyType) ?? p.PropertyType;
    p.SetValue(o, Convert.ChangeType(v, t));
}

var plan = JsonDocument.Parse(File.ReadAllText(Environment.GetEnvironmentVariable("MS_IN"))).RootElement;
int added = 0, replaced = 0;
foreach (var entry in plan.EnumerateObject())
{
    var v = entry.Value;
    int w = v.GetProperty("width").GetInt32(), h = v.GetProperty("height").GetInt32();
    var m = v.GetProperty("margins").EnumerateArray().Select(x => x.GetInt32()).ToArray();

    var texture = new UndertaleEmbeddedTexture();
    texture.Name = new UndertaleString($"Texture {Data.EmbeddedTextures.Count}");
    texture.TextureData.Image = GMImage.FromPng(File.ReadAllBytes(v.GetProperty("png").GetString()));
    Data.EmbeddedTextures.Add(texture);

    var spr = Data.Sprites.ByName(entry.Name);
    bool isNew = spr == null;
    if (isNew)
    {
        spr = new UndertaleSprite();
        spr.Name = Data.Strings.MakeString(entry.Name);
    }
    spr.Textures.Clear();
    foreach (var f in v.GetProperty("frames").EnumerateArray())
    {
        var item = new UndertaleTexturePageItem();
        item.Name = new UndertaleString($"PageItem {Data.TexturePageItems.Count}");
        SetNum(item, "SourceX", f.GetProperty("x").GetInt32()); SetNum(item, "SourceY", f.GetProperty("y").GetInt32());
        SetNum(item, "SourceWidth", w); SetNum(item, "SourceHeight", h);
        SetNum(item, "TargetX", 0); SetNum(item, "TargetY", 0);
        SetNum(item, "TargetWidth", w); SetNum(item, "TargetHeight", h);
        SetNum(item, "BoundingWidth", w); SetNum(item, "BoundingHeight", h);
        item.TexturePage = texture;
        Data.TexturePageItems.Add(item);
        var te = new UndertaleSprite.TextureEntry();
        te.Texture = item;
        spr.Textures.Add(te);
    }
    SetNum(spr, "Width", w); SetNum(spr, "Height", h);
    SetNum(spr, "MarginLeft", m[0]); SetNum(spr, "MarginRight", m[1]);
    SetNum(spr, "MarginTop", m[2]); SetNum(spr, "MarginBottom", m[3]);
    if (v.TryGetProperty("origin", out var o) && o.ValueKind == JsonValueKind.Array)
    {
        var oa = o.EnumerateArray().Select(x => x.GetInt32()).ToArray();
        SetNum(spr, "OriginX", oa[0]); SetNum(spr, "OriginY", oa[1]);
    }
    if (isNew) Data.Sprites.Add(spr);

    // precise collision mask from the frames' opaque pixels (bit order and byte-padded rows as in ImportGraphics.csx)
    var alpha = Convert.FromBase64String(v.GetProperty("mask").GetString());
    var (mwRaw, mhRaw) = spr.CalculateMaskDimensions(Data);
    int mw = Convert.ToInt32(mwRaw), mh = Convert.ToInt32(mhRaw);
    bool bbox = mw != w || mh != h;
    int ox = bbox ? m[0] : 0, oy = bbox ? m[2] : 0;
    int stride = (mw + 7) / 8;
    var mask = spr.NewMaskEntry(Data);
    for (int y = 0; y < mh; y++)
        for (int x = 0; x < mw; x++)
        {
            int sx = x + ox, sy = y + oy;
            if (sx < w && sy < h && alpha[sy * w + sx] != 0 && y * stride + x / 8 < mask.Data.Length)
                mask.Data[y * stride + x / 8] |= (byte)(0x80 >> (x % 8));
        }
    spr.CollisionMasks.Clear();
    spr.CollisionMasks.Add(mask);
    if (isNew) added++; else replaced++;
}
ScriptMessage($"Mod Studio: sprites added {added}, replaced {replaced}");
