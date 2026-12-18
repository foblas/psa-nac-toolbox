// The NAC page's logic, without components: reading nac-appserver's settings.json reply,
// the controls' limits and texts, and the order of writes to settings.json.

// The settings.json API this page was written for (nacpage.json and settings.json "api").
export const API = 1;

const isInt = value => typeof value === 'number' && value % 1 === 0;

// A copy of map with key set to value. ES5 only: the NAC's QtWebKit 5.5 has no Object.assign
// (nor Promise, Map, Set or Symbol; docs/research/NAC_BROWSER.md).
export function put(map, key, value) {
    const out = {};
    for (const name in map) {
        if (Object.prototype.hasOwnProperty.call(map, name)) { out[name] = map[name]; }
    }
    out[key] = value;
    return out;
}
// The same one level down: map[outer][inner] = value.
export function putIn(map, outer, inner, value) {
    return put(map, outer, put(map[outer] || {}, inner, value));
}
const KINDS = {bool: true, int: true, enum: true, status: true};

function validSetting(s) {
    if (!s || typeof s.key !== 'string' || !KINDS[s.type] || typeof s.label !== 'string') { return false; }
    if (s.type === 'status') { return typeof s.value === 'string'; }
    if (s.type === 'bool') { return typeof s.value === 'boolean' && typeof s.default === 'boolean'; }
    if (s.type === 'int') {
        return isInt(s.min) && isInt(s.max) && s.min <= s.max && isInt(s.value) && isInt(s.default);
    }
    return Array.isArray(s.choices) && s.choices.length > 0 && s.choices.every(c => typeof c === 'string') &&
        typeof s.value === 'string' && typeof s.default === 'string';
}

// The GET settings.json data as the page uses it: {api, apps, log}, or {problem} when it
// isn't one this page understands (another API version, or not this service's reply).
export function readSettings(data) {
    if (!data || typeof data !== 'object' || !Array.isArray(data.apps)) {
        return {problem: 'The App service sent no app list.'};
    }
    if (data.api !== API) {
        return {problem: 'This page needs settings API ' + API + ', the App service has ' + data.api + '.'};
    }
    const apps = data.apps.filter(app => app && typeof app.app === 'string').map(app => {
        const settings = Array.isArray(app.settings) ? app.settings.filter(validSetting) : null;
        return {
            app: app.app,
            title: typeof app.title === 'string' && app.title ? app.title : TITLES[app.app] || app.app,
            version: typeof app.version === 'string' ? app.version : '',
            // The process tracked for aanav is the optional monitor. The hook runs inside Android Auto.
            running: app.app !== 'aanav' && typeof app.running === 'boolean' ? app.running : null,
            apply: app.apply === 'reload' || app.apply === 'restart' ? app.apply : 'next start',
            problem: typeof app.problem === 'string' ? app.problem : '',
            settings
        };
    });
    const log = Array.isArray(data.log) ? data.log.filter(line => typeof line === 'string') : [];
    return {api: data.api, apps, log};
}

// Names for the apps without a description of their own (their records in apps/).
export const TITLES = {
    appserver: 'App service',
    usbupdate: 'USB updates',
    aanav: 'Android Auto turns',
    aawifi: 'Wireless Android Auto',
    topswipe: 'Swipe volume'
};

// "manager": installed by nac-uart-manager, not from a USB stick.
// An update file's name as the USB updater takes it (nac/apps/appserver/src/upload.h):
// {kind: 'release'|'app'|'map', name, version}, or null. A phone may have added " (1)" to it.
export function updateFile(file) {
    let m = /^nac-release-([0-9]+)\.tar\.gz$/.exec(file);
    if (m) { return {kind: 'release', name: '', version: m[1]}; }
    m = /^nac-update-([a-z0-9][a-z0-9-]*)-([0-9]+)\.tar\.gz$/.exec(file);
    if (m && m[1] !== 'all') { return {kind: 'app', name: m[1], version: m[2]}; }
    m = /^nac-speedmap-([a-z0-9][a-z0-9-]*)-([0-9]{8})\.dat$/.exec(file);
    if (m && m[1] !== 'all') { return {kind: 'map', name: m[1], version: m[2]}; }
    return null;
}

// Why the file would go back to an older version ('' when it wouldn't). The updater doesn't ask
// for files from the page (as for the PC manager's), so the page asks. apps: settings.json's.
export function olderText(update, apps) {
    if (!update || update.kind === 'map') { return ''; }
    const newer = apps.filter(app => (update.kind === 'release' || app.app === update.name) &&
        /^[0-9]+$/.test(app.version) && +app.version > +update.version)[0];
    if (!newer) { return ''; }
    return (update.kind === 'release' ? 'NAC release ' + update.version : update.name + ' ' + update.version) +
        ' is older than what is installed (' + newer.app + ': ' + newer.version + ').';
}

export function versionText(version) {
    return !version ? 'version unknown' : version === 'manager' ? 'installed by the manager' : 'version ' + version;
}

// One line under an app's name in the list.
export function appSummary(app) {
    const parts = [versionText(app.version)];
    if (app.running === true) { parts.push('running'); }
    if (app.problem) { parts.push('settings unreadable'); } else if (!app.settings) { parts.push('no settings'); }
    return parts.join(' · ');
}

// The step of + and - for an int: about a hundredth of its range, in round numbers.
export function stepOf(setting) {
    const span = setting.max - setting.min;
    return span >= 1000 ? 10 : span >= 200 ? 5 : 1;
}

// Settings that must stay apart from another one, per app: [low key, high key]. Swipe volume
// keeps its old zone when an edge reaches the opposite one (nac/apps/topswipe/src/gesture.c), and
// each POST checks one key only, so the page doesn't let them cross.
export const PAIRS = {
    topswipe: [['ZONE_X0', 'ZONE_X1'], ['ZONE_Y0', 'ZONE_Y1']]
};

// The NAC screen in pixels, as Swipe volume's zone is given (nac/apps/topswipe/src).
export const SCREEN = {w: 1920, h: 720};

// Swipe volume's zone for the drawing of the screen: its edges in pixels (an edge without a
// whole number is the screen's), the box in percent of the screen, and a caption; null for
// other apps.
export function zoneOf(app, values) {
    if (app !== 'topswipe') { return null; }
    const edge = (key, fallback, size) => isInt(values[key]) ? Math.max(0, Math.min(size, values[key])) : fallback;
    const x0 = edge('ZONE_X0', 0, SCREEN.w);
    const x1 = Math.max(x0, edge('ZONE_X1', SCREEN.w, SCREEN.w));
    const y0 = edge('ZONE_Y0', 0, SCREEN.h);
    const y1 = Math.max(y0, edge('ZONE_Y1', SCREEN.h, SCREEN.h));
    const pct = (n, size) => Math.round(n / size * 100000) / 1000 + '%';
    const drag = values.AXIS === 'y' ? 'up and down' : 'left and right';
    return {x0, x1, y0, y1, on: values.ENABLED !== false,
        box: {left: pct(x0, SCREEN.w), width: pct(x1 - x0, SCREEN.w), top: pct(y0, SCREEN.h),
            height: pct(y1 - y0, SCREEN.h)},
        text: (values.ENABLED === false ? 'Off. ' : '') + 'A drag ' + drag + ' that starts in the area changes the ' +
            'volume. Area: ' + (x1 - x0) + ' x ' + (y1 - y0) + ' pixels, from ' + x0 + ',' + y0 + ' to ' + x1 + ',' +
            y1 + ' of the ' + SCREEN.w + ' x ' + SCREEN.h + ' screen.'};
}

// The range an int may take now: its own, narrowed by the other end of its pair.
export function limits(app, setting, values) {
    let lo = setting.min;
    let hi = setting.max;
    (PAIRS[app] || []).forEach(pair => {
        if (pair[0] === setting.key && isInt(values[pair[1]])) { hi = Math.min(hi, values[pair[1]] - 1); }
        if (pair[1] === setting.key && isInt(values[pair[0]])) { lo = Math.max(lo, values[pair[0]] + 1); }
    });
    return {lo, hi: Math.max(lo, hi)};
}

// A typed int: {value} when it is a whole number within lo..hi, else {error}.
export function parseInt10(text, lo, hi) {
    const trimmed = String(text).replace(/^\s+|\s+$/g, '');
    if (!/^-?[0-9]{1,9}$/.test(trimmed)) { return {error: 'A whole number, ' + lo + ' to ' + hi}; }
    const value = Number(trimmed);
    if (value < lo || value > hi) { return {error: 'Must be ' + lo + ' to ' + hi}; }
    return {value};
}

// The help text under a setting's label.
export function rangeText(setting, lo, hi) {
    if (setting.type === 'int') {
        return lo + ' to ' + hi + (lo !== setting.min || hi !== setting.max ? ' (keeps the area from crossing)' : '') +
            ', default ' + setting.default;
    }
    if (setting.type === 'enum') { return 'Default ' + setting.default; }
    return 'Default ' + (setting.default ? 'on' : 'off');
}

// What happened after a save (the POST reply's "applied").
export function appliedText(applied) {
    return applied === 'reloaded' ? 'Saved, in use now' :
        applied === 'restarting' ? 'Saved, applying changes' :
        applied === 'not running' ? 'Saved; used when the app runs' : 'Saved; used from the next start';
}

// The settings' values by key.
export function valuesOf(app) {
    const out = {};
    (app.settings || []).forEach(s => { out[s.key] = s.value; });
    return out;
}

// API 1 writes one key at a time. Expand a swipe range before shrinking it, so
// even moving the entire area past its previous edge never sends a crossed pair.
export function changes(apps, saved, draft) {
    const list = [];
    apps.forEach(app => {
        const name = app.app;
        const before = saved[name];
        const after = draft[name];
        const pairs = PAIRS[name] || [];
        const changed = (app.settings || []).filter(s => s.type !== 'status' && before[s.key] !== after[s.key]);
        function expands(s) {
            return pairs.some(pair => (s.key === pair[0] && after[s.key] < before[s.key]) ||
                (s.key === pair[1] && after[s.key] > before[s.key]));
        }
        changed.filter(expands).concat(changed.filter(s => !expands(s))).forEach(s => {
            list.push({app: name, key: s.key, value: after[s.key]});
        });
    });
    return list;
}

// The logs.json data: {drives, copy}, or null when it isn't this service's reply.
export function readLogs(data) {
    if (!data || typeof data !== 'object' || !Array.isArray(data.drives) || !data.copy ||
        typeof data.copy.state !== 'string') { return null; }
    const size = n => typeof n === 'number' && n >= 0 ? n : 0;
    const text = s => typeof s === 'string' ? s : '';
    return {
        drives: data.drives.filter(d => d && typeof d.id === 'string').map(d => ({id: d.id,
            name: text(d.name) || 'USB drive', size: size(d.size), free: size(d.free)})),
        copy: {state: data.copy.state, files: size(data.copy.files), bytes: size(data.copy.bytes),
            folder: text(data.copy.folder), error: text(data.copy.error)}
    };
}

export function bytesText(n) {
    const units = [[1e9, 'GB'], [1e6, 'MB'], [1e3, 'kB']].filter(unit => n >= unit[0])[0];
    return units ? (Math.round(n / units[0] * 10) / 10) + ' ' + units[1] : n + ' bytes';
}

// The ID is on it too: two drives of one kind have the same name.
export function driveText(drive) {
    return bytesText(drive.free) + ' free of ' + bytesText(drive.size) + ' · ' + drive.id;
}

export function copyText(copy) {
    const files = copy.files + (copy.files === 1 ? ' file' : ' files') + ', ' + bytesText(copy.bytes);
    if (copy.state === 'copying') { return 'Copying... ' + (copy.files ? files : '') + ' Leave the drive plugged in.'; }
    if (copy.state === 'failed') { return 'Not copied: ' + copy.error; }
    return 'Copied ' + files + ' to ' + copy.folder + '. You can remove the drive.';
}

// A theme palette posted by the bridge app ({fill, bright, text, dim, chip}, as its theme.js
// derives them), or null when it isn't one.
export function readPalette(palette) {
    const names = ['fill', 'bright', 'text', 'dim', 'chip'];
    if (!palette || typeof palette !== 'object') { return null; }
    const ok = names.every(name => typeof palette[name] === 'string' && /^#[0-9a-fA-F]{6}$/.test(palette[name]));
    if (!ok) { return null; }
    const out = {};
    names.forEach(name => { out[name] = palette[name].toLowerCase(); });
    return out;
}
