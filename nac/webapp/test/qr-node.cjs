'use strict';
// src/qr.js for the CommonJS tests: compiled with the page's Babel settings.
const fs = require('node:fs');
const path = require('node:path');
const code = require('@babel/core').transformSync(fs.readFileSync(path.join(__dirname, '../src/qr.js'), 'utf8'), {
    presets: [['@babel/preset-env', {modules: 'commonjs'}]], filename: 'qr.js', babelrc: false, configFile: false
}).code;
const module_ = {exports: {}};
new Function('module', 'exports', code)(module_, module_.exports);
module.exports = module_.exports;
