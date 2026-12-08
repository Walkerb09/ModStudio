// Mod Studio: compile .gml files from a folder (env MS_IN) into data.win. Each file name is the
// code entry name, e.g. gml_Object_obj_player_Step_0.gml. Existing entries are replaced; new
// gml_Object_* / gml_Script_* / gml_GlobalScript_* names are created and linked to their asset.
// Uses UndertaleModTool's CodeImportGroup (the same API as its own ImportGML.csx).
// Save with the CLI's --output option.
using System;
using System.IO;
using UndertaleModLib.Compiler;

var inDir = Environment.GetEnvironmentVariable("MS_IN");
var group = new CodeImportGroup(Data) { AutoCreateAssets = true };
int n = 0;
foreach (var f in Directory.GetFiles(inDir, "*.gml"))
{
    group.QueueReplace(Path.GetFileNameWithoutExtension(f), File.ReadAllText(f));
    n++;
}
group.Import();
ScriptMessage($"Mod Studio: compiled {n} GML files");
