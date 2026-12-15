'use strict';

// The built page (dist/nac-page.js) in jsdom, against a fake nac-appserver that answers
// GET and POST settings.json as nac/apps/appserver/src/settings.c does.
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');

const page = fs.readFileSync(path.join(__dirname, '../dist/nac-page.js'), 'utf8');
const tick = (ms) => new Promise(resolve => setTimeout(resolve, ms || 30));

// The NAC's QtWebKit 5.5 has none of these (measured: Promise, Map, Set, Symbol, fetch; and no
// Object.assign: a first bench run lost every change to it). Removed from the page's window,
// so code that needs them fails here and not only on the NAC.
function likeNac(w) {
    ['Promise', 'Map', 'Set', 'WeakMap', 'Symbol', 'fetch', 'Proxy', 'Reflect'].forEach(name => { delete w[name]; });
    w.eval('delete Object.assign; delete Array.from; delete Array.prototype.find; delete Array.prototype.includes;' +
        'delete String.prototype.startsWith; delete Object.entries; delete Object.values;');
}

function swipe() {
    return {app: 'topswipe', version: '3', running: true, title: 'Swipe volume', file: 'etc/topswipe.conf',
        apply: 'reload', settings: [
            {key: 'ENABLED', type: 'bool', label: 'Swipe volume on', default: true, value: true},
            {key: 'AXIS', type: 'enum', label: 'Drag direction', choices: ['x', 'y'], default: 'x', value: 'x'},
            {key: 'ZONE_X0', type: 'int', label: 'Swipe area: left edge (pixels)', min: 0, max: 1919, default: 0,
                value: 1690},
            {key: 'ZONE_X1', type: 'int', label: 'Swipe area: right edge (pixels)', min: 1, max: 1920, default: 1700,
                value: 1700},
            {key: 'ZONE_Y0', type: 'int', label: 'Swipe area: top edge (pixels)', min: 0, max: 719, default: 0,
                value: 0},
            {key: 'ZONE_Y1', type: 'int', label: 'Swipe area: bottom edge (pixels)', min: 1, max: 720, default: 85,
                value: 90},
            {key: 'STEP_PX', type: 'int', label: 'Movement per volume step (pixels)', min: 5, max: 1000, default: 80,
                value: 80}
        ]};
}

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
        if (server.fail) {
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

function open(data, extra) {
    const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', {runScripts: 'outside-only',
        pretendToBeVisual: true});
    const w = dom.window;
    const server = fakeServer(w, data);
    const closed = [];
    w.NacPageManual = true;
    likeNac(w);
    w.eval(page);
    const stop = w.NacPage.start(w.document.body, Object.assign({onClose: () => closed.push(1)}, extra));
    const $ = selector => w.document.querySelector(selector);
    const $$ = selector => Array.from(w.document.querySelectorAll(selector));
    const row = key => $('[data-path="' + key + '"]');
    return {w, server, closed, stop, $, $$, row};
}

async function until(check, label) {
    for (let step = 0; step < 100; step += 1) {
        if (check()) { return; }
        await tick();
    }
    assert.fail('Timed out waiting for ' + label);
}

const DATA = () => ({api: 1, apps: [{app: 'appserver', version: 'manager', running: true, settings: null}, swipe(),
    {app: 'usbupdate', version: '4', running: null, settings: null}],
log: ['NAC USB update, 2026-12-03 11:16:03', 'topswipe: installed 3 (was 2)']});

test('Starts by itself in a page, talking to nac-appserver on 127.0.0.1:18300', async () => {
    const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', {runScripts: 'outside-only'});
    const urls = [];
    dom.window.WebSocket = function (url) { urls.push(url); };
    likeNac(dom.window);
    dom.window.eval(page);
    await tick();
    assert.deepEqual(urls, ['ws://127.0.0.1:18300/?api=1']);
    assert.ok(dom.window.document.querySelector('.nac-app .np'));
    dom.window.close();
});

test('Lists the apps and opens the first with settings; the log has its own entry', async () => {
    const t = open(DATA());
    await until(() => t.row('ENABLED'), 'the settings');
    assert.deepEqual(t.server.requests, [{method: 'GET', path: 'settings.json', data: null}]);
    assert.deepEqual(t.$$('.st-ititle').map(e => e.textContent),
        ['App service' + 'on', 'Swipe volume' + 'on', 'USB updates', 'Logs']);   // "on": running
    assert.match(t.$('.np-head').textContent, /version 3 · running · changes are used at once/);
    assert.match(t.$('[data-testid="np-status"]').textContent, /3 apps/);
    assert.equal(t.row('ZONE_X0').querySelector('input').value, '1690');
    t.$$('.st-item').filter(e => /^Logs/.test(e.textContent))[0].click();
    await tick();
    assert.match(t.$('.np-log').textContent, /topswipe: installed 3 \(was 2\)/);
    t.$$('.st-item').filter(e => /App service/.test(e.textContent))[0].click();
    await tick();
    assert.match(t.$('.st-main').textContent, /no settings to change here/);
    t.stop();
    t.w.close();
});

const KINGSTON = {id: '1234-ABCD', name: 'Kingston DataTraveler', size: 15518924800, free: 14200000000};
const SANDISK = {id: '5678-EF01', name: 'SanDisk Ultra', size: 31000000000, free: 900000};

async function openLogs(drives) {
    const t = open(DATA());
    t.server.drives = drives;
    await until(() => t.row('ENABLED'), 'the settings');
    t.$$('.st-item').filter(e => /^Logs/.test(e.textContent))[0].click();
    await until(() => t.$('.np-btns button'), 'the Logs view');
    await tick(50);
    t.button = () => t.$$('button').filter(e => e.textContent === 'Copy logs to USB')[0];
    t.status = () => t.$('[data-testid="np-copy"]') ? t.$('[data-testid="np-copy"]').textContent : '';
    t.posts = () => t.server.requests.filter(r => r.method === 'POST');
    return t;
}

test('Copies the logs to the only drive at once, and shows how it goes', async () => {
    const t = await openLogs([KINGSTON]);
    t.button().click();
    await until(() => /Copying/.test(t.status()), 'the copy');
    assert.equal(t.$('.np-popup'), null);
    assert.ok(t.button().disabled);
    assert.deepEqual(t.posts(), [{method: 'POST', path: 'logs.json', data: {drive: '1234-ABCD'}}]);
    t.server.copy = {state: 'done', drive: '1234-ABCD', files: 7, bytes: 1300000, folder: 'nac-logs/x', error: ''};
    await until(() => /Copied/.test(t.status()), 'the end');
    assert.equal(t.status(), 'Copied 7 files, 1.3 MB to nac-logs/x. You can remove the drive.');
    assert.ok(!t.button().disabled);
    t.stop();
    t.w.close();
});

test('With several drives a popup asks which one; Cancel copies nothing', async () => {
    const t = await openLogs([KINGSTON, SANDISK]);
    t.button().click();
    await until(() => t.$('.np-popup'), 'the popup');
    assert.deepEqual(t.$$('.np-drive').map(e => e.textContent), [
        'Kingston DataTraveler14.2 GB free of 15.5 GB \u00b7 1234-ABCD',
        'SanDisk Ultra900 kB free of 31 GB \u00b7 5678-EF01']);
    t.$$('.np-popup button').filter(e => e.textContent === 'Cancel')[0].click();
    await tick();
    assert.equal(t.$('.np-popup'), null);
    assert.equal(t.posts().length, 0);
    t.button().click();
    await until(() => t.$('.np-popup'), 'the popup again');
    t.$('[data-drive="5678-EF01"]').click();
    await until(() => /Copying/.test(t.status()), 'the copy');
    assert.equal(t.$('.np-popup'), null);
    assert.deepEqual(t.posts().map(r => r.data), [{drive: '5678-EF01'}]);
    t.server.copy = {state: 'failed', drive: '5678-EF01', files: 0, bytes: 0, folder: '', error: 'Not enough space'};
    await until(() => /Not copied/.test(t.status()), 'the failure');
    assert.equal(t.status(), 'Not copied: Not enough space');
    t.stop();
    t.w.close();
});

test('The Logs view says whether the directions are logged, following the switch', async () => {
    const data = DATA();
    data.apps.push({app: 'aanav', version: '7', running: null, apply: 'restart',
        settings: [{key: 'LOG', type: 'bool', label: 'Log the directions', default: false, value: false}]});
    const t = open(data);
    const go = name => t.$$('.st-item').filter(e => e.textContent.indexOf(name) === 0)[0].click();
    await until(() => t.row('ENABLED'), 'the settings');
    go('Logs');
    await until(() => t.$('[data-testid="np-logging"]'), 'the Logs view');
    assert.match(t.$('[data-testid="np-logging"]').textContent, /aren't being logged/);
    go('Android Auto turns');
    await until(() => t.row('LOG'), 'the switch');
    t.row('LOG').querySelector('[role="switch"]').click();
    await until(() => /Saved/.test(t.row('LOG').textContent), 'LOG saved');
    go('Logs');
    await until(() => t.$('[data-testid="np-logging"]'), 'the Logs view again');
    assert.match(t.$('[data-testid="np-logging"]').textContent, /are being logged, with the\s+streets/);
    t.stop();
    t.w.close();
});

test('Without a drive it says what to plug in', async () => {
    const t = await openLogs([]);
    t.button().click();
    await until(() => /FAT32/.test(t.status()), 'the hint');
    assert.equal(t.posts().length, 0);
    t.stop();
    t.w.close();
});

test('Shows App service status without controls and still opens the first editable app', async () => {
    const data = DATA();
    data.apps[0].settings = [
        {key: 'WEBSOCKET', type: 'status', label: 'ELM327 WebSocket port', value: '8765'},
        {key: 'PIN', type: 'status', label: 'ELM327 Bluetooth PIN', value: 'Custom PIN'}
    ];
    const t = open(data);
    try {
        await until(() => t.row('ENABLED'), 'editable settings');
        t.$$('.st-item').filter(e => /App service/.test(e.textContent))[0].click();
        await until(() => t.row('WEBSOCKET'), 'App service status');
        assert.match(t.$('.np-head').textContent, /read-only/);
        assert.match(t.row('WEBSOCKET').textContent, /8765/);
        assert.match(t.row('PIN').textContent, /Custom PIN/);
        assert.equal(t.$('.st-main button, .st-main input'), null);
        assert.deepEqual(t.server.requests.map(request => request.method), ['GET']);
    } finally {
        t.stop();
        t.w.close();
    }
});

test('Shows Android Auto turns settings and saves switches through the settings API', async () => {
    const data = DATA();
    const settings = [['ENABLED', true], ['START', false], ['TURN_IMAGE', true], ['CLUSTER', false],
        ['STREET_MAP', true]].map(([key, value]) => ({key, value, default: value, type: 'bool', label: key}));
    data.apps.push({app: 'aanav', version: 'manager', running: false, apply: 'restart', settings});
    const t = open(data);
    try {
        // Wait for the wide layout's initial selection before switching apps.
        await until(() => t.row('ZONE_X0'), 'initial Swipe volume settings');
        t.$$('.st-item').filter(e => /Android Auto turns/.test(e.textContent))[0].click();
        await until(() => t.row('CLUSTER'), 'Android Auto turns settings');
        assert.deepEqual(t.$$('[role="switch"]').map(e => e.id), settings.map(s => 'np-aanav-' + s.key));
        assert.equal(t.$('.np-head').textContent, 'installed by the manager · changes may restart the app');
        t.row('CLUSTER').querySelector('[role="switch"]').click();
        await until(() => /Saved, applying changes/.test(t.row('CLUSTER').textContent), 'CLUSTER saved');
        assert.deepEqual(t.server.requests[1], {method: 'POST', path: 'settings.json',
            data: {app: 'aanav', key: 'CLUSTER', value: true}});
    } finally {
        t.stop();
        t.w.close();
    }
});

test('A switch and a choice are saved at once; steps are saved once, after the last tap', async () => {
    const t = open(DATA());
    await until(() => t.row('ENABLED'), 'the settings');
    t.row('ENABLED').querySelector('[role="switch"]').click();
    await until(() => /Saved, in use now/.test(t.row('ENABLED').textContent), 'ENABLED saved');
    assert.deepEqual(t.server.requests[1], {method: 'POST', path: 'settings.json',
        data: {app: 'topswipe', key: 'ENABLED', value: false}});
    t.row('AXIS').querySelectorAll('button')[1].click();
    await until(() => /Saved/.test(t.row('AXIS').textContent), 'AXIS saved');
    assert.deepEqual(t.server.requests[2].data, {app: 'topswipe', key: 'AXIS', value: 'y'});

    const plus = t.row('STEP_PX').querySelector('[aria-label^="Increase"]');
    plus.click(); plus.click(); plus.click();       // in one instant, before a re-render (as on the NAC)
    await tick(100);
    assert.equal(t.server.requests.length, 3, 'nothing sent while tapping');
    assert.equal(t.row('STEP_PX').querySelector('input').value, '95');
    assert.match(t.row('STEP_PX').textContent, /Saving/);
    await until(() => /Saved, in use now/.test(t.row('STEP_PX').textContent), 'STEP_PX saved');
    assert.deepEqual(t.server.requests.slice(3).map(r => r.data), [{app: 'topswipe', key: 'STEP_PX', value: 95}]);
    t.stop();
    t.w.close();
});

test('The swipe area edges cannot cross, and a typed number must fit', async () => {
    const t = open(DATA());
    await until(() => t.row('ZONE_X0'), 'the settings');
    const plus = t.row('ZONE_X0').querySelector('[aria-label^="Increase"]');
    assert.ok(!plus.disabled);
    plus.click();                                   // 1690 + 10 would reach 1700: stops at 1699
    await tick();
    assert.equal(t.row('ZONE_X0').querySelector('input').value, '1699');
    assert.ok(plus.disabled);
    assert.match(t.row('ZONE_X0').textContent, /0 to 1699 \(keeps the area from crossing\)/);
    const input = t.row('STEP_PX').querySelector('input');
    input.value = '4';
    input.dispatchEvent(new t.w.Event('input', {bubbles: true}));
    await tick();
    assert.match(t.row('STEP_PX').querySelector('.st-tip').className, /st-bad/);
    assert.match(t.row('STEP_PX').textContent, /Must be 5 to 1000/);
    await until(() => t.server.requests.length === 2, 'ZONE_X0 saved');
    await tick(1000);
    assert.deepEqual(t.server.requests.slice(1).map(r => r.data), [{app: 'topswipe', key: 'ZONE_X0', value: 1699}]);
    t.stop();
    t.w.close();
});

test('Swipe volume shows its area on a drawing of the screen, following the edges as they change', async () => {
    const t = open(DATA());
    await until(() => t.row('ZONE_X0'), 'the settings');
    const zone = () => t.$('[data-testid="np-zone"]');
    const area = () => t.$('[data-testid="np-zone"] .np-area');
    assert.equal(area().style.left, '88.021%');     // 1690 of 1920
    assert.equal(area().style.width, '0.521%');     // 10 pixels
    assert.equal(area().style.top, '0%');
    assert.equal(area().style.height, '12.5%');     // 90 of 720
    assert.match(zone().textContent, /left and right .* 10 x 90 pixels, from 1690,0 to 1700,90/);
    t.row('ZONE_X0').querySelector('[aria-label^="Decrease"]').click();
    await tick();
    assert.equal(area().style.width, '1.042%');     // 20 pixels, before the save
    t.row('ENABLED').querySelector('button').click();
    await tick();
    assert.match(area().className, /np-off/);
    assert.match(zone().textContent, /^Off\. /);
    t.$$('.st-item').filter(e => /App service/.test(e.textContent))[0].click();
    await tick();
    assert.equal(zone(), null);  // only Swipe volume has one
    t.stop();
    t.w.close();
});

test('A refused save is shown on its row', async () => {
    const t = open(DATA());
    await until(() => t.row('ENABLED'), 'the settings');
    t.server.fail = 'no space left';
    t.row('ENABLED').querySelector('[role="switch"]').click();
    await until(() => /Not saved: no space left/.test(t.row('ENABLED').textContent), 'the refusal');
    t.stop();
    t.w.close();
});

test('An older App service (no settings.json, or another API) gets the update notice', async () => {
    let t = open({api: 2, apps: []});
    await until(() => t.$('.np-note'), 'the notice');
    assert.match(t.$('.np-note').textContent, /needs settings API 1, the App service has 2.*update it/);
    t.stop();
    t.w.close();
    t = open(DATA());
    t.server.fail = 'bridge-offline';                 // an older service relays settings.json to the bridge
    await until(() => t.$('.np-note'), 'the notice');
    assert.match(t.$('.np-note').textContent, /bridge-offline/);
    t.server.fail = null;
    t.$$('.np-note button')[0].click();
    await until(() => t.row('ENABLED'), 'the settings after Try again');
    t.stop();
    t.w.close();
});

test('Back closes the page; the posted ambience colours the page', async () => {
    const t = open(DATA());
    await until(() => t.row('ENABLED'), 'the settings');
    const css = () => t.$('style').textContent;
    assert.ok(css().indexOf('#2f7fc4') !== -1);
    t.w.dispatchEvent(new t.w.MessageEvent('message', {data: {type: 'nac-open',
        theme: {fill: '#aa2222', bright: '#ff4444', text: '#ffb0b0', dim: '#4a2a2f', chip: '#38242a'}}}));
    await tick();
    assert.ok(css().indexOf('#aa2222') !== -1 && css().indexOf('#2f7fc4') === -1);
    t.w.dispatchEvent(new t.w.MessageEvent('message', {data: {type: 'nac-theme', theme: {fill: 'javascript:'}}}));
    await tick();
    assert.ok(css().indexOf('#2f7fc4') !== -1, 'an invalid palette: the default');
    t.$('.st-back').click();
    assert.deepEqual(t.closed, [1]);
    t.stop();
    t.w.close();
});

test('Without a parent, Back posts nothing and reloads; in an iframe it posts nac-close', async () => {
    const dom = new JSDOM('<!DOCTYPE html><html><body><iframe></iframe></body></html>', {runScripts: 'outside-only'});
    const frame = dom.window.document.querySelector('iframe').contentWindow;
    const posted = [];
    dom.window.addEventListener('message', event => posted.push(event.data));
    fakeServer(frame, DATA());
    likeNac(frame);
    frame.eval(page);
    await until(() => frame.document.querySelector('.st-back'), 'the page in the iframe');
    frame.document.querySelector('.st-back').click();
    await tick();
    assert.deepEqual(posted, ['nac-close']);
    dom.window.close();
});
