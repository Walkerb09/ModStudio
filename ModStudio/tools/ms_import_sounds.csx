// Mod Studio: replace or add embedded sounds in data.win. MS_IN = plan JSON:
// { "<sound name>": { "file": path, "format": "wav"|"ogg", "new": bool } }
// Existing embedded sounds get their audio data swapped (same format as before). New names become new embedded
// sounds in the default audio group (like UndertaleModTool's ImportSounds), so GML can audio_play_sound(name, ...).
using System;
using System.IO;
using System.Linq;
using System.Text.Json;

void SetProp(object o, string prop, object v)
{
    var p = o.GetType().GetProperty(prop);
    if (p == null || !p.CanWrite) return;
    var t = Nullable.GetUnderlyingType(p.PropertyType) ?? p.PropertyType;
    if (v != null && !t.IsInstanceOfType(v) && v is IConvertible && !t.IsEnum) v = Convert.ChangeType(v, t);
    if (v != null && t.IsEnum && !(v.GetType().IsEnum)) v = Enum.ToObject(t, v);
    p.SetValue(o, v);
}

var plan = JsonDocument.Parse(File.ReadAllText(Environment.GetEnvironmentVariable("MS_IN"))).RootElement;
int replaced = 0, added = 0, skipped = 0;
foreach (var entry in plan.EnumerateObject())
{
    var name = entry.Name;
    var file = entry.Value.GetProperty("file").GetString();
    var fmt = entry.Value.GetProperty("format").GetString();
    var bytes = File.ReadAllBytes(file);
    var snd = Data.Sounds.FirstOrDefault(s => s?.Name?.Content == name);
    if (snd != null)
    {
        if (snd.AudioFile == null) { skipped++; continue; }
        snd.AudioFile.Data = bytes;
        replaced++;
        continue;
    }
    var audio = new UndertaleEmbeddedAudio();
    audio.Data = bytes;
    Data.EmbeddedAudio.Add(audio);
    snd = new UndertaleSound();
    snd.Name = Data.Strings.MakeString(name);
    // embedded + regular; OGG is stored compressed
    long flags = 0x1 | 0x64 | (fmt == "ogg" ? 0x2 : 0);
    SetProp(snd, "Flags", flags);
    snd.Type = Data.Strings.MakeString("." + fmt);
    snd.File = Data.Strings.MakeString(name + "." + fmt);
    SetProp(snd, "Effects", 0L);
    SetProp(snd, "Volume", 1.0f);
    SetProp(snd, "Pitch", 1.0f);
    SetProp(snd, "AudioID", (long)(Data.EmbeddedAudio.Count - 1));
    SetProp(snd, "GroupID", 0L);
    snd.AudioFile = audio;
    if (Data.AudioGroups != null && Data.AudioGroups.Count > 0)
    {
        try { SetProp(snd, "AudioGroup", Data.AudioGroups[0]); } catch { }
    }
    Data.Sounds.Add(snd);
    added++;
}
ScriptMessage($"Mod Studio: sounds replaced {replaced}, added {added}, skipped {skipped} (not embedded)");
