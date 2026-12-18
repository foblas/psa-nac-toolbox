import {areaName, areaPresets} from './toolboxModel.js';

// Presentation only. The server owns setting types, limits, labels and availability.
// Each platform can supply one or both apps. Keep their original identities for POSTs.
const platforms = [
    {key: '#android', title: 'Android Auto', wireless: 'aawifi', display: 'aafs'}
];

function page(key, title, icon, apps, rows) {
    return {key, title, icon, apps, rows, links: []};
}

function rowsOf(apps) {
    const rows = [];
    apps.forEach(app => (app.settings || []).forEach(setting => rows.push({app, setting})));
    return rows;
}

// Split a subset into a child view. Unrecognised settings always stay reachable.
function split(parent, key, title, select) {
    const rows = parent.rows.filter(row => select(row.setting.key));
    if (!rows.length) { return; }
    parent.rows = parent.rows.filter(row => !select(row.setting.key));
    const child = page(key, title, parent.icon, parent.apps, rows);
    if (parent.platform) { child.platform = parent.platform; }
    parent.links.push(child);
}

export function catalog(apps) {
    const tiles = [];
    const byId = name => apps.filter(app => app.app === name)[0];
    platforms.forEach(platform => {
        const members = [byId(platform.wireless), byId(platform.display)].filter(Boolean);
        if (!members.length) { return; }
        const item = page(platform.key, platform.title, 'phone', members, rowsOf(members));
        item.platform = platform;
        split(item, platform.key + '-advanced', 'Advanced', key => key !== 'WIRELESS' && key !== 'FULLSCREEN');
        tiles.push(item);
    });

    function add(app) {
        const id = app.app;
        const item = page(id, app.title, id, [app], rowsOf([app]));
        if (id === 'usbupdate') {
            const result = page('#result', 'Update log', 'usbupdate', [app], []);
            result.links.push(page('#log', 'All logs', 'logs', [], []));
            item.links.push(result);
        } else if (id === 'aanav') {
            item.title = 'Navigation';
            split(item, '#guidance', 'Advanced', key => key !== 'ENABLED' && key !== 'CLUSTER');
        } else if (id === 'topswipe') {
            split(item, '#zone', 'Swipe area', key => key.indexOf('ZONE_') === 0);
            split(item, '#gesture', 'Gesture settings', key => key !== 'ENABLED');
            item.links.forEach(child => {
                if (child.key === '#zone' && areaPresets(app.settings).length) {
                    split(child, '#bounds', 'Custom area', () => true);
                }
                if (child.key === '#gesture') {
                    split(child, '#movement', 'Advanced', key => key !== 'AXIS' && key !== 'INVERT');
                }
            });
        }
        tiles.push(item);
    }
    ['aanav', 'topswipe', 'usbupdate'].map(byId).filter(Boolean).forEach(add);
    tiles.push(page('#log', 'Logs', 'logs', [], []));
    if (byId('appserver')) { add(byId('appserver')); }
    apps.forEach(app => {
        if (!tiles.some(tile => tile.apps.indexOf(app) >= 0)) { add(app); }
    });
    if (tiles.length > 6) {
        const more = page('#more', 'More', 'more', [], []);
        more.links = tiles.splice(5);
        tiles.push(more);
    }
    return tiles;
}

export function summary(item, values) {
    if (item.apps.some(app => app.problem)) { return 'Settings unreadable'; }
    if (item.platform) {
        const wireless = values[item.platform.wireless];
        const display = values[item.platform.display];
        const parts = [];
        if (wireless && typeof wireless.WIRELESS === 'boolean') {
            parts.push(wireless.WIRELESS ? 'Wireless on' : 'Wireless off');
        }
        if (display && typeof display.FULLSCREEN === 'boolean') {
            parts.push(display.FULLSCREEN ? 'Full screen' : 'Standard');
        }
        if (parts.length) { return parts.join(' · '); }
    }
    if (item.key === '#log') { return 'Copy to USB, update log'; }
    if (item.key === '#more') { return item.links.length + ' more apps'; }
    const app = item.apps[0];
    const v = values[app.app];
    if (v && typeof v.ENABLED === 'boolean') {
        if (!v.ENABLED) { return 'Off'; }
        if (app.app === 'aanav') { return v.CLUSTER ? 'On the cluster' : 'Directions on'; }
        if (app.app === 'topswipe') { return areaName(app.settings, v); }
        if (app.app === 'speedlimit') { return 'Map limits on'; }
        return 'Enabled';
    }
    if (app.running !== null) { return app.running ? 'Running' : 'Not running'; }
    return app.version === 'manager' ? 'Installed by manager' : app.version ? 'Version ' + app.version : 'Installed';
}
