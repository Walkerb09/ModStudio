// Mod Studio: list the game's fonts (name, size, style, which characters each one can draw) as JSON to MS_OUT.
using System;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Collections.Generic;

var rows = new List<Dictionary<string, object>>();
foreach (var f in Data.Fonts)
{
    if (f == null) continue;
    var sb = new StringBuilder();
    int cellH = 0;
    var adv = new Dictionary<string, int>();      // character code -> how far the game moves right after it (px)
    foreach (var g in f.Glyphs)
    {
        if (g == null) continue;
        sb.Append((char)g.Character);
        if (g.SourceHeight > cellH) cellH = g.SourceHeight;
        adv[((int)g.Character).ToString()] = (int)g.Shift;
    }
    rows.Add(new Dictionary<string, object> {
        { "name", f.Name?.Content ?? "" },
        { "display", f.DisplayName?.Content ?? "" },
        { "size", f.EmSize },
        { "bold", f.Bold },
        { "italic", f.Italic },
        { "antialias", (int)f.AntiAliasing },
        { "sdf", f.SDFSpread > 0 },
        { "line_height", (long)f.LineHeight },
        { "ascender", (long)f.Ascender },
        { "cell_h", cellH },
        { "chars", sb.ToString() },
        { "adv", adv },
    });
}
var outPath = Environment.GetEnvironmentVariable("MS_OUT");
File.WriteAllText(outPath, JsonSerializer.Serialize(rows));
ScriptMessage($"Mod Studio: listed {rows.Count} fonts to {outPath}");
