// NAC ambience theming, following the factory start page (C:\GIT\NAC_orginal_page):
// Device.GetCarBrand() picks the brand, Device.GetHMITheme() the ambience id within it, and
// HMI.Settings fires "themeSet" when the driver changes the ambience. Every ambience is a dark
// background with one accent colour. Match the dark surfaces to the factory side panels.
// The CSS has no variables (Qt5WebKit), so themed CSS is the base CSS with those hex values
// replaced. Fonts are not themed.

// Base accent family in the stylesheets: fill, bright (borders/highlights), light text,
// selected-entry background and "on" chip background.
const BASE = {fill: '#2f7fc4', bright: '#4aa3f0', text: '#9fd0ff', dim: '#24435f', chip: '#20364a'};
const BACKGROUND = '#17212b';

// Device.GetCarBrand() -> brand key, as in the factory page.
export const BRANDS = {0: 'AP', 1: 'AC', 2: 'DS', 4: 'OP', 5: 'VX'};
const BRAND_NAMES = {AP: 'Peugeot', AC: 'Citroën', DS: 'DS', OP: 'Opel', VX: 'Vauxhall'};

// Ambience id -> [name, fill, bright], from the factory page's theme.local and the accent
// and text colours of each ambiance stylesheet. Fills are darkened where white button text
// would be unreadable on the original colour (orange, lime, gold).
// Additional IDs from https://developer.groupe-psa.io/webportal/v1/overview/infotainment-system/
// Krypto yellow was sampled on the NAC. Opel/Vauxhall colours approximate the previews.
// DS Ruby follows the red preview despite the table's conflicting "Blue" label.
const OPEL = {0: ['Red / Grey', '#6b6b6b', '#ff5363'], 1: ['PHEV/BEV', '#bb0419', '#e8394d']};
export const AMBIENCES = {
    AC: {0: ['Orange', '#c96a12', '#feb73f'], 1: ['Red', '#bb0419', '#e8394d'], 2: ['Blue', '#017d98', '#1fb3d4'],
        3: ['Brown', '#6b4a35', '#a5795c'], 4: ['PHEV/BEV', '#317373', '#4fb0b0'], 5: ['Red', '#bb0419', '#e8394d'],
        6: ['Blue', '#017d98', '#1fb3d4'], 7: ['Brown', '#6b4a35', '#a5795c']},
    AP: {0: ['Blue', '#048ee5', '#3fb4ff'], 1: ['Copper', '#8f6a55', '#c9a088'], 2: ['Red', '#d31324', '#ff5363'],
        3: ['Green', '#6f9600', '#b5ec1a'], 4: ['PHEV/BEV', '#009abe', '#33c4e6'], 5: ['Krypto', '#747500', '#b2b409'],
        8: ['BOOST', '#d31324', '#ff5363'],
        9: ['Zen', '#8a7468', '#cdb5a0']},
    DS: {0: ['Gold', '#a2843f', '#f1d384'], 1: ['Red / Champagne', '#cc003d', '#ff4d7e'], 2: ['Ruby', '#cc003d', '#ff4d7e'],
        3: ['Sapphire', '#22838b', '#5fd0d9'], 8: ['Titanium', '#cc003d', '#ff4d7e'], 9: ['Violet', '#6a5fd6', '#b2abff']},
    OP: OPEL,
    VX: OPEL
};

function rgb(hex) {
    return [1, 3, 5].map(index => parseInt(hex.substr(index, 2), 16));
}
// Mix of two colours: part 0 gives a, 1 gives b.
export function mix(a, b, part) {
    const x = rgb(a);
    const y = rgb(b);
    return '#' + x.map((value, index) => {
        const channel = Math.round(value + (y[index] - value) * part);
        return (channel < 16 ? '0' : '') + channel.toString(16);
    }).join('');
}
// The five accent colours for an ambience's fill and bright colour.
export function palette(fill, bright) {
    const background = surface(BACKGROUND, bright);
    return {fill, bright, text: mix(bright, '#ffffff', 0.45), dim: mix(background, fill, 0.35), chip: mix(background, fill, 0.25)};
}

export const DEFAULT_THEME = {key: 'default', label: 'Default', source: 'default', palette: BASE};

// Theme for a brand key and ambience id; an id the brand does not have falls back to its
// first ambience (as the factory page does), an unknown brand to the default theme.
export function themeFor(brand, id) {
    const ambiences = AMBIENCES[brand];
    if (!ambiences) { return DEFAULT_THEME; }
    const themeId = Object.prototype.hasOwnProperty.call(ambiences, id) ? Number(id) : 0;
    const entry = ambiences[themeId];
    return {key: brand.toLowerCase() + '-' + themeId, label: BRAND_NAMES[brand] + ' · ' + entry[0], source: 'native',
        palette: palette(entry[1], entry[2])};
}

// Reads the current ambience from the native Device bridge. Any missing bridge, missing
// getter, exception or out-of-range value gives the default theme. Read-only getters.
export function readTheme() {
    try {
        const device = window.Device;
        if (!device || typeof device.GetCarBrand !== 'function' || typeof device.GetHMITheme !== 'function') {
            return DEFAULT_THEME;
        }
        const brand = BRANDS[device.GetCarBrand()];
        if (!brand) { return DEFAULT_THEME; }
        const id = device.GetHMITheme();
        return themeFor(brand, typeof id === 'number' && id >= 0 && Math.floor(id) === id ? id : 0);
    } catch (error) {
        return DEFAULT_THEME;
    }
}

// Calls onChange when the driver changes the ambience; returns cleanup. Without the event
// API it does nothing. Late events after cleanup are ignored.
export function watchTheme(onChange) {
    let active = true;
    const handler = () => { if (active) { onChange(); } };
    let settings = null;
    try {
        settings = window.HMI && window.HMI.Settings;
        if (settings && typeof settings.addEventListener === 'function') {
            settings.addEventListener('themeSet', handler);
        } else { settings = null; }
    } catch (error) { settings = null; }
    return () => {
        active = false;
        try {
            if (settings && typeof settings.removeEventListener === 'function') { settings.removeEventListener('themeSet', handler); }
        } catch (error) { /* the handler stays inert */ }
    };
}

// The iframe receives only the five palette colours. Use the same bright accent
// to select a surface tint in both apps, including when paired with an older host.
// Red and yellow have charcoal side panels. Blue retains the original CSS.
const TINTS = {
    '#c9a088': [0.30, -0.02, -0.13], '#cdb5a0': [0.24, 0, -0.12],
    '#b5ec1a': [-0.06, 0.04, -0.32], '#33c4e6': [-0.66, 0.05, 0.33],
    '#1fb3d4': [-0.66, 0.05, 0.33], '#4fb0b0': [-0.38, 0.06, 0.02],
    '#5fd0d9': [-0.38, 0.06, 0.02], '#feb73f': [0.28, 0, -0.24],
    '#f1d384': [0.22, 0.04, -0.25], '#a5795c': [0.30, -0.02, -0.13],
    '#b2abff': [0.04, -0.08, 0.34]
};
function surface(hex, bright) {
    if (bright === BASE.bright || bright === '#3fb4ff') {
        return hex;
    }
    // Preserve the lightness steps of the original slate ramp. Fade the tint
    // towards white so secondary labels stay legible on every surface.
    const tint = TINTS[bright] || [0, 0, 0];
    const channels = rgb(hex);
    const g = channels[1];
    const strength = (channels[2] - channels[0]) * Math.min(1, (255 - g) / 160);
    return '#' + tint.map(scale => ('0' + Math.round(g + strength * scale).toString(16)).slice(-2)).join('');
}

// Only design colours are remapped. Status lights, warnings and errors keep
// their semantic colours. Calculate each replacement once per stylesheet.
const SURFACES = [
    '#060b11', '#0b141e', '#0d1a26', '#0f171f', '#101c28', '#111b26', '#132231', '#17212b',
    '#192c3d', '#1a2632', '#1b2834', '#1c2731', '#1e2c39', '#24323f', '#24384a', '#26394a',
    '#2c3a47', '#2c3e4f', '#2e4356', '#304658', '#3a4b5b', '#3b5368', '#4b5b6a', '#4b5d6e',
    '#4b6378', '#6f8294', '#7d8c99', '#8293a3', '#8297a9', '#9fb2c3', '#9fb6cc', '#b3c5d6',
    '#bfd0df', '#cfe0ee', '#cfe8ff', '#dfe7ee', '#eef3f7'
];
const NAMES = Object.keys(BASE);
const PATTERN = new RegExp(NAMES.map(name => BASE[name]).concat(SURFACES).join('|'), 'gi');
export function themeCss(css, theme) {
    if (theme.palette === BASE) { return css; }
    const colours = {};
    NAMES.forEach(name => { colours[BASE[name]] = theme.palette[name]; });
    SURFACES.forEach(hex => { colours[hex] = surface(hex, theme.palette.bright); });
    return css.replace(PATTERN, match => colours[match.toLowerCase()]);
}

// PC preview only: "?ambience=ap-3" shows Peugeot ambience 3 without a NAC.
export function previewTheme(search) {
    const match = /[?&]ambience=([a-z]{2})-(\d+)/i.exec(search || '');
    return match ? themeFor(match[1].toUpperCase(), Number(match[2])) : DEFAULT_THEME;
}
