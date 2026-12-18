import {render} from 'react-dom';
import {useLayoutEffect, useState} from 'react';
import App from './App';
import css from './styles';
import {createSocketBridge} from './shared/socketBridge';
import {BRANDS, DEFAULT_THEME, themeCss, themeFor} from './shared/theme';
import {readPalette} from './model';

// nac-appserver on the NAC: the page talks to it only, never to the bridge. Opened on a phone
// (http://<NAC>:18303/, from the bridge's /nac), the launcher nac-page.html sets NAC_ENDPOINT
// to the address it came from.
export const ENDPOINT = (typeof window !== 'undefined' && window.NAC_ENDPOINT) || 'ws://127.0.0.1:18300/';

// The contract with the bridge's web app (NAC_SETTINGS_PLAN.md, "Opening it and going back"):
// the app writes this script into a full-screen iframe and posts
//     {type: 'nac-open', theme: {fill, bright, text, dim, chip}}
// when it is open, and {type: 'nac-theme', theme: ...} when the ambience changes. Back posts
// the string 'nac-close' to the parent, which removes the iframe. Opened on its own (no
// parent), Back reloads, which brings back whatever the browser's start page loads.
// postMessage may arrive after QtWebKit paints "Reading the settings...".
// Older Bridge versions and the standalone loader expose Device on the parent.
function openingTheme() {
    try {
        const frame = window.frameElement;
        const raw = frame && frame.getAttribute('data-nac-palette');
        const palette = raw && readPalette(JSON.parse(raw));
        if (palette) { return {key: 'posted', palette}; }
    } catch (error) { /* Try the native ambience instead. */ }
    try {
        const device = window.parent.Device;
        if (device) { return themeFor(BRANDS[device.GetCarBrand()], device.GetHMITheme()); }
    } catch (error) { /* Native getters may be unavailable. */ }
    return DEFAULT_THEME;
}

function Themed({children}) {
    const [theme, setTheme] = useState(openingTheme);
    // The bridge posts nac-open immediately after document.close(). Register during
    // mount so that the first palette cannot arrive before a deferred effect runs.
    useLayoutEffect(() => {
        function message(event) {
            const data = event && event.data;
            if (data && data.type === 'nac-ambience' && event.source === window.parent &&
                typeof data.brand === 'number' && typeof data.id === 'number') {
                setTheme(themeFor(BRANDS[data.brand], data.id));
                return;
            }
            if (!data || (data.type !== 'nac-open' && data.type !== 'nac-theme')) { return; }
            const palette = readPalette(data.theme);
            setTheme(palette ? {key: 'posted', palette} : DEFAULT_THEME);
        }
        window.addEventListener('message', message, false);
        return () => window.removeEventListener('message', message, false);
    }, []);
    return <div className="nac-app" data-theme={theme.key}><style type="text/css">{themeCss(css, theme)}</style>
        {children}</div>;
}

function close() {
    if (window.parent && window.parent !== window) {
        window.parent.postMessage('nac-close', '*');
    } else {
        window.location.reload();
    }
}

// On a phone (the launcher set NAC_ENDPOINT, ws://<NAC>:18303/), nac-appserver also serves the
// logs as one download there: GET /logs.zip. On the NAC there is nowhere to put a download.
export function logsUrl(endpoint) {
    return typeof endpoint === 'string' && endpoint.indexOf('ws://') === 0 ?
        'http://' + endpoint.slice(5).replace(/\/?$/, '/') + 'logs.zip' : null;
}

// Renders the page into container (default: the body); returns the cleanup. options:
// {endpoint, WebSocket, onClose, logsUrl} for tests.
export function start(container, options) {
    const settings = options || {};
    const target = container || document.body;
    const bridge = createSocketBridge(settings.endpoint || ENDPOINT, {WebSocket: settings.WebSocket});
    const download = 'logsUrl' in settings ? settings.logsUrl :
        logsUrl(typeof window !== 'undefined' && window.NAC_ENDPOINT);
    render(<Themed><div className="app-shell"><App bridge={bridge} onClose={settings.onClose || close}
        logsUrl={download} /></div></Themed>, target);
    return () => render(null, target);
}

// Started by itself where it is written into a page, unless the page says otherwise first
// (window.NacPageManual, for tests that call start() with their own options).
if (typeof window !== 'undefined' && window.document && window.document.body && !window.NacPageManual) {
    start();
}
