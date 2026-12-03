'use strict';

// Compares the copies in src/shared/ with a bridge checkout (line endings ignored):
//     npm run check-shared -- C:\path\to\PSAVanCanBridgeNext
// Without an argument it uses BRIDGE_CHECKOUT, else says there is nothing to compare with.
var fs = require('fs');
var path = require('path');

var shared = path.join(__dirname, 'src', 'shared');
var list = JSON.parse(fs.readFileSync(path.join(shared, 'SHARED.json'), 'utf8'));
var root = process.argv[2] || process.env.BRIDGE_CHECKOUT;
if (!root) {
    console.log('No bridge checkout given (npm run check-shared -- <path>): nothing compared.');
    process.exit(0);
}
var src = path.join(root, 'webapp', 'app', 'src');
var text = function (file) { return fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n'); };
var differ = Object.keys(list.files).filter(function (name) {
    var theirs = path.join(src, list.files[name]);
    if (!fs.existsSync(theirs)) { console.log('missing in the bridge: ' + list.files[name]); return true; }
    var same = text(path.join(shared, name)) === text(theirs);
    console.log((same ? 'same     ' : 'DIFFERS  ') + name + '  <-  ' + list.files[name]);
    return !same;
});
if (differ.length) {
    console.log(differ.length + ' of the copies differ from the bridge (copied at ' + list.bridge_commit +
        '): copy them over, rebuild and test the page.');
    process.exit(1);
}
console.log('All copies match the bridge checkout.');
