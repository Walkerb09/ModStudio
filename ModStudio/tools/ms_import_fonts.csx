// Mod Studio: replace game fonts with rebuilt ones. Reads the plan JSON in MS_IN:
// { "<font name>": { "png": path, "width": w, "height": h, "line_height": n, "ascender": n,
//                    "glyphs": [ {c, x, y, w, h, shift, offset}, ... ] } }
// Each font gets a new embedded texture + texture page item (the way UndertaleModTool's ImportFonts.csx does it)
// and its glyph table is rebuilt. Save with the CLI's --output option.
using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using UndertaleModLib.Util;

var plan = JsonDocument.Parse(File.ReadAllText(Environment.GetEnvironmentVariable("MS_IN"))).RootElement;
int done = 0;
foreach (var entry in plan.EnumerateObject())
{
    var font = Data.Fonts.ByName(entry.Name);
    if (font == null) { ScriptMessage("Mod Studio: no font named " + entry.Name); continue; }
    var v = entry.Value;
    int w = v.GetProperty("width").GetInt32(), h = v.GetProperty("height").GetInt32();

    var texture = new UndertaleEmbeddedTexture();
    texture.Name = new UndertaleString($"Texture {Data.EmbeddedTextures.Count}");
    texture.TextureData.Image = GMImage.FromPng(File.ReadAllBytes(v.GetProperty("png").GetString()));
    Data.EmbeddedTextures.Add(texture);

    var item = new UndertaleTexturePageItem();
    item.Name = new UndertaleString($"PageItem {Data.TexturePageItems.Count}");
    item.SourceX = 0; item.SourceY = 0;
    item.SourceWidth = (ushort)w; item.SourceHeight = (ushort)h;
    item.TargetX = 0; item.TargetY = 0;
    item.TargetWidth = (ushort)w; item.TargetHeight = (ushort)h;
    item.BoundingWidth = (ushort)w; item.BoundingHeight = (ushort)h;
    item.TexturePage = texture;
    Data.TexturePageItems.Add(item);

    font.Texture = item;
    font.Glyphs.Clear();
    ushort first = ushort.MaxValue; uint last = 0;
    foreach (var g in v.GetProperty("glyphs").EnumerateArray().OrderBy(x => x.GetProperty("c").GetInt32()))
    {
        var c = (ushort)g.GetProperty("c").GetInt32();
        font.Glyphs.Add(new UndertaleFont.Glyph() {
            Character = c,
            SourceX = (ushort)g.GetProperty("x").GetInt32(),
            SourceY = (ushort)g.GetProperty("y").GetInt32(),
            SourceWidth = (ushort)g.GetProperty("w").GetInt32(),
            SourceHeight = (ushort)g.GetProperty("h").GetInt32(),
            Shift = (short)g.GetProperty("shift").GetInt32(),
            Offset = (short)g.GetProperty("offset").GetInt32(),
        });
        if (c < first) first = c;
        if (c > last) last = c;
    }
    font.RangeStart = first == ushort.MaxValue ? (ushort)32 : first;
    font.RangeEnd = last;
    if (font.LineHeight > 0) font.LineHeight = (uint)v.GetProperty("line_height").GetInt32();
    if (font.Ascender > 0) font.Ascender = (uint)v.GetProperty("ascender").GetInt32();
    done++;
}
ScriptMessage($"Mod Studio: rebuilt {done} fonts");
