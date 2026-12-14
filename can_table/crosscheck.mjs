// Feeds the C++ side's frames (crosscheck.cpp's output) to the JavaScript decoder
// and compares the carstate.json fields after every frame.
//
//   node crosscheck.mjs cases.json [--expect Field,Field...]
//
// Exit 0 when the only fields that differ are the --expect ones (and each of
// those does differ somewhere), 1 otherwise. A field missing on one side has
// its default (a new CarState's value; the C++ side lists only changed fields).
import { readFileSync } from 'node:fs';
import { createCanDecoder } from './decoder.js';

const args = process.argv.slice(2);
const input = JSON.parse(readFileSync(args[0], 'utf8'));
const cases = input.cases;
const defaults = input.defaults;
const expectAt = args.indexOf('--expect');
const expected = expectAt >= 0 && args[expectAt + 1] ? args[expectAt + 1].split(',') : [];
const table = JSON.parse(readFileSync(new URL('./aee2010.json', import.meta.url), 'utf8'));

const decoder = createCanDecoder(table);
const diffs = {};
for (let n = 0; n < cases.length; n++) {
    const [id, hex, cpp] = cases[n];
    decoder.feedHex(id, hex);
    const js = decoder.values();
    const names = {};
    for (const k in cpp) { names[k] = 1; }
    for (const k in js) { names[k] = 1; }
    for (const name in names) {
        const a = String(typeof cpp[name] === 'undefined' ? defaults[name] : cpp[name]);
        const b = String(typeof js[name] === 'undefined' ? defaults[name] : js[name]);
        if (a !== b) {
            if (!diffs[name]) { diffs[name] = { count: 0, first: n, id, hex, cpp: a, js: b }; }
            diffs[name].count++;
        }
    }
}

let ok = true;
console.log(`${cases.length} frames, ${decoder.frames()} decoded`);
for (const name in diffs) {
    const d = diffs[name];
    const known = expected.indexOf(name) >= 0;
    ok = ok && known;
    console.log(`${known ? 'expected' : 'DIFFERS '} ${name}: ${d.count} frames, first #${d.first} ${d.id} ${d.hex}: C++ ${d.cpp}, JS ${d.js}`);
}
for (const name of expected) {
    if (!diffs[name]) { ok = false; console.log(`expected a difference in ${name}, found none`); }
}
console.log(ok ? 'OK' : 'FAILED');
process.exit(ok ? 0 : 1);
