'use strict';

// The bridge app's bundle checks (check-bundle.cjs), for the NAC page, plus:
// - no "</script" anywhere: the bridge app writes the page into the iframe in a <script>;
// - at most 128 KiB.
// Then writes dist/nac-page.json: the page's size and ID (as nacpage.json gives them) and a
// hash of the sources, so the USB package builder can refuse a page older than its sources
// (tools/nac_page.py computes the same hash), and copies the page into nac_files.
var fs = require('fs');
var path = require('path');
var crypto = require('crypto');
var acorn = require('acorn');

var LIMIT = 128 * 1024;
var dist = path.join(__dirname, 'dist');
var page = fs.readFileSync(path.join(dist, 'nac-page.js'));
var source = page.toString('utf8');
var assets = fs.readdirSync(dist).filter(function (name) { return /\.(?:js|css)$/.test(name); });
if (assets.length !== 1 || assets[0] !== 'nac-page.js') {
    throw new Error('The page must be one script, with no external CSS or split chunks: ' + assets.join(', '));
}
if (page.length > LIMIT) { throw new Error('The page is ' + page.length + ' bytes, over the 128 KiB limit.'); }
if (/[^\x09\x0a\x0d\x20-\x7e]/.test(source)) { throw new Error('The page must be printable ASCII.'); }
if (/<\/script/i.test(source)) { throw new Error('The page contains "</script", which would end its <script> element.'); }
if (/sourceMappingURL/.test(source)) { throw new Error('Unexpected external source map.'); }
var tree = acorn.parse(source, {ecmaVersion: 5, sourceType: 'script'});
(function inspect(node) {
    if (!node || typeof node !== 'object') { return; }
    if ((node.type === 'Identifier' && /^(XMLHttpRequest|fetch|importScripts|eval)$/.test(node.name)) ||
        (node.type === 'MemberExpression' && !node.computed && /^(XMLHttpRequest|fetch)$/.test(node.property.name))) {
        throw new Error('Not allowed in the page: ' + (node.name || node.property.name));
    }
    Object.keys(node).forEach(function (key) {
        var value = node[key];
        if (Array.isArray(value)) { value.forEach(inspect); } else if (value && typeof value === 'object') { inspect(value); }
    });
})(tree);

// The files the page is built from, line endings normalized (as nac_src/manifest.json does).
function sources() {
    var out = ['package.json', 'package-lock.json', 'webpack.config.js', 'check-page.cjs'];
    (function walk(dir) {
        fs.readdirSync(path.join(__dirname, dir)).sort().forEach(function (name) {
            var rel = dir + '/' + name;
            if (fs.statSync(path.join(__dirname, rel)).isDirectory()) { walk(rel); } else { out.push(rel); }
        });
    })('src');
    return out;
}
function sourceHash() {
    var hash = crypto.createHash('sha256');
    sources().forEach(function (rel) {
        hash.update(rel + '\0');
        hash.update(fs.readFileSync(path.join(__dirname, rel)).toString('binary').replace(/\r\n/g, '\n'), 'binary');
        hash.update('\0');
    });
    return hash.digest('hex');
}
var info = {
    size: page.length,
    id: crypto.createHash('sha256').update(page).digest('hex').slice(0, 32),
    source_sha256: sourceHash()
};
fs.writeFileSync(path.join(dist, 'nac-page.json'), JSON.stringify(info, null, 2) + '\n');
// The copy the manager installs and the USB package builder packs, with the other NAC files
// (as tools/build_nac.py puts the programs there). tools/nac_page.py checks it matches.
var installed = path.join(__dirname, '..', 'src', 'nac_manager', 'nac_files', 'Data', 'mnt-wt', 'custom', 'share',
    'appserver', 'nac-page.js');
fs.mkdirSync(path.dirname(installed), {recursive: true});
fs.writeFileSync(installed, page);
console.log('NAC page: ' + page.length + ' bytes, id ' + info.id + '; ES5, ASCII, </script and size checks passed.');
