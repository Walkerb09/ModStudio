// Mod Studio: export translatable strings from a GameMaker data.win (UndertaleModTool CLI).
// Writes JSON [{ "i": index, "s": content }] to the path in env MS_OUT.
// Strings that are names of assets, variables, functions or code entries are left out,
// because changing those breaks the game.
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Collections.Generic;

var names = new HashSet<string>();
// Generic so it compiles whatever each list's element type is in this UndertaleModTool version.
void AddNames<T>(IEnumerable<T> list)
{
    if (list == null) return;
    foreach (var item in list)
    {
        try
        {
            var n = (item as UndertaleNamedResource)?.Name?.Content;
            if (n != null) names.Add(n);
        }
        catch { }
    }
}
try { AddNames(Data.Sprites); } catch { }
try { AddNames(Data.GameObjects); } catch { }
try { AddNames(Data.Rooms); } catch { }
try { AddNames(Data.Sounds); } catch { }
try { AddNames(Data.Backgrounds); } catch { }
try { AddNames(Data.Paths); } catch { }
try { AddNames(Data.Scripts); } catch { }
try { AddNames(Data.Fonts); } catch { }
try { AddNames(Data.Timelines); } catch { }
try { AddNames(Data.Shaders); } catch { }
try { AddNames(Data.Code); } catch { }
try { AddNames(Data.Variables); } catch { }
try { AddNames(Data.Functions); } catch { }
try { AddNames(Data.Extensions); } catch { }
try { AddNames(Data.AudioGroups); } catch { }
try { AddNames(Data.Sequences); } catch { }
try { AddNames(Data.AnimationCurves); } catch { }
try { AddNames(Data.ParticleSystems); } catch { }
try { AddNames(Data.ParticleSystemEmitters); } catch { }
try { AddNames(Data.TextureGroupInfo); } catch { }

var rows = new List<Dictionary<string, object>>();
for (int i = 0; i < Data.Strings.Count; i++)
{
    var s = Data.Strings[i]?.Content;
    if (string.IsNullOrWhiteSpace(s) || names.Contains(s)) continue;
    rows.Add(new Dictionary<string, object> { { "i", i }, { "s", s } });
}
var outPath = System.Environment.GetEnvironmentVariable("MS_OUT") ?? Path.Combine(Path.GetDirectoryName(FilePath), "ms_strings.json");
File.WriteAllText(outPath, JsonSerializer.Serialize(rows));
ScriptMessage($"Mod Studio: exported {rows.Count} of {Data.Strings.Count} strings to {outPath}");
