// Mod Studio: import translated strings into a GameMaker data.win (UndertaleModTool CLI).
// Reads JSON { "index": "new text" } from env MS_IN. Save with the CLI's --output option.
using System.IO;
using System.Text.Json;
using System.Collections.Generic;

var inPath = System.Environment.GetEnvironmentVariable("MS_IN");
var map = JsonSerializer.Deserialize<Dictionary<string, string>>(File.ReadAllText(inPath));
int n = 0;
foreach (var kv in map)
{
    if (int.TryParse(kv.Key, out var idx) && idx >= 0 && idx < Data.Strings.Count && Data.Strings[idx] != null)
    {
        Data.Strings[idx].Content = kv.Value;
        n++;
    }
}
ScriptMessage($"Mod Studio: imported {n} strings");
