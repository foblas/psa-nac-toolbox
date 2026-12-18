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

// On a phone (the launcher set NAC_ENDPOINT, ws://<NAC>:18303/), nac-appserver also serves plain
// HTTP there: GET /logs.zip, the logs as one download, and POST /update/<file>, an update to
// install. Its address, http://<NAC>:18303/; null on the NAC, which has nowhere to put a
// download and no files to send.
export function phoneBase(endpoint) {
    // The standalone file launcher also sets NAC_ENDPOINT, to the NAC-only socket.
    if (endpoint === 'ws://127.0.0.1:18300/' || endpoint === 'ws://127.0.0.1:18300') { return null; }
    return typeof endpoint === 'string' && endpoint.indexOf('ws://') === 0 ?
        'http://' + endpoint.slice(5).replace(/\/?$/, '/') : null;
}
export function logsUrl(endpoint) {
    const base = phoneBase(endpoint);
    return base && base + 'logs.zip';
}

// Renders the page into container (default: the body); returns the cleanup. options:
// {endpoint, WebSocket, onClose, phone, http} for tests.
export function start(container, options) {
    const settings = options || {};
    const target = container || document.body;
    const bridge = createSocketBridge(settings.endpoint || ENDPOINT, {WebSocket: settings.WebSocket});
    const phone = 'phone' in settings ? settings.phone :
        phoneBase(typeof window !== 'undefined' && window.NAC_ENDPOINT);
    // the phone launcher's NAC_HTTP (nac-page.html): this page makes no HTTP requests itself
    const http = 'http' in settings ? settings.http : typeof window !== 'undefined' && window.NAC_HTTP || null;
    render(<Themed><div className={phone ? 'app-shell np-remote' : 'app-shell'}><App bridge={bridge} onClose={settings.onClose || close}
        phone={phone} http={http} /></div></Themed>, target);
    return () => render(null, target);
}

// Started by itself where it is written into a page, unless the page says otherwise first
// (window.NacPageManual, for tests that call start() with their own options).
if (typeof window !== 'undefined' && window.document && window.document.body && !window.NacPageManual) {
    start();
}
