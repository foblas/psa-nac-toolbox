'use strict';

// The bridge app's build (PSAVanCanBridgeNext webapp/app/webpack.config.js), for one
// self-starting page: dist/nac-page.js, ES5, styles inside, no split chunks.
var path = require('path');
var webpack = require('webpack');
var TerserPlugin = require('terser-webpack-plugin');

module.exports = {
    mode: 'production',
    target: ['web', 'es5'],
    entry: path.join(__dirname, 'src/index.jsx'),
    devtool: false,
    output: {
        path: path.join(__dirname, 'dist'),
        filename: 'nac-page.js',
        library: {name: 'NacPage', type: 'var'},
        iife: true,
        environment: {
            arrowFunction: false,
            const: false,
            destructuring: false,
            dynamicImport: false,
            forOf: false,
            module: false
        }
    },
    resolve: {
        extensions: ['.js', '.jsx'],
        alias: {
            // Hooks and render from Preact core (src/react.js), not preact/compat.
            'react$': path.join(__dirname, 'src/react.js'),
            'react-dom$': path.join(__dirname, 'src/react.js')
        }
    },
    module: {
        rules: [{
            test: /\.[cm]?jsx?$/,
            use: {
                loader: 'babel-loader',
                options: {
                    babelrc: false,
                    configFile: false,
                    presets: [
                        // loose: no Symbol.iterator helpers; don't spread Sets, strings or NodeLists.
                        ['@babel/preset-env', {targets: {ie: '9'}, modules: false, useBuiltIns: false, loose: true}],
                        ['@babel/preset-react', {runtime: 'classic', pragma: 'h', pragmaFrag: 'Fragment'}]
                    ]
                }
            }
        }]
    },
    plugins: [new webpack.ProvidePlugin({h: ['preact', 'h'], Fragment: ['preact', 'Fragment']})],
    optimization: {
        splitChunks: false,
        runtimeChunk: false,
        minimizer: [new TerserPlugin({terserOptions: {ecma: 5, compress: {passes: 3}, format: {ascii_only: true}}})]
    },
    performance: {hints: false}
};
