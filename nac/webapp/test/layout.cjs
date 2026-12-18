'use strict';

// Optional real layout check (jsdom has no layout engine). Uses the production
// bundle and the labels/ranges from the four shipped settings descriptions.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const fakeServer = require('./fake-server.cjs');

function description(app) {
    const file = path.join(__dirname, '../../apps', app, 'share', app, 'settings');
    const text = fs.readFileSync(file, 'utf8');
    const settings = [];
    for (const line of text.split(/\r?\n/)) {
        if (!line || /^[#a-z]/.test(line)) { continue; }
        const [, key, type, range, raw, label] = line.match(/^(\w+)\s+(\w+)\s+(\S+)\s+(\S+)\s+"(.+)"$/);
        const value = type === 'bool' ? raw === '1' : type === 'int' ? Number(raw) : raw;
        const s = {key, type, value, default: value, label};
        if (type === 'int') { [s.min, s.max] = range.split('..').map(Number); }
        if (type === 'enum') { s.choices = range.split('|'); }
        settings.push(s);
    }
    return {app, title: text.match(/^title=(.+)$/m)[1], settings, version: 'manager', apply: 'restart'};
}

function service(phone) {
    const app = description('appserver');
    app.apply = 'reload';
    app.running = true;
    app.settings.find(s => s.key === 'PHONE').value = phone;
    app.settings.push(
        {key: 'WEBSOCKET', type: 'status', value: '8765', label: 'ELM327 WebSocket port'},
        {key: 'ADAPTER', type: 'status', value: '02:34:56:78:9A:BC', label: 'ELM327 Bluetooth adapter'},
        {key: 'PIN', type: 'status', value: 'Custom PIN', label: 'ELM327 Bluetooth PIN'});
    return app;
}

function speedLimits() {
    const app = description('speedlimit');
    app.apply = 'reload';
    app.version = '2';
    app.settings.find(s => s.key === 'ENABLED').value = true;
    app.settings.push(
        {key: 'STATE', type: 'status', label: 'Now', value: '130 km/h from the map: Kossuth Lajos utca'},
        {key: 'MAPS', type: 'status', label: 'Maps',
            value: 'Hungary (2026-11-30), nac-speedmap-austria-20261130.dat: not a speed map, Slovakia (2026-11-30)'});
    return app;
}

async function check(browser, width, height) {
    const page = await browser.newPage({viewport: {width, height}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    const apps = ['aawifi', 'aafs', 'aanav', 'topswipe'].map(description);
    apps.push({app: 'usbupdate'}, service(false));
    await page.setContent('<!DOCTYPE html><body></body>');
    await page.addScriptTag({content: 'window.fake = ' + fakeServer.toString()});
    await page.evaluate(apps => {
        window.NAC_ENDPOINT = 'ws://127.0.0.1:18300/';
        window.server = window.fake(window, {api: 1, apps, log: Array(50).fill('USB update log entry').concat(
            'NAC USB update, 2026-12-16 00:14:05', 'nac-release-14.tar.gz: invalid NAC release archive')});
        window.server.drives = Array.from({length: 8}, (_, i) => ({id: String(i), name: 'Drive ' + i}));
    }, apps);
    await page.addScriptTag({path: path.join(__dirname, '../dist/nac-page.js')});
    await page.waitForSelector('.np-tiles', {timeout: 3000});
    const seen = new Set();
    async function scan(name) {
        if (process.env.NAC_SHOTS) {
            await page.screenshot({path: path.join(process.env.NAC_SHOTS, height + '-' + name.replace(/^#/, '') + '.png')});
        }
        const result = await page.evaluate(() => {
            const issues = [], found = [], limit = Math.min(innerHeight, innerWidth === 800 ? 363 : 620);
            const app = document.querySelector('.nac-app').getBoundingClientRect();
            if (app.bottom !== innerHeight) { issues.push('Uncovered area under the browser controls'); }
            for (const el of document.querySelectorAll('.sc-body,.st-bar,.np-tile,.st-row,.st-ititle,.st-isum')) {
                if (el.scrollWidth > el.clientWidth + 2) { issues.push('Overflow ' + el.className + ' ' + el.textContent); }
            }
            for (const el of document.querySelectorAll('button,input')) {
                const b = el.getBoundingClientRect();
                const clip = el.closest('.sc-body');
                if (b.height < 44 || b.width < 44) { issues.push('Small target ' + el.outerHTML.slice(0, 100)); }
                if (b.left < -1 || b.right > innerWidth + 1 || (!clip && (b.top < 0 || b.bottom > limit + 1))) {
                    issues.push('Outside ' + el.className);
                }
                if (clip && clip.getBoundingClientRect().bottom > limit + 1) { issues.push('Below safe area'); }
                if (clip && (b.top < clip.getBoundingClientRect().top || b.bottom > clip.getBoundingClientRect().bottom + 1)) {
                    continue;
                }
                if (!el.contains(document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2))) {
                    issues.push('Obscured ' + el.className);
                }
                const row = el.closest('[data-path]');
                if (row) { found.push(row.dataset.path); }
                if (el.dataset.drive) { found.push('drive' + el.dataset.drive); }
            }
            return {issues, found};
        });
        assert.deepEqual(result.issues, [], height + ' ' + name + ': ' + result.issues.join(', '));
        result.found.forEach(k => seen.add(k));
    }
    const click = async selector => {
        await page.locator(selector).first().click({timeout: 2000});
    };
    const go = key => click('[data-key="' + key + '"]');
    const back = () => click('.st-back');
    async function all(name) {
        await scan(name);
        let i = 0;
        while (await page.locator('.st-main .sc-down:enabled').count()) {
            assert.ok(++i < 25, 'tap rail stuck');
            await click('.st-main .sc-down');
            await scan(name + '-' + i);
        }
    }
    await scan('home');
    assert.equal(await page.locator('.np-tile').count(), 6);
    for (const [main, ...sub] of [['#android', '#android-advanced'], ['aanav', '#guidance'],
        ['topswipe', '#zone', '#gesture'], ['appserver'], ['usbupdate', '#result']]) {
        seen.clear();
        await go(main);
        if (main === 'usbupdate') {
            assert.equal(await page.locator('[data-testid="np-upload"]').count(), 0);
            await page.getByText('8 detected').waitFor({timeout: 3000});
            assert.equal(await page.locator('.np-caption').innerText(), 'Invalid archive');
            assert.equal(await page.locator('.np-detail .st-ctl').last().innerText(), '14');
        }
        await all(main);
        for (const child of sub) {
            await go(child);
            await all(child);
            if (child === '#zone' || child === '#gesture') {
                const nested = child === '#zone' ? '#bounds' : '#movement';
                await go(nested);
                await all(nested);
                await back();
            }
            await back();
        }
        const members = main === '#android' ? ['aawifi', 'aafs'] : [main];
        for (const app of apps.filter(a => members.includes(a.app))) {
            for (const s of app.settings || []) {
                if (s.type !== 'status') { assert.ok(seen.has(s.key), height + ' unreachable ' + s.key); }
            }
        }
        await back();
    }
    await go('#android');
    await click('#np-aafs-FULLSCREEN');
    await scan('draft');
    await back();
    await scan('leave');
    await click('.np-btns .st-primary');
    await page.waitForSelector('.np-tiles', {timeout: 2000});
    assert.equal(await page.evaluate(() => server.data.apps[1].settings[0].value), true);
    await go('topswipe');
    await go('#zone');
    await go('#bounds');
    await click('[data-path="ZONE_X0"] button:last-child');
    await back();
    await back();
    await go('#gesture');
    await click('[data-path="AXIS"] button:last-child');
    await click('[aria-label="Increase sensitivity"]');
    await click('.st-acts .st-primary');
    await page.waitForSelector('[data-path="AXIS"]', {timeout: 2000});
    assert.deepEqual(await page.evaluate(() => server.requests.filter(r => r.method === 'POST')
        .map(r => [r.data.key, r.data.value])), [['FULLSCREEN', true], ['AXIS', 'y'], ['ZONE_X0', 10], ['STEP_PX', 48]]);
    await back();
    await back();
    await go('#log');
    assert.ok(await page.locator('.st-side .np-visual').isVisible());
    assert.equal(await page.locator('[data-testid="np-download"]').count(), 0);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, height + '-export.png')});
    }
    await click('.np-btns button');
    await page.waitForSelector('.np-popup', {timeout: 2000});
    await all('drives');
    assert.ok(seen.has('drive7'));
    await back();
    await all('logs');
    await back();
    await click('.st-acts button:last-child');
    await all('settings');
    await go('#about');
    await all('about');
    assert.ok(await page.locator('.st-side [data-testid="np-qr"]').isVisible());
    await back();
    await back();
    await page.evaluate(app => {
        server.data.apps.push(app);
        server.data.apps.push({app: 'extra', settings: [{key: 'ITEM', type: 'enum', label: 'Option',
            choices: Array.from({length: 40}, (_, i) => 'Choice ' + i), value: 'Choice 0', default: 'Choice 0'}]});
    }, speedLimits());
    await click('.st-refresh');
    await go('#more');
    await go('speedlimit');
    await all('speedlimit');
    assert.equal(await page.locator('.st-side .np-sign text').textContent(), '130');
    assert.equal(await page.locator('[data-status="MAPS"] .np-fact-value').count(), 3);
    await click('#np-speedlimit-LOG');
    await click('.st-acts .st-primary');
    await page.waitForSelector('.st-refresh', {timeout: 2000});
    assert.deepEqual(await page.evaluate(() => server.requests.filter(r => r.method === 'POST' && r.data.app === 'speedlimit')
        .map(r => [r.data.key, r.data.value])), [['LOG', true]]);
    await back();
    await go('extra');
    await click('.st-pick');
    await all('picker');
    await click('.st-opt:last-child');
    await click('.st-acts .st-primary');
    await page.waitForSelector('.st-pick', {timeout: 2000});
    assert.equal(await page.locator('.st-pick').innerText(), 'Choice 39');
    assert.deepEqual(errors, []);
    console.log(width + ' x ' + height + ' passed');
    await page.close();
}

async function checkRemote(browser, width, height) {
    const page = await browser.newPage({viewport: {width, height}});
    page.setDefaultTimeout(3000);
    await page.route('http://toolbox.test/**', route => route.request().url().endsWith('/logs.zip') ?
        route.fulfill({contentType: 'application/zip', headers: {'Content-Disposition': 'attachment; filename=logs.zip'},
            body: Buffer.alloc(22)}) : route.fulfill({contentType: 'text/html', body: '<!DOCTYPE html><body></body>'}));
    await page.goto('http://toolbox.test/');
    await page.addScriptTag({content: 'window.fake = ' + fakeServer.toString()});
    await page.evaluate(apps => {
        window.NAC_ENDPOINT = 'ws://toolbox.test/';
        window.NAC_HTTP = () => { throw new Error('Unexpected upload'); };
        apps.find(app => app.app === 'topswipe').version = '3';
        window.server = window.fake(window, {api: 1, apps, log: ['NAC USB update, 2026-12-16 00:14:05',
            'NAC release 21', 'topswipe: installed 3 (was 2)', 'selftest: ok']});
        window.server.drives = [{id: 'a', name: 'Drive A'}, {id: 'b', name: 'Drive B'}];
    }, ['aawifi', 'aafs', 'aanav', 'topswipe'].map(description).concat({app: 'usbupdate', version: '4'}, service(true)));
    await page.addScriptTag({path: path.join(__dirname, '../dist/nac-page.js')});
    async function checkWidth() {
        assert.deepEqual(await page.evaluate(() => Array.from(document.querySelectorAll(
            '.st-bar,.st-title,.st-sub,.np-log,.st-main .sc-body,.np-transfer,.st-ctl,.np-confirm,button')).filter(el =>
            el.clientWidth && el.scrollWidth > el.clientWidth + 1).map(el => el.className)), []);
    }
    await page.click('[data-key="#android"]');
    await checkWidth();
    assert.equal(await page.locator('.np-compact').isVisible(), width <= 760);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-android.png')});
    }
    await page.click('#np-aafs-FULLSCREEN');
    await page.click('[data-key="#android-advanced"]');
    await checkWidth();
    assert.equal(await page.locator('.np-advanced .st-row').count(), 5);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-advanced.png')});
    }
    await page.click('[data-path="IDLE"] button:last-child');
    assert.equal(await page.inputValue('#np-aawifi-IDLE'), '130');
    await page.click('#np-aafs-HIDE_COLUMNS');
    await page.click('.st-back');
    await page.click('.st-acts .st-primary');
    await page.waitForSelector('.st-refresh');
    assert.deepEqual(await page.evaluate(() => server.requests.filter(r => r.method === 'POST')
        .map(r => r.data.key).sort()), ['FULLSCREEN', 'HIDE_COLUMNS', 'IDLE']);
    await page.click('.st-back');
    await page.click('[data-key="aanav"]');
    await checkWidth();
    assert.equal(await page.locator('.np-compact').isVisible(), width <= 760);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-navigation.png')});
    }
    await page.click('#np-aanav-ENABLED');
    await page.click('#np-aanav-CLUSTER');
    await page.click('[data-key="#guidance"]');
    await checkWidth();
    assert.equal(await page.locator('.np-guidance .st-row').count(), 9);
    assert.match(await page.locator('[data-path="LANE_TEST"]').innerText(), /only while parked/i);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-guidance.png')});
    }
    await page.click('[data-path="CLUSTER_OFFSET"] button:last-child');
    assert.equal(await page.inputValue('#np-aanav-CLUSTER_OFFSET'), '5');
    await checkWidth();
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-diagnostics.png')});
    }
    await page.click('.st-back');
    await page.click('.st-acts .st-primary');
    await page.waitForSelector('.st-refresh');
    assert.deepEqual(await page.evaluate(() => server.requests.filter(r => r.method === 'POST' && r.data.app === 'aanav')
        .map(r => r.data.key).sort()), ['CLUSTER', 'CLUSTER_OFFSET', 'ENABLED']);
    await page.click('.st-back');
    async function swipeView(key, name) {
        await page.click('[data-key="' + key + '"]');
        await checkWidth();
        assert.equal(await page.locator('.np-zone:visible').count(), 1);
        if (process.env.NAC_SHOTS) {
            await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-' + name + '.png')});
        }
    }
    await swipeView('topswipe', 'swipe');
    await swipeView('#gesture', 'gesture');
    await swipeView('#movement', 'movement');
    await page.click('.st-back');
    await page.click('.st-back');
    await swipeView('#zone', 'zone');
    await swipeView('#bounds', 'bounds');
    await page.click('[data-path="ZONE_X0"] button:last-child');
    await page.click('.st-back');
    await page.click('.st-back');
    await page.click('[data-key="#gesture"]');
    await page.click('#np-topswipe-AXIS');
    await page.click('#np-topswipe-INVERT');
    assert.match(await page.locator('.np-zone:visible').innerText(), /Swipe down/);
    await page.click('[data-key="#movement"]');
    await page.click('[data-path="MAX_STEPS"] button:last-child');
    await page.click('.st-acts .st-primary');
    await page.waitForSelector('.st-refresh');
    assert.deepEqual(await page.evaluate(() => server.requests.filter(r => r.method === 'POST' && r.data.app === 'topswipe')
        .map(r => r.data.key).sort()), ['AXIS', 'INVERT', 'MAX_STEPS', 'ZONE_X0']);
    await page.click('.st-back');
    await page.click('.st-back');
    await page.click('.st-back');
    await page.click('[data-key="appserver"]');
    await checkWidth();
    assert.equal(await page.locator('.np-compact').isVisible(), width <= 760);
    assert.equal(await page.locator('.np-elm .st-row').count(), 3);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-service.png')});
    }
    await page.click('#np-appserver-PHONE');
    await page.getByText(/disconnect this device/).waitFor();
    await page.click('#np-appserver-PHONE');
    await page.click('.st-back');
    await page.click('[data-key="usbupdate"]');
    await page.getByText('2 detected').waitFor();
    const choose = page.getByRole('button', {name: 'Choose file'});
    const bounds = await choose.boundingBox();
    assert.ok(bounds.height >= 44 && bounds.y + bounds.height <= height);
    if (width < 600) { assert.ok(bounds.width >= width - 50); }
    assert.equal(await page.locator('.np-compact').isVisible(), width <= 760);
    await checkWidth();
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-updates.png')});
    }
    const chooser = page.waitForEvent('filechooser');
    await choose.click();
    await (await chooser).setFiles({name: 'nac-update-topswipe-2.tar.gz', mimeType: 'application/gzip', buffer: Buffer.alloc(1)});
    await page.waitForSelector('.np-confirm');
    await checkWidth();
    await page.getByRole('button', {name: 'Cancel'}).click();
    await page.click('[data-key="#result"]');
    await page.waitForSelector('.np-log');
    await checkWidth();
    await page.click('.st-acts button:last-child');
    await page.click('[data-key="#log"]');
    await page.waitForSelector('.np-log');
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-remote.png')});
    }
    if (width < 600) {
        assert.ok(await page.locator('.np-transfer button').evaluateAll(buttons =>
            buttons.every(button => button.offsetWidth >= innerWidth - 50)));
    }
    await page.locator('.np-log').evaluate(el => { el.textContent += '\n' + 'x'.repeat(150); });
    await checkWidth();
    assert.equal(await page.locator('.st-side').isVisible(), width > 760);
    const download = page.waitForEvent('download');
    await page.click('[data-testid="np-download"] button');
    assert.equal((await download).url(), 'http://toolbox.test/logs.zip');
    await page.click('.np-transfer + .np-transfer button');
    await page.click('[data-drive="b"]');
    await page.waitForSelector('[data-testid="np-copy"]');
    assert.equal(await page.evaluate(() => server.copy.drive), 'b');
    await page.click('.st-acts button:last-child');
    await page.evaluate(app => { server.data.apps.push(app); }, speedLimits());
    await page.click('.st-refresh');
    await page.click('[data-key="#more"]');
    await page.click('[data-key="speedlimit"]');
    await checkWidth();
    assert.equal(await page.locator('.np-compact').isVisible(), width <= 760);
    assert.equal(await page.locator('.st-side').isVisible(), width > 760);
    assert.equal(await page.locator('.np-sign:visible').count(), 1);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-speedlimit.png')});
    }
    await page.click('#np-speedlimit-ENABLED');
    assert.match(await page.locator('.np-speed-summary:visible').innerText(), /Map limits off/);
    await page.click('.st-acts .st-primary');
    await page.waitForSelector('.st-refresh');
    assert.deepEqual(await page.evaluate(() => server.requests.filter(r => r.method === 'POST' && r.data.app === 'speedlimit')
        .map(r => [r.data.key, r.data.value])), [['ENABLED', false]]);
    await page.click('.st-acts button:last-child');
    await page.click('.st-acts button:last-child');
    await page.click('[data-key="#about"]');
    await checkWidth();
    assert.equal(await page.getAttribute('a[data-testid="np-repo-link"]', 'href'), 'https://github.com/morcibacsi/psa-nac-toolbox');
    assert.equal(await page.locator('[data-testid="np-qr"]:visible').count(), 1);
    if (process.env.NAC_SHOTS) {
        await page.screenshot({path: path.join(process.env.NAC_SHOTS, width + '-about.png')});
    }
    await page.close();
    console.log(width + ' x ' + height + ' remote Android Auto, navigation, swipe volume, service, updates, logs and speed limits passed');
}

(async () => {
    const browser = await chromium.launch({channel: 'chrome', headless: true, args: ['--disable-gpu']});
    try {
        for (const [w, h] of [[320, 568], [390, 844], [844, 390], [1366, 768]]) {
            await checkRemote(browser, w, h);
        }
        for (const [w, h] of [[800, 363], [1280, 582], [1280, 620], [1280, 720]]) { await check(browser, w, h); }
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
