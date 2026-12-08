// Mod Studio cloud test: add a hidden, persistent test object (obj_ms_test) to the FIRST room of a TEST COPY of
// data.win. Its Create event installs a crash catcher that writes the error to ms_test_result.txt; its Step event
// runs the scenario and writes "OK" + ends the game when the time is up.
// MS_IN = plan JSON: {"create23": gml, "create_old": gml, "step": gml, "draw": gml}
using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using UndertaleModLib.Compiler;

var plan = JsonDocument.Parse(File.ReadAllText(Environment.GetEnvironmentVariable("MS_IN"))).RootElement;
bool v23 = false;
try { v23 = Data.IsVersionAtLeast(2, 3); } catch { }
string create = plan.GetProperty(v23 ? "create23" : "create_old").GetString();
string step = plan.GetProperty("step").GetString();
string draw = plan.TryGetProperty("draw", out var dEl) ? dEl.GetString() : null;

CodeImportGroup group = new(Data);
group.QueueReplace("gml_Object_obj_ms_test_Create_0", create);
group.QueueReplace("gml_Object_obj_ms_test_Step_0", step);
if (draw != null) group.QueueReplace("gml_Object_obj_ms_test_Draw_0", draw);   // counts frames actually drawn
group.Import();

var obj = Data.GameObjects.ByName("obj_ms_test");
if (obj == null) throw new Exception("obj_ms_test wasn't created by the code import");
obj.Persistent = true;
obj.Visible = true;

var room = Data.GeneralInfo.RoomOrder[0].Resource;
var inst = new UndertaleRoom.GameObject();
inst.InstanceID = Data.GeneralInfo.LastObj++;
inst.ObjectDefinition = obj;
inst.X = 0;
inst.Y = 0;
room.GameObjects.Insert(0, inst);            // first in creation order: the catcher is set up before anything else
if (room.Layers != null && room.Layers.Count > 0)
{
    var layer = room.Layers.FirstOrDefault(l => l.LayerType == UndertaleRoom.LayerType.Instances);
    if (layer == null)
    {
        layer = new UndertaleRoom.Layer();
        layer.LayerName = Data.Strings.MakeString("ms_test_layer");
        layer.LayerId = (uint)(room.Layers.Select(l => (long)l.LayerId).DefaultIfEmpty(0).Max() + 1);
        layer.LayerType = UndertaleRoom.LayerType.Instances;
        layer.LayerDepth = -16000;
        layer.Data = new UndertaleRoom.Layer.LayerInstancesData();
        room.Layers.Add(layer);
    }
    layer.InstancesData.Instances.Insert(0, inst);
}
ScriptMessage($"Mod Studio: test hook added to room {room.Name.Content} (GMS 2.3+: {v23})");
