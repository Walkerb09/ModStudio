// Mod Studio: export every normal sprite's frames as full-size PNGs to MS_OUT/<sprite>/<frame>.png, plus
// MS_OUT/sprites.json with each sprite's size, origin, frame count and margins (the AI and the Art tab use these).
// Uses UndertaleModTool's TextureWorker the way its ExportAllSprites.csx does (padded = full frame size).
using System;
using System.IO;
using System.Text.Json;
using System.Collections.Generic;
using UndertaleModLib.Util;

var outDir = Environment.GetEnvironmentVariable("MS_OUT");
Directory.CreateDirectory(outDir);
var rows = new List<Dictionary<string, object>>();
int frames = 0, failed = 0;
using (var worker = new TextureWorker())
{
    foreach (var spr in Data.Sprites)
    {
        if (spr == null || spr.SSpriteType != UndertaleSprite.SpriteType.Normal || spr.Textures.Count == 0) continue;
        var name = spr.Name.Content;
        var dir = Path.Combine(outDir, name);
        Directory.CreateDirectory(dir);
        int n = 0;
        for (int i = 0; i < spr.Textures.Count; i++)
        {
            var item = spr.Textures[i]?.Texture;
            if (item == null) continue;
            try { worker.ExportAsPNG(item, Path.Combine(dir, $"{i}.png"), null, true); n++; frames++; }
            catch { failed++; }
        }
        rows.Add(new Dictionary<string, object> {
            { "name", name }, { "width", Convert.ToInt64(spr.Width) }, { "height", Convert.ToInt64(spr.Height) },
            { "origin_x", Convert.ToInt64(spr.OriginX) }, { "origin_y", Convert.ToInt64(spr.OriginY) },
            { "frames", n },
            { "margins", new long[] { Convert.ToInt64(spr.MarginLeft), Convert.ToInt64(spr.MarginRight),
                                      Convert.ToInt64(spr.MarginTop), Convert.ToInt64(spr.MarginBottom) } },
        });
    }
}
File.WriteAllText(Path.Combine(outDir, "sprites.json"), JsonSerializer.Serialize(rows));
ScriptMessage($"Mod Studio: exported {rows.Count} sprites ({frames} frames, {failed} failed) to {outDir}");
