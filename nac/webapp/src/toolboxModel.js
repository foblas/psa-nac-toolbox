// Presets only change the four edges. The native coordinate range comes from
// the installed app, independent of the browser's own SD/HD/WHD viewport.
const edges = ['ZONE_X0', 'ZONE_X1', 'ZONE_Y0', 'ZONE_Y1'];

export function areaPresets(settings) {
    const bounds = {};
    (settings || []).forEach(s => { if (s.type === 'int') { bounds[s.key] = s; } });
    if (!edges.every(k => bounds[k])) { return []; }
    const w = bounds.ZONE_X1.max;
    const h = bounds.ZONE_Y1.max;
    const strip = Math.round(w * 0.075);
    return [
        {title: 'Top bar', values: edges.map(k => bounds[k].default)},
        {title: 'Left edge', values: [0, strip, 0, h]},
        {title: 'Right edge', values: [w - strip, w, 0, h]}
    ].filter(p => p.values[0] < p.values[1] && p.values[2] < p.values[3] &&
        edges.every((k, i) => p.values[i] >= bounds[k].min && p.values[i] <= bounds[k].max))
        .map(p => {
            const values = {};
            edges.forEach((k, i) => { values[k] = p.values[i]; });
            return {title: p.title, values};
        });
}

export function areaName(settings, values) {
    const match = areaPresets(settings).filter(p => edges.every(k => p.values[k] === values[k]))[0];
    if (match) { return match.title; }
    const top = edges.every(k => typeof values[k] === 'number') && values.ZONE_X0 === 0 &&
        values.ZONE_Y0 === 0 && values.ZONE_X1 > values.ZONE_Y1 * 3;
    return top ? 'Custom top bar' : 'Custom area';
}

// Smaller travel per volume step means greater sensitivity. The middle stop
// is the shipped 80 px. Non-preset values remain exact until a button is tapped.
const travel = [1000, 480, 240, 140, 80, 48, 30, 18, 10, 5];
export function sensitivity(setting, value) {
    let plus = null, minus = null;
    travel.forEach(px => {
        if (px < setting.min || px > setting.max) { return; }
        if (px < value && plus === null) { plus = px; }
        if (px > value) { minus = px; }
    });
    const index = travel.indexOf(value);
    return {plus, minus, label: index < 0 ? value + ' px' : (index + 1) * 10 + '%'};
}

// settings.json contains only the last 20 lines. Never attach a result to an
// earlier attempt, or present the updater program's version as a release.
export function updateInfo(log) {
    const lines = [];
    let header = null;
    for (let i = log.length - 1; i >= 0; i--) {
        const match = /^NAC (USB|manager package) update, (.+)$/.exec(log[i]);
        if (match) {
            if (match[1] === 'USB') { header = match[2]; break; }
            lines.length = 0;
        } else if (log[i] && log[i] !== 'selftest: ok') { lines.unshift(log[i]); }
    }
    if (!header) {
        return {title: 'No USB result', date: 'No recent entry', release: 'Unknown', lines: []};
    }
    const date = /^(\d{4})-(\d\d)-(\d\d)/.exec(header);
    const months = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
    const when = date && months[+date[2] - 1] ? +date[3] + ' ' + months[+date[2] - 1] + ' ' + date[1] : header;
    let release = '', attempted = '', installed = 0, unchanged = 0, removed = 0;
    const issues = [];
    lines.forEach(line => {
        const named = /^NAC release (\S+)$/.exec(line);
        const archive = /^nac-release-(.+)\.tar\.gz: /.exec(line);
        if (archive) { attempted = archive[1]; }
        if (named) { release = named[1]; }
        else if (/^[^:]+: installed \S+/.test(line)) { installed++; }
        else if (/^[^:]+: \S+ is already installed$/.test(line)) { unchanged++; }
        else if (/^[^:]+: removed\b/.test(line)) { removed++; }
        else { issues.push(line); }
    });
    const invalid = issues.some(line => /invalid NAC release archive/.test(line));
    const title = invalid ? 'Invalid archive' : issues.length ? 'Check update log' :
        installed ? 'Update complete' : removed ? 'Removal complete' : unchanged ? 'Already up to date' : 'Result unknown';
    return {title, date: when, release: release || attempted || 'Unknown', attempted: !!attempted,
        lines, installed, unchanged, removed, issues: issues.length, invalid};
}
