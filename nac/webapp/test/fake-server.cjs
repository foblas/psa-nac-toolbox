'use strict';

// A fake nac-appserver behind window.WebSocket: one request per socket, answered later.
function fakeServer(w, data) {
    const server = {data, requests: [], fail: null, drives: [],
        copy: {state: 'idle', drive: '', files: 0, bytes: 0, folder: '', error: ''}};
    function Socket(url) {
        this.url = url;
        this.readyState = 0;
        setTimeout(() => { this.readyState = 1; if (this.onopen) { this.onopen({}); } }, 5);
    }
    Socket.prototype.send = function (text) {
        const request = JSON.parse(text);
        server.requests.push(request);
        let reply;
        if (server.fail && (!server.failKey || (request.data && request.data.key === server.failKey))) {
            reply = {ok: false, error: server.fail};
        } else if (request.path === 'settings.json' && request.method === 'GET') {
            reply = {ok: true, data: server.data};
        } else if (request.path === 'settings.json' && request.method === 'POST') {
            const d = request.data;
            const app = server.data.apps.filter(a => a.app === d.app)[0];
            const s = app && app.settings && app.settings.filter(x => x.key === d.key)[0];
            if (!s) {
                reply = {ok: false, error: 'unknown setting ' + d.key};
            } else if (s.type === 'int' && (d.value < s.min || d.value > s.max)) {
                reply = {ok: false, error: d.key + ': out of range ' + s.min + '..' + s.max};
            } else {
                s.value = d.value;
                reply = {ok: true, data: {app: d.app, key: d.key, value: d.value,
                    applied: app.apply === 'restart' ? 'restarting' : 'reloaded'}};
            }
        } else if (request.path === 'phone.json' && server.phone) {
            // GET phone.json: what the App service view shows as a QR code (an older service relays it)
            reply = {ok: true, data: server.phone};
        } else if (request.path === 'logs.json') {
            if (request.method === 'POST') {
                server.copy = {state: 'copying', drive: request.data.drive, files: 0, bytes: 0, folder: '', error: ''};
            }
            reply = {ok: true, data: {api: 1, drives: server.drives, copy: server.copy}};
        } else {
            reply = {ok: false, error: 'bridge-offline'};
        }
        setTimeout(() => { if (this.onmessage) { this.onmessage({data: JSON.stringify(reply)}); } }, 5);
    };
    Socket.prototype.close = function () { this.readyState = 3; };
    w.WebSocket = Socket;
    return server;
}

module.exports = fakeServer;
