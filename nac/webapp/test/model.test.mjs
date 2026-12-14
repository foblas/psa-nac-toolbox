// Unit tests for the page's logic (src/model.js).
import assert from 'node:assert/strict';
import test from 'node:test';
import {readSettings, limits, parseInt10, stepOf, rangeText, appSummary, appliedText, createSaver, readPalette, API,
    zoneOf} from '../src/model.js';

const SWIPE = {app: 'topswipe', version: '3', running: true, title: 'Swipe volume', file: 'etc/topswipe.conf',
    apply: 'reload', settings: [
        {key: 'ENABLED', type: 'bool', label: 'On', default: true, value: false},
        {key: 'AXIS', type: 'enum', label: 'Axis', choices: ['x', 'y'], default: 'x', value: 'y'},
        {key: 'ZONE_X0', type: 'int', label: 'Left', min: 0, max: 1919, default: 0, value: 100},
        {key: 'ZONE_X1', type: 'int', label: 'Right', min: 1, max: 1920, default: 1700, value: 1700},
        {key: 'BROKEN', type: 'int', label: 'No range', default: 1, value: 1}
    ]};

test('readSettings keeps valid apps and settings, and refuses another API version', () => {
    const read = readSettings({api: API, apps: [SWIPE, {app: 'usbupdate', version: '4', running: null, settings: null},
        {app: 'aanav', version: 'manager', running: false, settings: null, problem: 'description line 3: bad key'}, 7],
    log: ['a', 2, 'b']});
    assert.deepEqual(read.apps.map(a => a.app), ['topswipe', 'usbupdate', 'aanav']);
    assert.deepEqual(read.apps[0].settings.map(s => s.key), ['ENABLED', 'AXIS', 'ZONE_X0', 'ZONE_X1']);
    assert.equal(read.apps[1].title, 'USB updates');
    assert.equal(read.apps[1].running, null);
    assert.equal(read.apps[2].running, null);
    assert.equal(read.apps[2].problem, 'description line 3: bad key');
    assert.deepEqual(read.log, ['a', 'b']);
    assert.match(readSettings({api: 2, apps: []}).problem, /needs settings API 1/);
    assert.match(readSettings(null).problem, /no app list/);
    assert.equal(appSummary(read.apps[0]), 'version 3 · running');
    assert.equal(appSummary(read.apps[1]), 'version 4 · no settings');
    assert.equal(appSummary(read.apps[2]), 'installed by the manager · settings unreadable');
});

test('The zone edges of Swipe volume cannot cross; other ints keep their own range', () => {
    const s = SWIPE.settings;
    assert.deepEqual(limits('topswipe', s[2], {ZONE_X0: 100, ZONE_X1: 1700}), {lo: 0, hi: 1699});
    assert.deepEqual(limits('topswipe', s[3], {ZONE_X0: 100, ZONE_X1: 1700}), {lo: 101, hi: 1920});
    assert.deepEqual(limits('other', s[3], {ZONE_X0: 100, ZONE_X1: 1700}), {lo: 1, hi: 1920});
    assert.match(rangeText(s[3], 101, 1920), /101 to 1920 \(keeps the area from crossing\), default 1700/);
    assert.equal(rangeText(s[0]), 'Default on');
});

test('Swipe volume\'s area for the drawing of the screen', () => {
    const zone = zoneOf('topswipe', {ENABLED: true, AXIS: 'x', ZONE_X0: 0, ZONE_X1: 1700, ZONE_Y0: 0, ZONE_Y1: 85});
    assert.deepEqual(zone.box, {left: '0%', width: '88.542%', top: '0%', height: '11.806%'});
    assert.equal(zone.on, true);
    assert.equal(zone.text, 'A drag left and right that starts in the area changes the volume. ' +
        'Area: 1700 x 85 pixels, from 0,0 to 1700,85 of the 1920 x 720 screen.');
    // Off, up and down, an edge missing (the screen's) and one out of range (clamped)
    const odd = zoneOf('topswipe', {ENABLED: false, AXIS: 'y', ZONE_X0: 960, ZONE_Y0: -5, ZONE_Y1: 'x'});
    assert.deepEqual([odd.x0, odd.x1, odd.y0, odd.y1, odd.on], [960, 1920, 0, 720, false]);
    assert.match(odd.text, /^Off\. A drag up and down/);
    // Crossed edges draw an empty area, not a negative one
    assert.equal(zoneOf('topswipe', {ZONE_X0: 500, ZONE_X1: 100}).box.width, '0%');
    assert.equal(zoneOf('aanav', {ZONE_X0: 1}), null);
});

test('Typed numbers and steps', () => {
    assert.deepEqual(parseInt10(' 90 ', 5, 1000), {value: 90});
    assert.match(parseInt10('4', 5, 1000).error, /Must be 5 to 1000/);
    assert.match(parseInt10('9.5', 5, 1000).error, /whole number/);
    assert.match(parseInt10('', 5, 1000).error, /whole number/);
    assert.equal(stepOf({min: 0, max: 1919}), 10);
    assert.equal(stepOf({min: 5, max: 1000}), 5);
    assert.equal(stepOf({min: 1, max: 20}), 1);
    assert.equal(appliedText('reloaded'), 'Saved, in use now');
    assert.equal(appliedText('next start'), 'Saved; used from the next start');
    assert.equal(appliedText('restarting'), 'Saved, applying changes');
    const restart = readSettings({api: API, apps: [{app: 'aawifi', version: '1', running: true, apply: 'restart', settings: []},
        {app: 'x', version: '1', running: true, apply: 'reboot', settings: []}]});
    assert.deepEqual(restart.apps.map(a => a.apply), ['restart', 'next start']);
});

function fakeTimers() {
    let next = 1;
    const due = {};
    return {
        set(f, ms) { due[next] = f; return next++; },
        clear(id) { delete due[id]; },
        run() { Object.keys(due).forEach(id => { const f = due[id]; delete due[id]; f(); }); }
    };
}

test('The saver sends one request per setting at a time, and only the newest value after it', () => {
    const sent = [];
    const answered = [];
    const request = (method, path, data, done) => { sent.push({method, path, data, done}); return () => sent.push('cancel'); };
    const timers = fakeTimers();
    const saver = createSaver(request, (id, error, reply) => answered.push([id, error, reply]), timers);
    saver.save('topswipe', 'STEP_PX', 85, 800);
    saver.save('topswipe', 'STEP_PX', 90, 800);
    assert.equal(sent.length, 0);
    timers.run();
    assert.deepEqual(sent.map(r => r.data), [{app: 'topswipe', key: 'STEP_PX', value: 90}]);
    assert.equal(sent[0].method, 'POST');
    assert.equal(sent[0].path, 'settings.json');
    saver.save('topswipe', 'STEP_PX', 95, 0);       // while 90 is being sent
    saver.save('topswipe', 'STEP_PX', 100, 0);
    saver.save('topswipe', 'ENABLED', false, 0);   // another setting goes at once
    assert.equal(sent.length, 2);
    assert.ok(saver.pending('topswipe/STEP_PX'));
    sent[0].done(null, {value: 90, applied: 'reloaded'});
    assert.deepEqual(sent.map(r => r.data.value), [90, false, 100]);
    sent[2].done(null, {value: 100, applied: 'reloaded'});
    assert.ok(!saver.pending('topswipe/STEP_PX'));
    assert.deepEqual(answered.map(a => a[0]), ['topswipe/STEP_PX', 'topswipe/STEP_PX']);
    saver.dispose();                               // ENABLED still open: cancelled
    assert.equal(sent[sent.length - 1], 'cancel');
});

test('A posted palette must be five hex colours', () => {
    assert.deepEqual(readPalette({fill: '#AA0000', bright: '#ff0000', text: '#ffaaaa', dim: '#331111', chip: '#221111'}),
        {fill: '#aa0000', bright: '#ff0000', text: '#ffaaaa', dim: '#331111', chip: '#221111'});
    assert.equal(readPalette({fill: 'red', bright: '#ff0000', text: '#ffaaaa', dim: '#331111', chip: '#221111'}), null);
    assert.equal(readPalette({fill: '#aa0000'}), null);
    assert.equal(readPalette(null), null);
});
