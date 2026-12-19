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

const fakeServer = require('./fake-server.cjs');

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

async function go(t, ...keys) {
    for (const key of keys) {
        const selector = key === 'back' ? '.st-back' : key === 'apply' ? '.st-acts .st-primary' :
            key === 'action' ? '.st-acts button:last-child' : '[data-key="' + key + '"]';
        await until(() => t.$(selector), key);
        t.$(selector).click();
        await tick();
    }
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
    await until(() => urls.length, 'the initial settings request');
    assert.deepEqual(urls, ['ws://127.0.0.1:18300/?api=1']);
    assert.ok(dom.window.document.querySelector('.nac-app .np'));
    dom.window.close();
});

test('Home lists installed apps and logs, with separate in-app Back and Home actions', async () => {
    const t = open(DATA());
    await until(() => t.$('.np-tiles'), 'the home screen');
    assert.ok(t.$('.st-acts .st-refresh svg.st-i-refresh path'));
    assert.deepEqual(t.server.requests, [{method: 'GET', path: 'settings.json', data: null}]);
    assert.deepEqual(t.$$('.st-ititle').map(e => e.textContent),
        ['Swipe volume', 'USB updates', 'Logs', 'App service']);
    assert.match(t.$('[data-testid="np-status"]').textContent, /3 apps/);
    await go(t, 'topswipe');
    assert.match(t.$('.np-caption').textContent, /Custom area/);
    assert.match(t.$('[data-testid="np-status"]').textContent, /version 3/);
    await go(t, '#zone', '#bounds');
    assert.equal(t.row('ZONE_X0').querySelector('input').value, '1690');
    await go(t, 'back', 'back', 'back');
    assert.deepEqual(t.closed, []);
    await go(t, '#log');
    await tick();
    assert.match(t.$('.np-log').textContent, /topswipe: installed 3 \(was 2\)/);
    await go(t, 'action', 'appserver');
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
    await go(t, '#log');
    await until(() => t.$('.np-btns button'), 'the Logs view');
    await tick(50);
    t.button = () => t.$$('button').filter(e => e.textContent === 'Copy logs to USB')[0];
    t.status = () => t.$('[data-testid="np-copy"]') ? t.$('[data-testid="np-copy"]').textContent : '';
    t.posts = () => t.server.requests.filter(r => r.method === 'POST');
    return t;
}

test('On a phone the Logs view also offers the download; on the NAC it does not', async () => {
    const t = await openLogs([KINGSTON]);
    assert.equal(t.$('[data-testid="np-download"]'), null);
    t.w.close();
    const phone = open(DATA(), {phone: 'http://192.168.100.29:18303/'});
    await go(phone, '#log');
    await until(() => phone.$('[data-testid="np-download"]'), 'the download on a phone');
    assert.deepEqual(phone.$$('button').map(e => e.textContent).filter(text => /logs/.test(text)),
        ['Download logs', 'Copy logs to USB']);
    phone.w.close();
});

// The phone launcher's NAC_HTTP (nac-page.html): each request waits in sent until answered.
function fakeHttp() {
    const sent = [];
    function http(method, url, body, done) {
        sent.push({method, url, body, answer: (status, reply) => done(status, JSON.stringify(reply))});
        return () => {};
    }
    return {sent, http};
}

async function choose(t, name) {
    const input = t.$('[data-testid="np-upload-file"]');
    Object.defineProperty(input, 'files', {value: [{name}], configurable: true});
    input.dispatchEvent(new t.w.Event('change'));
    await tick();
}

test('On a phone the USB updates view sends an update and shows how the install goes', async () => {
    const {sent, http} = fakeHttp();
    const t = open(DATA(), {phone: 'http://192.168.100.29:18303/', http});
    await go(t, 'usbupdate');
    await until(() => t.$('[data-testid="np-upload"]'), 'the upload on a phone');
    assert.equal(t.$('[data-testid="np-upload"] h2').textContent, 'Install an update from this device');
    const status = () => t.$('[data-testid="np-upload-status"]').textContent;

    await choose(t, 'nac-release-21 (1).tar.gz');
    assert.match(status(), /isn't a NAC update file/);
    assert.equal(sent.length, 0);

    await choose(t, 'nac-update-topswipe-2.tar.gz');
    assert.match(t.$('[data-testid="np-upload-ask"]').textContent, /topswipe 2 is older than what is installed \(topswipe: 3\)/);
    t.$$('button').filter(e => e.textContent === 'Cancel')[0].click();
    await tick();
    assert.equal(t.$('[data-testid="np-upload-ask"]'), null);
    assert.equal(sent.length, 0);

    await choose(t, 'nac-update-topswipe-4.tar.gz');
    assert.equal(sent.length, 1);
    assert.equal(sent[0].method, 'POST');
    assert.equal(sent[0].url, 'http://192.168.100.29:18303/update/nac-update-topswipe-4.tar.gz');
    assert.equal(sent[0].body.name, 'nac-update-topswipe-4.tar.gz');
    const loads = t.server.requests.length;
    sent[0].answer(200, {ok: true, job: 'job-phone-1-1'});
    await tick();
    assert.equal(sent[1].method, 'GET');
    assert.equal(sent[1].url, 'http://192.168.100.29:18303/update/job-phone-1-1');
    sent[1].answer(200, {ok: true, state: 'installing', result: ''});
    await tick();
    assert.equal(status(), 'Installing...');
    await tick(2100);
    sent[2].answer(200, {ok: true, state: 'done', result: 'NAC manager package update, 2026-12-18 20:00:00\n' +
        'topswipe: installed 4 (was 3)\n'});
    await until(() => t.server.requests.length > loads, 'the settings read again');
    await until(() => t.$('[data-testid="np-upload-status"]'), 'the result');
    assert.equal(status(), 'Installed.');
    t.w.close();
});

test('A refused upload says why, and the NAC page itself has no upload', async () => {
    const {sent, http} = fakeHttp();
    const t = open(DATA(), {phone: 'http://192.168.100.29:18303/', http});
    await go(t, 'usbupdate');
    await until(() => t.$('[data-testid="np-upload"]'), 'the upload on a phone');
    await choose(t, 'nac-release-30.tar.gz');
    sent[0].answer(507, {ok: false, error: 'Not enough free space on the NAC'});
    await tick();
    assert.equal(t.$('[data-testid="np-upload-status"]').textContent, 'Not sent: Not enough free space on the NAC');
    t.w.close();

    const nac = open(DATA());
    await go(nac, 'usbupdate');
    await tick(50);
    assert.equal(nac.$('[data-testid="np-upload"]'), null);
    nac.w.close();
});

test('The download address follows the phone launcher\'s endpoint', () => {
    const w = new JSDOM('', {runScripts: 'outside-only'}).window;
    w.NacPageManual = true;
    w.eval(page);
    assert.equal(w.NacPage.logsUrl('ws://192.168.100.29:18303/'), 'http://192.168.100.29:18303/logs.zip');
    assert.equal(w.NacPage.logsUrl('ws://10.0.0.2:18303'), 'http://10.0.0.2:18303/logs.zip');
    assert.equal(w.NacPage.logsUrl(undefined), null);
    assert.equal(w.NacPage.logsUrl('ws://127.0.0.1:18300/'), null);
    w.close();
});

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
    await go(t, '#log');
    await until(() => t.$('[data-testid="np-logging"]'), 'the Logs view');
    assert.match(t.$('[data-testid="np-logging"]').textContent, /aren't being recorded/);
    await go(t, 'action', 'aanav', '#guidance');
    await until(() => t.row('LOG'), 'the switch');
    t.row('LOG').querySelector('[role="switch"]').click();
    await go(t, 'apply');
    await until(() => t.row('LOG') && /Saved/.test(t.row('LOG').textContent), 'LOG saved');
    await go(t, 'action', '#log');
    await until(() => t.$('[data-testid="np-logging"]'), 'the Logs view again');
    assert.match(t.$('[data-testid="np-logging"]').textContent, /are being recorded, with the\s+streets/);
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

test('App service keeps remote access pending until Apply and never writes ELM327 status', async () => {
    const data = DATA();
    data.apps[0].settings = [
        {key: 'PHONE', type: 'bool', label: 'Remote access', value: true, default: false},
        {key: 'ADAPTER', type: 'status', label: 'ELM327 Bluetooth adapter', value: 'Automatic'}
    ];
    const t = open(data, {phone: 'http://toolbox.test/'});
    try {
        await go(t, 'appserver');
        const posts = () => t.server.requests.filter(r => r.method === 'POST').map(r => r.data);
        assert.equal(t.row('ADAPTER').querySelector('button,input'), null);
        t.row('PHONE').click();
        await until(() => t.$('.np-access [role="alert"]'), 'remote lockout warning');
        assert.deepEqual(posts(), []);
        await go(t, 'apply');
        await until(() => !t.$('.st-acts .st-primary'), 'access saved');
        assert.deepEqual(posts(), [{app: 'appserver', key: 'PHONE', value: false}]);
    } finally {
        t.stop();
        t.w.close();
    }
});

test('On the NAC the App service view shows a QR code of the phone address, following the setting', async () => {
    const {qrCode} = require('./qr-node.cjs');
    const data = DATA();
    data.apps[0].settings = [{key: 'PHONE', type: 'bool', label: 'Phone and PC access', value: false, default: false}];
    const t = open(data);
    t.server.phone = {on: false, address: '192.168.100.29', url: 'http://192.168.100.29:18303/'};
    const note = () => t.$('[data-testid="np-qr"]');
    try {
        await go(t, 'appserver');
        await until(note, 'the QR note');
        assert.match(note().textContent, /Switch on Phone and PC access above/);
        assert.equal(t.$('svg.np-qr'), null);
        t.server.phone.on = true;
        t.row('PHONE').querySelector('[role="switch"]').click();
        await go(t, 'apply');
        await until(() => t.$('svg.np-qr'), 'the QR code once it is on');
        assert.equal(t.$('[data-testid="np-qr-url"]').textContent, 'http://192.168.100.29:18303/');
        // the drawing is the code for that address: one 1x1 square per dark module, inside the quiet zone
        const code = qrCode('http://192.168.100.29:18303/');
        const squares = t.$('svg.np-qr path').getAttribute('d').match(/M\d+ \d+/g);
        let dark = 0;
        for (let y = 0; y < code.size; y++) { for (let x = 0; x < code.size; x++) { if (code.dark(x, y)) { dark++; } } }
        assert.equal(squares.length, dark);
        assert.equal(squares[0], 'M4 4');
        assert.equal(t.$('svg.np-qr').getAttribute('viewBox'), '0 0 ' + (code.size + 8) + ' ' + (code.size + 8));
    } finally {
        t.stop();
        t.w.close();
    }
});

test('The NAC gets its up/down buttons when the QR code makes the App service view overflow', async () => {
    const data = DATA();
    data.apps[0].settings = [{key: 'PHONE', type: 'bool', label: 'Phone and PC access', value: true, default: false}];
    const t = open(data);
    t.server.phone = {on: true, address: '192.168.100.29', url: 'http://192.168.100.29:18303/'};
    // jsdom has no layout: the content is 300 px high, 800 px with the QR code, in a 400 px view
    const proto = t.w.HTMLElement.prototype;
    const isBody = el => el.className === 'sc-body' && el.parentNode.parentNode.className === 'st-main';
    Object.defineProperty(proto, 'clientHeight', {configurable: true, get() { return isBody(this) ? 400 : 0; }});
    Object.defineProperty(proto, 'scrollHeight', {configurable: true,
        get() { return isBody(this) ? (this.querySelector('svg.np-qr') ? 800 : 300) : 0; }});
    try {
        await go(t, 'appserver');
        await until(() => t.$('svg.np-qr'), 'the QR code');
        await until(() => t.$('.st-main .sc-rail'), 'the scroll buttons');
        const down = t.$('.st-main .sc-down');
        assert.equal(down.disabled, false);
        assert.equal(t.$('.st-main .sc-up').disabled, true);
    } finally {
        t.stop();
        t.w.close();
    }
});

test('No QR code without Wi-Fi, on a phone or from an older App service', async () => {
    const withAccess = () => {
        const data = DATA();
        data.apps[0].settings = [{key: 'PHONE', type: 'bool', label: 'Phone and PC access', value: true, default: false}];
        return data;
    };
    const t = open(withAccess());
    t.server.phone = {on: true, address: null, url: null};
    try {
        await go(t, 'appserver');
        await until(() => t.$('[data-testid="np-qr"]'), 'the QR note');
        assert.match(t.$('[data-testid="np-qr"]').textContent, /isn't connected to a Wi-Fi network/);
        assert.equal(t.$('svg.np-qr'), null);
    } finally { t.stop(); t.w.close(); }
    for (const extra of [{phone: 'http://192.168.100.29:18303/'}, {}]) {
        const p = open(withAccess(), extra);
        if (extra.phone) { p.server.phone = {on: true, address: '192.168.100.29', url: 'http://192.168.100.29:18303/'}; }
        try {
            await go(p, 'appserver');
            await until(() => p.$('.np-access'), 'the App service view');
            await tick(100);
            assert.equal(p.$('[data-testid="np-qr"]'), null);
        } finally { p.stop(); p.w.close(); }
    }
});

test('Shows App service status without controls', async () => {
    const data = DATA();
    data.apps[0].settings = [
        {key: 'WEBSOCKET', type: 'status', label: 'ELM327 WebSocket port', value: '8765'},
        {key: 'PIN', type: 'status', label: 'ELM327 Bluetooth PIN', value: 'Custom PIN'}
    ];
    const t = open(data);
    try {
        await go(t, 'appserver');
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

test('Navigation groups only installed settings and keeps unknown options reachable', async () => {
    const data = DATA();
    data.apps.push({app: 'aanav', settings: ['ENABLED', 'LOG', 'EXTRA'].map(key =>
        ({key, value: false, default: false, type: 'bool', label: key}))});
    const t = open(data);
    try {
        await go(t, 'aanav', '#guidance');
        assert.deepEqual(t.$$('.np-guidance h2').map(el => el.textContent), ['Diagnostics', 'Other settings']);
        assert.ok(t.row('EXTRA').querySelector('[role="switch"]'));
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
        await go(t, 'aanav');
        await until(() => t.row('CLUSTER'), 'Android Auto turns settings');
        const primary = t.$$('[role="switch"]').map(e => e.id);
        await go(t, '#guidance');
        assert.deepEqual(primary.concat(t.$$('[role="switch"]').map(e => e.id)).sort(),
            settings.map(s => 'np-aanav-' + s.key).sort());
        await go(t, 'back');
        assert.equal(t.$('.np-head').textContent, 'installed by the manager');
        assert.match(t.$('.np-zone-text').textContent, /may restart Android Auto/);
        assert.equal(t.$('.np-caption').textContent, 'Directions on');
        t.row('CLUSTER').querySelector('[role="switch"]').click();
        await until(() => t.$('.np-caption').textContent === 'On the cluster', 'cluster preview');
        await go(t, 'apply');
        await until(() => t.row('CLUSTER') && /Saved, applying changes/.test(t.row('CLUSTER').textContent), 'CLUSTER saved');
        assert.deepEqual(t.server.requests[1], {method: 'POST', path: 'settings.json',
            data: {app: 'aanav', key: 'CLUSTER', value: true}});
    } finally {
        t.stop();
        t.w.close();
    }
});

test('Switch, choice and rapid steps are staged across pages, then sent once each', async () => {
    const t = open(DATA());
    await go(t, 'topswipe');
    t.row('ENABLED').querySelector('[role="switch"]').click();
    await go(t, '#gesture');
    t.row('AXIS').querySelector('button').click();
    await go(t, '#movement');
    const plus = t.row('STEP_PX').querySelector('[aria-label^="Increase"]');
    plus.click(); plus.click(); plus.click();
    await tick(100);
    assert.equal(t.server.requests.length, 1, 'nothing sent before Apply');
    assert.equal(t.row('STEP_PX').querySelector('input').value, '95');
    await go(t, 'apply');
    await until(() => t.row('STEP_PX') && /Saved, in use now/.test(t.row('STEP_PX').textContent), 'STEP_PX saved');
    assert.deepEqual(t.server.requests.slice(1).map(r => r.data), [
        {app: 'topswipe', key: 'ENABLED', value: false},
        {app: 'topswipe', key: 'AXIS', value: 'y'},
        {app: 'topswipe', key: 'STEP_PX', value: 95}]);
    t.stop();
    t.w.close();
});

test('The swipe area edges cannot cross, and a typed number must fit', async () => {
    const t = open(DATA());
    await go(t, 'topswipe', '#zone', '#bounds');
    const plus = t.row('ZONE_X0').querySelector('[aria-label^="Increase"]');
    assert.ok(!plus.disabled);
    plus.click();                                   // 1690 + 10 would reach 1700: stops at 1699
    await tick();
    assert.equal(t.row('ZONE_X0').querySelector('input').value, '1699');
    assert.ok(plus.disabled);
    assert.match(t.row('ZONE_X0').textContent, /0 to 1699 \(keeps the area from crossing\)/);
    await go(t, 'back', 'back', '#gesture', '#movement');
    const input = t.row('STEP_PX').querySelector('input');
    input.value = '4';
    input.dispatchEvent(new t.w.Event('input', {bubbles: true}));
    await tick();
    assert.match(t.row('STEP_PX').querySelector('.st-tip').className, /st-bad/);
    assert.match(t.row('STEP_PX').textContent, /Must be 5 to 1000/);
    assert.ok(t.$('.st-acts .st-primary').disabled);
    await go(t, 'back');
    assert.match(t.$('[data-key="#movement"]').textContent, /Check the highlighted value/);
    await go(t, 'back');
    assert.match(t.$('[data-key="#gesture"]').textContent, /Check the highlighted value/);
    await go(t, '#gesture', '#movement');
    const corrected = t.row('STEP_PX').querySelector('input');
    corrected.value = '80';
    corrected.dispatchEvent(new t.w.Event('input', {bubbles: true}));
    await tick();
    await go(t, 'apply');
    await until(() => t.server.requests.length === 2, 'ZONE_X0 saved');
    assert.deepEqual(t.server.requests.slice(1).map(r => r.data), [{app: 'topswipe', key: 'ZONE_X0', value: 1699}]);
    t.stop();
    t.w.close();
});

test('Swipe volume shows its area on a drawing of the screen, following the edges as they change', async () => {
    const t = open(DATA());
    await go(t, 'topswipe', '#zone', '#bounds');
    const zone = () => t.$('[data-testid="np-zone"]');
    const area = () => t.$('[data-testid="np-zone"] .np-area');
    assert.equal(area().style.left, '88.021%');     // 1690 of 1920
    assert.equal(area().style.width, '0.521%');     // 10 pixels
    assert.equal(area().style.top, '0%');
    assert.equal(area().style.height, '12.5%');     // 90 of 720
    assert.match(zone().textContent, /10 x 90 px/);
    assert.match(zone().getAttribute('aria-label'), /left and right .* 10 x 90 pixels, from 1690,0 to 1700,90/);
    t.row('ZONE_X0').querySelector('[aria-label^="Decrease"]').click();
    await tick();
    assert.equal(area().style.width, '1.042%');     // 20 pixels, before the save
    await go(t, 'back', 'back');
    t.row('ENABLED').querySelector('button').click();
    await tick();
    assert.match(area().className, /np-off/);
    assert.match(zone().textContent, /Horizontal swipe/);
    await go(t, 'back');
    t.$$('.np-btns button').filter(b => b.textContent === 'Discard')[0].click();
    await go(t, 'appserver');
    assert.equal(zone(), null);  // only Swipe volume has one
    t.stop();
    t.w.close();
});

test('Speed limits shows the limit on a sign, its toggles and the status with one map per line', async () => {
    const data = DATA();
    data.apps.push({app: 'speedlimit', version: '2', running: null, title: 'Speed limits', apply: 'reload', settings: [
        {key: 'ENABLED', type: 'bool', label: 'Speed limits from OpenStreetMap', default: false, value: true},
        {key: 'LOG', type: 'bool', label: 'Log the position and the limits', default: false, value: false},
        {key: 'STATE', type: 'status', label: 'Now', value: '130 km/h from the map: M1'},
        {key: 'MAPS', type: 'status', label: 'Maps', value: 'Hungary (2026-11-30), Austria (2026-11-30)'}]});
    const t = open(data);
    await until(() => t.$('.np-tiles'), 'the home screen');
    assert.match(t.$('[data-key="speedlimit"]').textContent, /Map limits on/);
    await go(t, 'speedlimit');
    assert.equal(t.$('.np-sign text').textContent, '130');
    assert.match(t.$('.np-speed-summary').textContent, /Map limits on.*version 2.*130 km\/h from the map: M1/);
    assert.match(t.row('ENABLED').textContent, /Send the map.s limit to the car/);
    assert.deepEqual(t.$$('[data-status="MAPS"] .np-fact-value').map(e => e.textContent),
        ['Hungary (2026-11-30)', 'Austria (2026-11-30)']);
    assert.equal(t.$('[data-status="STATE"] .np-fact-label').textContent, 'Now');
    assert.match(t.$('[data-testid="np-status"]').textContent, /Changes are used at once/);
    t.row('ENABLED').querySelector('button').click();
    await tick();
    assert.match(t.$('.np-speed-summary').textContent, /Map limits off.*own navigation/);
    await go(t, 'apply');
    await until(() => t.server.requests.length === 2, 'ENABLED saved');
    assert.deepEqual(t.server.requests[1].data, {app: 'speedlimit', key: 'ENABLED', value: false});
    t.stop();
    t.w.close();
});

test('Settings ends with About: the project page as text and a QR code beside it', async () => {
    const t = open(DATA());
    await until(() => t.$('.np-tiles'), 'the home screen');
    await go(t, 'action', '#about');
    assert.equal(t.$('.st-title').textContent, 'About');
    assert.equal(t.$('[data-testid="np-repo-link"]').tagName, 'SPAN');    // no link on the NAC
    assert.equal(t.$('[data-testid="np-repo-link"]').textContent, 'github.com/morcibacsi/psa-nac-toolbox');
    assert.match(t.$('.st-side [data-testid="np-qr"]').getAttribute('aria-label'), /github\.com\/morcibacsi\/psa-nac-toolbox$/);
    assert.match(t.$('.st-side [data-testid="np-qr"] path').getAttribute('d'), /^M0 0h7v1h-7z/);   // a finder pattern
    await go(t, 'back');
    assert.ok(t.$('[data-key="#about"]'));
    t.stop();
    t.w.close();
});

test('A refused save is shown on its row', async () => {
    const t = open(DATA());
    await go(t, 'topswipe');
    t.server.fail = 'no space left';
    t.row('ENABLED').querySelector('[role="switch"]').click();
    await go(t, 'apply');
    await until(() => t.row('ENABLED') && /Not saved: no space left/.test(t.row('ENABLED').textContent), 'the refusal');
    t.stop();
    t.w.close();
});

test('Area presets stage all four edges without changing direction or overwriting custom values on entry', async () => {
    const t = open(DATA());
    try {
        await go(t, 'topswipe', '#zone');
        assert.equal(t.$$('.np-preset').length, 3);
        assert.equal(t.$('.np-preset[aria-pressed=true]'), null);
        t.$$('.np-preset')[2].click();
        await until(() => t.row('ENABLED'), 'return from preset');
        assert.equal(t.$('.np-caption').textContent, 'Right edge');
        assert.equal(t.server.requests.length, 1);
        await go(t, '#gesture');
        const more = t.$('[aria-label="Increase sensitivity"]');
        more.click(); more.click();
        await tick();
        assert.equal(t.$('.np-amount').textContent, '70%');
        await go(t, 'apply');
        await until(() => t.$('.np-amount') && !t.$('.st-acts .st-primary'), 'applied');
        const sent = t.server.requests.slice(1).map(r => [r.data.key, r.data.value]);
        assert.deepEqual(sent, [['ZONE_X1', 1920], ['ZONE_Y1', 720], ['ZONE_X0', 1776], ['STEP_PX', 30]]);
    } finally { t.stop(); t.w.close(); }
});

test('USB updates reads drive status, distinguishes the latest release from the updater and opens its log', async () => {
    const data = DATA();
    const t = open(data);
    try {
        t.server.drives = [KINGSTON];
        data.log.splice(1, 0, 'NAC release 11');
        await go(t, 'usbupdate');
        await until(() => /Detected/.test(t.$('.st-main').textContent), 'USB drive');
        assert.equal(t.$('.np-caption').textContent, 'Update complete');
        assert.match(t.$('.st-main').textContent, /Release11/);
        await go(t, '#result');
        assert.match(t.$('.np-log').textContent, /topswipe: installed/);
        await go(t, 'back');
        t.server.drives = [];
        data.log.length = 0;
        t.$('.st-refresh').click();
        await until(() => /None detected/.test(t.$('.st-main').textContent), 'drive removed');
        assert.equal(t.$('.np-caption').textContent, 'No USB result');
        assert.ok(t.server.requests.every(r => r.method === 'GET'));
    } finally { t.stop(); t.w.close(); }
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
    await until(() => t.$('.np-tiles'), 'home after Try again');
    t.stop();
    t.w.close();
});

test('First loading render uses the frame palette or native parent before any message', () => {
    for (const raw of [null, 'invalid', JSON.stringify({fill: '#d31324', bright: '#ff5363',
        text: '#ffb0b0', dim: '#4a2a2f', chip: '#38242a'})]) {
        const {window} = new JSDOM('<iframe></iframe>', {runScripts: 'outside-only'});
        window.Device = {GetCarBrand: () => 0, GetHMITheme: () => 5};
        const frame = window.document.querySelector('iframe');
        if (raw) { frame.setAttribute('data-nac-palette', raw); }
        const w = frame.contentWindow;
        fakeServer(w, DATA());
        likeNac(w);
        w.eval(page);
        assert.match(w.document.body.textContent, /Reading the settings/);
        const css = w.document.querySelector('style').textContent;
        assert.ok(css.includes(raw && raw !== 'invalid' ? '#ff5363' : '#b2b409'));
        assert.doesNotMatch(css, /#0b141e|#192c3d|#101c28|#26394a/);
        window.close();
    }
});

test('Toolbox accepts the opening ambience before settings load and later theme changes', async () => {
    const t = open(DATA());
    const css = () => t.$('style').textContent;
    assert.ok(css().indexOf('#2f7fc4') !== -1);
    // Older hosts send the palette asynchronously after writing the iframe.
    t.w.dispatchEvent(new t.w.MessageEvent('message', {data: {type: 'nac-open',
        theme: {fill: '#d31324', bright: '#ff5363', text: '#ffb0b0', dim: '#4a2a2f', chip: '#38242a'}}}));
    await until(() => t.$('.np-tiles'), 'home');
    assert.ok(css().includes('.np .np-accent{stroke:#ff5363;'), 'red icons on first open');
    assert.ok(css().includes('linear-gradient(125deg,#2c2c2c,#1c1c1c)'), 'charcoal behind red');
    assert.doesNotMatch(css(), /#0b141e|#192c3d|#101c28|#26394a|#304658/);
    t.w.dispatchEvent(new t.w.MessageEvent('message', {data: {type: 'nac-theme',
        theme: {fill: '#6f9600', bright: '#b5ec1a', text: '#efffb0', dim: '#394a2a', chip: '#303824'}}}));
    await tick();
    assert.ok(css().includes('.np .np-accent{stroke:#b5ec1a;'), 'green icons after a live change');
    assert.ok(css().includes('linear-gradient(125deg,#2a2d20,#1b1d14)'), 'olive behind green');
    t.w.dispatchEvent(new t.w.MessageEvent('message', {data: {type: 'nac-theme', theme: {fill: 'javascript:'}}}));
    await tick();
    assert.ok(css().indexOf('#2f7fc4') !== -1, 'an invalid palette: the default');
    assert.ok(css().includes('linear-gradient(125deg,#192c3d,#101c28)'), 'blue fallback');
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
    frame.NAC_ENDPOINT = 'ws://127.0.0.1:18300/';
    frame.eval(page);
    await until(() => frame.document.querySelector('.st-back'), 'the page in the iframe');
    assert.equal(frame.document.querySelector('.np-remote'), null);
    frame.dispatchEvent(new frame.MessageEvent('message', {source: dom.window,
        data: {type: 'nac-ambience', brand: 0, id: 5}}));
    await until(() => frame.document.querySelector('[data-theme="ap-5"]'), 'standalone yellow theme');
    assert.match(frame.document.querySelector('style').textContent, /#b2b409/);
    frame.document.querySelector('.st-back').click();
    await tick();
    assert.deepEqual(posted, ['nac-close']);
    dom.window.close();
});

test('Android Auto and Advanced preview just the installed component and follow display edits', async () => {
    for (const [app, main, advanced] of [['aawifi', 'WIRELESS', 'RESCUE'], ['aafs', 'FULLSCREEN', 'HIDE_COLUMNS']]) {
        const data = DATA();
        data.apps.push({app, version: '4', settings: [main, advanced].map(key =>
            ({key, label: key, type: 'bool', default: true, value: true}))});
        const t = open(data);
        try {
            await go(t, '#android');
            assert.equal(!!t.$('.np-map'), app === 'aafs');
            assert.ok(t.row(main));
            await go(t, '#android-advanced');
            assert.equal(!!t.$('.np-map'), app === 'aafs');
            assert.ok(t.row(advanced));
            if (app === 'aafs') {
                const paths = t.$$('.np-map path').length;
                t.row(advanced).querySelector('button').click();
                await tick();
                assert.equal(t.$$('.np-map path').length, paths + 1);
            }
        } finally {
            t.stop();
            t.w.close();
        }
    }
});

test('Platform edits survive Back and partial failures. Retry sends only unacknowledged writes', async () => {
    const data = DATA();
    for (const [app, key] of [['aawifi', 'WIRELESS'], ['aafs', 'FULLSCREEN']]) {
        data.apps.push({app, apply: 'restart', settings: [
            {key, label: key, type: 'bool', default: false, value: false}
        ]});
    }
    const t = open(data);
    try {
        await go(t, '#android');
        t.row('WIRELESS').querySelector('button').click();
        t.row('FULLSCREEN').querySelector('button').click();
        await tick();
        await go(t, 'back');
        assert.equal(t.server.requests.length, 1);
        t.server.fail = 'write refused';
        t.server.failKey = 'FULLSCREEN';
        t.$('.np-btns .st-primary').click();
        await until(() => t.row('FULLSCREEN') && /write refused/.test(t.row('FULLSCREEN').textContent), 'failure');
        assert.match(t.row('WIRELESS').textContent, /Saved/);
        t.server.fail = null;
        await go(t, 'apply');
        await until(() => t.row('FULLSCREEN') && /Saved/.test(t.row('FULLSCREEN').textContent), 'retry');
        assert.deepEqual(t.server.requests.slice(1).map(r => r.data.app), ['aawifi', 'aafs', 'aafs']);
        await go(t, 'back');
        assert.match(t.$('[data-key="#android"]').textContent, /Wireless on · Full screen/);
    } finally { t.stop(); t.w.close(); }
});

test('More, long enums, Refresh, and the installed app index work with a changing list', async () => {
    const data = DATA();
    const choices = ['one', 'two', 'three', 'four', 'five'];
    data.apps.push({app: 'two'}, {app: 'extra', settings: [{key: 'MODE', type: 'enum', label: 'Mode', choices,
        default: 'one', value: 'one'}]}, {app: 'three'});
    const t = open(data);
    try {
        await go(t, '#more', 'extra');
        t.$('.st-pick').click();
        await tick();
        assert.equal(t.$$('.st-opt').length, 5);
        await go(t, 'back');
        t.$('.st-pick').click();
        await tick();
        t.$$('.st-opt')[4].click();
        await tick();
        await go(t, 'apply');
        await until(() => t.$('.st-pick'), 'choice saved');
        assert.equal(t.$('.st-pick').textContent, 'five');
        await go(t, 'action', 'action', 'extra');
        assert.equal(t.$('.st-pick').textContent, 'five');
        data.apps = [];
        t.$('.st-refresh').click();
        await until(() => t.$('.st-title').textContent === 'Settings', 'fallback after uninstall');
        await go(t, 'back');
        assert.equal(t.$$('.np-tile').length, 1);
    } finally { t.stop(); t.w.close(); }
});
