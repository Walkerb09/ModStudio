// Mod Studio: list the game's sounds to MS_OUT/sounds.json and export the ones embedded in data.win as
// MS_OUT/<name>.wav or .ogg (so you can listen to them and the AI knows their names).
using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Collections.Generic;

var outDir = Environment.GetEnvironmentVariable("MS_OUT");
Directory.CreateDirectory(outDir);
var rows = new List<Dictionary<string, object>>();
int exported = 0;
foreach (var snd in Data.Sounds)
{
    if (snd == null || snd.Name == null) continue;
    var name = snd.Name.Content;
    var row = new Dictionary<string, object> { { "name", name } };
    long group = 0;
    try { group = Convert.ToInt64(snd.GetType().GetProperty("GroupID")?.GetValue(snd) ?? 0); } catch { }
    row["group"] = group;
    byte[] data = null;
    try { data = snd.AudioFile?.Data; } catch { }
    row["embedded"] = data != null && data.Length > 0;
    string fmt = null;
    if (data != null && data.Length > 4)
    {
        if (data[0] == 'R' && data[1] == 'I' && data[2] == 'F' && data[3] == 'F') fmt = "wav";
        else if (data[0] == 'O' && data[1] == 'g' && data[2] == 'g' && data[3] == 'S') fmt = "ogg";
        if (fmt != null)
        {
            try { File.WriteAllBytes(Path.Combine(outDir, name + "." + fmt), data); exported++; } catch { }
        }
    }
    row["format"] = fmt;
    try { row["file"] = snd.File?.Content; } catch { }
    rows.Add(row);
}
File.WriteAllText(Path.Combine(outDir, "sounds.json"), JsonSerializer.Serialize(rows));
ScriptMessage($"Mod Studio: {rows.Count} sounds, {exported} embedded exported to {outDir}");
