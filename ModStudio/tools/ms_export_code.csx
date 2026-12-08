// Mod Studio: decompile every GML code entry from data.win into a folder (env MS_OUT) so the AI
// can read the game's logic. Uses UndertaleModTool's built-in decompiler helper.
using System.IO;
using System.Linq;

var outDir = System.Environment.GetEnvironmentVariable("MS_OUT");
Directory.CreateDirectory(outDir);
int ok = 0, fail = 0;
foreach (var code in Data.Code)
{
    if (code == null || code.ParentEntry != null) continue; // skip child entries (shared bytecode)
    try
    {
        var text = GetDecompiledText(code.Name.Content);
        File.WriteAllText(Path.Combine(outDir, code.Name.Content + ".gml"), text);
        ok++;
    }
    catch { fail++; }
}
ScriptMessage($"Mod Studio: decompiled {ok} code entries ({fail} failed) to {outDir}");
