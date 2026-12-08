// Mod Studio: which GameMaker version built this game (decides which GML features exist) -> JSON at MS_OUT.
using System;
using System.IO;
using System.Text.Json;
using System.Collections.Generic;

var gi = Data.GeneralInfo;
var info = new Dictionary<string, object> {
    { "name", gi?.Name?.Content ?? "" },
    { "display_name", gi?.DisplayName?.Content ?? "" },
    { "major", gi?.Major ?? 0 },
    { "minor", gi?.Minor ?? 0 },
    { "release", gi?.Release ?? 0 },
    { "build", gi?.Build ?? 0 },
    { "bytecode", gi?.BytecodeVersion ?? 0 },
};
bool At(uint a, uint b) { try { return Data.IsVersionAtLeast(a, b); } catch { return false; } }
info["gms2"] = At(2, 0);
info["gms23"] = At(2, 3);
info["v2022"] = At(2022, 0);
info["v2023"] = At(2023, 0);
info["v2024"] = At(2024, 0);
try { info["yyc"] = Data.IsYYC(); } catch { info["yyc"] = false; }
info["code_entries"] = Data.Code?.Count ?? 0;
File.WriteAllText(Environment.GetEnvironmentVariable("MS_OUT"), JsonSerializer.Serialize(info));
ScriptMessage("Mod Studio: game version read");
