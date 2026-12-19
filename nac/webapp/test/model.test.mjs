import {catalog, summary} from '../src/catalog.js';
import {qrCode, qrBytes} from '../src/qr.js';
import {updateInfo, areaName, areaPresets, sensitivity} from '../src/toolboxModel.js';
// Unit tests for the page's logic (src/model.js).
import assert from 'node:assert/strict';
import test from 'node:test';
import {readSettings, limits, parseInt10, stepOf, rangeText, appSummary, appliedText, changes, readPalette, API,
    zoneOf, updateFile, olderText} from '../src/model.js';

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

test('Apply expands the swipe area first in either direction and skips status and unchanged keys', () => {
    const app = {app: 'topswipe', settings: ['ZONE_X0', 'ZONE_X1', 'ZONE_Y0', 'ZONE_Y1', 'STEP_PX']
        .map(key => ({key, type: 'int'})).concat({key: 'MODE', type: 'status'})};
    const a = {topswipe: {ZONE_X0: 0, ZONE_X1: 20, ZONE_Y0: 0, ZONE_Y1: 20, STEP_PX: 5, MODE: 'a'}};
    const b = {topswipe: {ZONE_X0: 40, ZONE_X1: 60, ZONE_Y0: 40, ZONE_Y1: 60, STEP_PX: 5, MODE: 'b'}};
    assert.deepEqual(changes([app], a, b).map(d => d.key), ['ZONE_X1', 'ZONE_Y1', 'ZONE_X0', 'ZONE_Y0']);
    assert.deepEqual(changes([app], b, a).map(d => d.key), ['ZONE_X0', 'ZONE_Y0', 'ZONE_X1', 'ZONE_Y1']);
});

test('Home groups installed platform apps, preserves unknown settings and overflows after six tiles', () => {
    const app = (app, ...keys) => ({app, title: app, settings: keys.map(key => ({key}))});
    const wifi = app('aawifi', 'WIRELESS', 'RESCUE');
    const display = app('aafs', 'FULLSCREEN', 'NEW_OPTION');
    const apps = [display, app('future'), app('usbupdate'), app('aanav'), app('appserver'), wifi, app('topswipe')];
    const tiles = catalog(apps);
    assert.deepEqual(tiles.map(t => t.key), ['#android', 'aanav', 'topswipe', 'usbupdate', '#log', '#more']);
    assert.deepEqual(tiles[5].links.map(t => t.key), ['appserver', 'future']);
    assert.deepEqual(tiles[0].rows.map(r => r.app), [wifi, display]);
    assert.deepEqual(tiles[0].links[0].rows.map(r => r.setting.key), ['RESCUE', 'NEW_OPTION']);
    assert.equal(summary(tiles[0], {aawifi: {WIRELESS: true}, aafs: {FULLSCREEN: false}}), 'Wireless on · Standard');
    assert.equal(catalog([display])[0].rows[0].app, display);
    assert.equal(catalog([wifi])[0].rows[0].app, wifi);
    assert.deepEqual(catalog([]).map(t => t.key), ['#log']);
});

test('A posted palette must be five hex colours', () => {
    assert.deepEqual(readPalette({fill: '#AA0000', bright: '#ff0000', text: '#ffaaaa', dim: '#331111', chip: '#221111'}),
        {fill: '#aa0000', bright: '#ff0000', text: '#ffaaaa', dim: '#331111', chip: '#221111'});
    assert.equal(readPalette({fill: 'red', bright: '#ff0000', text: '#ffaaaa', dim: '#331111', chip: '#221111'}), null);
    assert.equal(readPalette({fill: '#aa0000'}), null);
    assert.equal(readPalette(null), null);
});

test('USB result is isolated from older and manager attempts, including rejected archives', () => {
    const success = ['NAC USB update, 2026-12-08 23:08:11', 'NAC release 11', 'appserver: installed 11 (was 6)',
        'usbupdate: installed 11 (was 6)', 'selftest: ok'];
    const info = updateInfo(success.concat('NAC manager package update, 2026-12-12 16:54:37', 'NAC release 13'));
    assert.equal(info.title, 'Update complete');
    assert.equal(info.date, '8 Dec 2026');
    assert.equal(info.release, '11');
    assert.equal(info.installed, 2);
    const failed = updateInfo(success.concat('NAC USB update, 2026-12-16 00:14:05',
        'nac-release-14.tar.gz: invalid NAC release archive'));
    assert.equal(failed.title, 'Invalid archive');
    assert.equal(failed.attempted, true);
    assert.equal(failed.release, '14');
    assert.equal(failed.installed, 0);
    assert.equal(failed.lines.length, 1);
    assert.equal(updateInfo(['topswipe: installed 11']).title, 'No USB result');
    assert.equal(updateInfo(success.concat('aafs: install.sh failed')).title, 'Check update log');
});

test('Custom swipe geometry and unlisted sensitivity values are kept exact', () => {
    const settings = ['ZONE_X0', 'ZONE_X1', 'ZONE_Y0', 'ZONE_Y1'].map((key, i) =>
        ({key, type: 'int', min: 0, max: i < 2 ? 1920 : 720, default: [0, 1700, 0, 85][i]}));
    const presets = areaPresets(settings);
    assert.deepEqual(presets.map(p => areaName(settings, p.values)), ['Top bar', 'Left edge', 'Right edge']);
    assert.equal(areaName(settings, {...presets[0].values, ZONE_Y1: 200}), 'Custom top bar');
    assert.deepEqual(areaPresets(settings.slice(1)), []);
    assert.deepEqual(sensitivity({min: 5, max: 1000}, 81), {plus: 80, minus: 140, label: '81 px'});
});

test('Update files from the phone: the names the USB updater takes, and going back asks first', () => {
    assert.deepEqual(updateFile('nac-release-22.tar.gz'), {kind: 'release', name: '', version: '22'});
    assert.deepEqual(updateFile('nac-update-aa-wifi-7.tar.gz'), {kind: 'app', name: 'aa-wifi', version: '7'});
    assert.deepEqual(updateFile('nac-speedmap-hu-20261201.dat'), {kind: 'map', name: 'hu', version: '20261201'});
    ['nac-release-22 (1).tar.gz', 'nac-update-all-3.tar.gz', 'nac-update-x-.tar.gz', 'nac-speedmap-hu-2026.dat',
        'nac-remove-topswipe.txt', 'nac-release-22.tar'].forEach(name => assert.equal(updateFile(name), null, name));
    const apps = [{app: 'appserver', version: '17'}, {app: 'topswipe', version: '3'}, {app: 'aanav', version: 'manager'}];
    assert.equal(olderText(updateFile('nac-release-17.tar.gz'), apps), '');
    assert.equal(olderText(updateFile('nac-release-16.tar.gz'), apps),
        'NAC release 16 is older than what is installed (appserver: 17).');
    assert.equal(olderText(updateFile('nac-update-topswipe-2.tar.gz'), apps),
        'topswipe 2 is older than what is installed (topswipe: 3).');
    assert.equal(olderText(updateFile('nac-update-topswipe-3.tar.gz'), apps), '');
    assert.equal(olderText(updateFile('nac-update-aanav-1.tar.gz'), apps), '');
    assert.equal(olderText(updateFile('nac-speedmap-hu-20200101.dat'), apps), '');
});

// The phone address on the NAC's screen; this code was read back with OpenCV's QR decoder
// (2026-12-19), as were codes of versions 1-6 and all eight masks.
const QR_GOLDEN = [
    '#######...##.#..#..##.#######',
    '#.....#.#.###.####.#..#.....#',
    '#.###.#..##.###.#..##.#.###.#',
    '#.###.#..#######....#.#.###.#',
    '#.###.#.#.##..#..#.##.#.###.#',
    '#.....#.....##...#.##.#.....#',
    '#######.#.#.#.#.#.#.#.#######',
    '.........##..##.##.#.........',
    '#.#.#.#...###.##.###....#..#.',
    '.##.##.#.#.#..##.##...##.#..#',
    '.#...##.##.#.#...##.#####.###',
    '.#####.#..#....#.##..###.#.#.',
    '##....#######...###...##.#.##',
    '..#..#..####.#.####...##.##.#',
    '...##.###.#...###.#.#......##',
    '####....#..#.##.##..##..##.#.',
    '...#.########.##.####.#....##',
    '.#.#.#....###.##.##..###..#.#',
    '#.##.##.#...##...##.##...#.##',
    '.#..##.#.####..#.###.###.#.#.',
    '#.##.####.##....###.#####....',
    '........#.#.##.##...#...#.###',
    '#######....##.####.##.#.##.##',
    '#.....#..###.##.#####...##.#.',
    '#.###.#.##..#.##..#.######.#.',
    '#.###.#..##.#.##...#.#..##...',
    '#.###.#.###.#.#..#..##..###.#',
    '#.....#..##....#....##...#.#.',
    '#######.##..#...#...###..#.##'
];

test('QR codes: byte mode, level M, the smallest version, the same modules as the decoded reference', () => {
    const code = qrCode('http://192.168.100.29:18303/');
    const rows = [];
    for (let y = 0; y < code.size; y++) {
        let row = '';
        for (let x = 0; x < code.size; x++) { row += code.dark(x, y) ? '#' : '.'; }
        rows.push(row);
    }
    assert.deepEqual(rows, QR_GOLDEN);
    assert.equal(code.version, 3);
    assert.deepEqual([1, 14, 15, 26, 27, 42, 43, 62, 63, 84, 85, 106].map(n => qrCode('x'.repeat(n)).version),
        [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6]);
    assert.equal(qrCode('x'.repeat(107)), null);
    assert.deepEqual(qrBytes('a' + String.fromCharCode(0x151)), [0x61, 0xC5, 0x91]);
    // the format bits next to the top-left finder: level M and the mask, BCH-coded and masked
    for (let mask = 0; mask < 8; mask++) {
        const forced = qrCode('http://10.0.0.2:18303/', mask);
        let bits = 0;
        const read = [[8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8], [7, 8], [5, 8], [4, 8], [3, 8],
            [2, 8], [1, 8], [0, 8]];
        read.forEach(([x, y], i) => { if (forced.dark(x, y)) { bits |= 1 << i; } });
        assert.equal((bits ^ 0x5412) >>> 10, mask, 'mask ' + mask);
    }
});
