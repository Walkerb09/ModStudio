const fs = require('fs'); const vm = require('vm');
const [,, file, mode] = process.argv;
let now = 1000;
const written = {};
const vars = {HP: 10}, sw = {Go: false};
const other = {getInfo: c => c === 'name' ? 'Buggy' : null,
  update: function() { if (mode === 'crash' && now > 4000) { null.x(); } }};
const ctx = {
  Date: {now: () => now}, Math, JSON, String, Number, Array, Object, Error,
  jsb: {fileUtils: {writeStringToFile: (t, p) => { written[p.split('/').pop()] = t; return true; }, getWritablePath: () => '/w/'}},
  Agtk: {plugins: [other], sceneInstances: {getCurrent: () => ({sceneId: now > 6000 ? 2 : 1})},
         scenes: {get: id => ({name: id === 2 ? 'GameOver' : 'Title'})},
         variables: {getIdByName: n => n, get: id => (id in vars) ? {getValue: () => vars[id], setValue: v => vars[id] = v} : null},
         switches: {getIdByName: n => n, get: id => (id in sw) ? {getValue: () => sw[id], setValue: v => sw[id] = v} : null}}
};
const P = vm.runInNewContext(fs.readFileSync(file, 'utf8'), ctx);
ctx.Agtk.plugins.push(P);
P.initialize();
for (let i = 0; i < 60 * 40 && !written['ms_test_result.txt']; i++) {
  now += 1000 / 60;
  P.update(1 / 60);
  for (const p of ctx.Agtk.plugins) if (p !== P && p.update) { try { p.update(); } catch (e) {} }
}
console.log(JSON.stringify({result: written['ms_test_result.txt'] || null, keys: Object.keys(written).filter(k => k.startsWith('ms_test_keys')).map(k => written[k]),
  beat: !!written['ms_test_beat.txt'], hp: vars.HP}));
