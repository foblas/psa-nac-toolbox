import {Nav, Row, Switch} from './shared/ui';
import {appSummary, versionText, zoneOf} from './model';
import {summary} from './catalog';
import {areaName, updateInfo} from './toolboxModel';
import {repoUrl, repoText, qrSize, qrPath} from './repoLink';

const paths = {
    phone: ['M25 12h26q6 0 6 6v60q0 6-6 6H25q-6 0-6-6V18q0-6 6-6Z', 'M33 20h10M34 76h8M45 31q19 0 29 15M45 43q12 0 18 10M45 55q5 0 8 5'],
    aanav: ['M40 81V66m0-14v-5M53 80q2-9 10-13l18-9', 'M22 80V52q0-20 20-20h35M61 15l17 17-17 17'],
    speedlimit: ['M33 35h12M33 35v12q13-3 13 7 0 8-13 7M60 35q8 0 8 13t-8 13-8-13 8-13Z', 'M48 12a36 36 0 1 1-.1 0Z'],
    topswipe: ['M12 38h14l20-16v47L26 53H12Z', 'M57 33a18 18 0 010 24M67 22a32 32 0 010 46M16 79h63m-56-7-7 7 7 7m49-14 7 7-7 7'],
    usbupdate: ['M19 54v15q0 8 8 8h42q8 0 8-8V54', 'M48 13v46M31 43l17 17 17-17M63 66h4'],
    appserver: ['M12 15h72v27H12ZM12 54h72v27H12Z', 'M24 28h3m12 0h9M24 67h3m12 0h9'],
    logs: ['M20 10h40l16 16v60H20ZM59 12v16h16', 'M34 40h27M34 54h27M34 68h16'],
    more: ['M15 15h26v26H15ZM15 55h26v26H15ZM55 15h26v26H55Z', 'M68 55v26m-13-13h26'],
    about: ['M48 12a36 36 0 1 1-.1 0Z', 'M48 44v26M48 30v1'],
    settings: ['M10 24h18m16 0h42M10 48h43m16 0h17M10 72h14m16 0h46', 'M28 17h16v14H28ZM53 41h16v14H53ZM24 65h16v14H24Z'],
    home: ['M14 14h26v26H14ZM14 56h26v26H14Z', 'M56 14h26v26H56ZM56 56h26v26H56Z']
};

export function Icon({name}) {
    const path = paths[name] || paths.home;
    return <svg viewBox="0 0 96 96" aria-hidden="true" fill="none" stroke-width="4"
        stroke-linecap="round" stroke-linejoin="round" className="np-icon">
        <path stroke="#eef3f7" d={path[0]} /><path className="np-accent" d={path[1]} />
    </svg>;
}

export function Home({items, values, showStatus, open, log, phone}) {
    return <nav className="np-tiles" aria-label="Apps">{items.map((item, i) =>
        <button type="button" className="np-tile" key={item.key} data-key={item.key} onClick={() => open(item.key)}
            style={{left: (i % 3) * 33.83 + '%', top: i < 3 ? '0%' : '52%'}}>
            <Icon name={item.icon} /><span className="st-ititle">{item.title}</span>
            {showStatus ? <span className={item.apps.some(app => app.running) ? 'st-isum np-running' : 'st-isum'}>
                {item.key === 'usbupdate' ? updateInfo(log).title :
                    item.key === '#log' && phone ? 'Download or copy to USB' : summary(item, values)}</span> : null}
        </button>)}</nav>;
}

export function Settings({apps, showStatus, toggle, open, about}) {
    return <div>
        <Row label="Home screen status" tip="Show details below tiles until you close the toolbox." onTap={toggle}>
            <Switch label="Home screen status" on={showStatus} onToggle={toggle} />
        </Row>
        <h2 className="np-pick-title">Installed apps</h2>
        <Nav label="Installed apps" items={apps.map(app => ({key: app.app, title: app.title, summary: appSummary(app)}))}
            onOpen={open} />
        <Nav label="About" items={[{key: '#about', title: 'About', summary: repoText}]} onOpen={about} />
    </div>;
}

// The project page's QR code, made by tools/make_repo_qr.py, with a white 4-module quiet zone.
function RepoQr() {
    const side = qrSize + 8;
    return <svg viewBox={'-4 -4 ' + side + ' ' + side} className="np-qr" role="img" aria-label={'QR code of ' + repoUrl}
        shape-rendering="crispEdges" data-testid="np-qr">
        <rect x="-4" y="-4" width={side} height={side} fill="#fff"/>
        <path d={qrPath} fill="#000"/>
    </svg>;
}

export function AboutSummary() {
    return <div className="np-visual"><div>
        <RepoQr/>
        <div className="np-caption">Scan with your phone</div>
        <div className="np-zone-text">{repoText}</div>
    </div></div>;
}

// On the NAC the link is text: opening it would take the NAC's browser away from the page.
export function About({phone}) {
    return <div className="np-about">
        <section className="np-facts">
            <div className="np-fact"><div className="np-fact-label">Project page</div>
                <div className="np-fact-value">{phone ?
                    <a href={repoUrl} target="_blank" rel="noopener" data-testid="np-repo-link">{repoText}</a> :
                    <span data-testid="np-repo-link">{repoText}</span>}</div></div>
            <div className="np-fact"><div className="np-fact-label">What you find there</div>
                <div className="np-fact-value">Source code, guides, releases and issue reports</div></div>
        </section>
        {!phone && <div className="np-zone-text">Scan the code with your phone to open the page.</div>}
        {phone && <div className="np-about-qr"><RepoQr/></div>}
    </div>;
}

export function SwipeSummary({item, values, compact}) {
    const swipe = values.topswipe || {};
    const zone = zoneOf('topswipe', swipe);
    const vertical = swipe.AXIS === 'y';
    const raise = vertical ? (swipe.INVERT ? 'down' : 'up') : (swipe.INVERT ? 'left' : 'right');
    const precise = item.key === '#bounds';
    const b = zone.box;
    return <div className={compact ? 'np-compact' : 'np-visual'}><div className="np-zone"
        data-testid={compact ? 'np-zone-compact' : 'np-zone'} aria-label={zone.text}>
        <div className="np-screen" aria-hidden="true">
            <svg viewBox="0 0 340 142" preserveAspectRatio="none" className="np-guides">
                <path d="M58 6v128M282 6v128M6 38h328M6 104h328" stroke="#374751" stroke-width="2"/>
            </svg>
            <div className={'np-area' + (zone.on ? '' : ' np-off')}
                style={{left: b.left, top: b.top, width: b.width, height: b.height}} />
            <svg viewBox="0 0 340 142" className="np-guides">
                <path d="M121 71h98m-82-15-16 15 16 15m66-30 16 15-16 15" fill="none"
                    className="np-accent" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"
                    transform={vertical ? 'rotate(90 170 71)' : undefined}/>
            </svg>
        </div>
        <div className="np-caption">{areaName(item.apps[0].settings, swipe)}</div>
        <div className="np-zone-text">{precise ?
            (zone.x1 - zone.x0) + ' x ' + (zone.y1 - zone.y0) + ' px' :
            vertical ? 'Vertical swipe' : 'Horizontal swipe'}</div>
        <div className="np-zone-text">{precise ?
            'From ' + zone.x0 + ', ' + zone.y0 + ' to ' + zone.x1 + ', ' + zone.y1 :
            'Swipe ' + raise + ' to turn up the volume'}</div>
    </div></div>;
}

function Display({full}) {
    return <svg viewBox="0 0 340 142" className="np-map" aria-hidden="true">
        <rect x="1" y="1" width="338" height="140" rx="8" fill="#060b11" stroke="#8297a9" stroke-width="2"/>
        <rect x="7" y="7" width="326" height="128" fill="#20364a"/>
        <path d="M7 49L90 7H7M199 135L294 7H333V135" fill="#204340"/>
        <path d="M10 123L99 9M9 60L331 90M51 133L176 9M249 133L306 9M90 133L213 9M9 10L230 122M180 11L326 59"
            stroke="#506170" stroke-width="5" fill="none"/>
        <path d="M40 132L115 65L213 65L270 10" fill="none" className="np-accent" stroke-width="9"/>
        <path d="M171 50l24 15-24 15 5-15Z" fill="#fff" stroke="#0d2236" stroke-width="2"/>
        {!full && <path fill="#060b11" d="M7 7h54v128H7ZM279 7h54v128h-54Z"/>}
    </svg>;
}

export function PlatformSummary({item, values, compact}) {
    const display = values[item.platform.display];
    const hasDisplay = display && typeof display.FULLSCREEN === 'boolean';
    const advanced = item.key !== item.platform.key;
    const managed = item.apps.length > 1 && item.apps.every(app => app.version === 'manager' && app.running === null);
    return <div className={compact ? 'np-compact np-platform-summary' : 'np-visual np-platform-summary'}><div>
        {hasDisplay ? <Display full={display.FULLSCREEN && display.HIDE_COLUMNS !== false}/> : <Icon name={item.icon}/>}
        <div className="np-caption">{summary(item, values)}</div>
        {managed ? <div className="np-head">Both apps installed by NAC Manager</div> :
            item.apps.map(app => <div key={app.app} className="np-head">
            {app.app === item.platform.wireless ? 'Wireless' : 'Display'} · {versionText(app.version)}
            {app.running === true ? ' · running' : app.running === false ? ' · not running' : ''}
        </div>)}
        {advanced && item.apps.some(app => app.apply === 'restart') &&
            <div className="np-zone-text">Applying changes may interrupt Android Auto.</div>}
    </div></div>;
}

export function NavigationSummary({item, values, compact}) {
    const app = item.apps[0];
    const nav = values.aanav || {};
    const enabled = nav.ENABLED;
    const caption = app.problem || typeof enabled !== 'boolean' ? summary(item, values) :
        !enabled ? 'Directions off' : nav.CLUSTER ? 'On the cluster' : 'Directions on';
    return <div className={compact ? 'np-compact np-navigation' : 'np-visual np-navigation'}><div>
        {compact && item.key === '#guidance' ? <Icon name="aanav"/> :
            <svg className="np-map" viewBox="0 0 340 142" aria-hidden="true">
                <rect x="2" y="2" width="336" height="138" rx="38" fill="#060b11" stroke="#4b6378" stroke-width="3"/>
                <g fill="none" stroke-linecap="round">
                    <path d="M37 106a45 45 0 1 1 64 0M239 106a45 45 0 1 1 64 0" stroke="#4b6378" stroke-width="7"/>
                    <path d="M37 106a45 45 0 0 1 0-64M303 106a45 45 0 0 0 0-64" className="np-accent" stroke-width="7"/>
                    <path d="M69 74L44 62M271 74l24-12" stroke="#eef3f7" stroke-width="5"/>
                    <rect x="126" y="16" width="88" height="110" rx="10" stroke="#304658" stroke-width="2"/>
                    <path d="M149 94V65Q149 49 165 49H194M180 35L194 49 180 63"
                        className={enabled && nav.CLUSTER ? 'np-accent' : ''} stroke="#4b5d6e" stroke-width="7"/>
                </g>
            </svg>}
        <div className="np-caption">{caption}</div>
        <div className="np-head">{versionText(app.version)}</div>
        {app.apply === 'restart' && <div className="np-zone-text">Applying changes may restart Android Auto.</div>}
    </div></div>;
}

export function SpeedSummary({item, values, compact}) {
    const app = item.apps[0];
    const on = (values.speedlimit || {}).ENABLED;
    const state = statusOf(app, 'STATE');
    const limit = /^(\d+) km\/h/.exec(state);
    return <div className={compact ? 'np-compact np-speed-summary' : 'np-visual np-speed-summary'}><div>
        {limit ? <svg viewBox="0 0 96 96" aria-label={limit[1] + ' km/h'} className="np-icon np-sign">
            <circle cx="48" cy="48" r="41" fill="#fff" stroke="#d6322b" stroke-width="10"/>
            <text x="48" y="60" text-anchor="middle" fill="#111" font-weight="bold"
                font-size={limit[1].length > 2 ? 30 : 36} font-family="sans-serif">{limit[1]}</text>
        </svg> : <Icon name="speedlimit"/>}
        <div className="np-caption">{on ? 'Map limits on' : 'Map limits off'}</div>
        <div className="np-head">{versionText(app.version)}</div>
        {on ? !compact && state && <div className="np-zone-text">{state}</div> :
            <div className="np-zone-text">The NAC’s own navigation sends the limit.</div>}
    </div></div>;
}

function statusOf(app, key) {
    const s = (app.settings || []).filter(setting => setting.key === key && setting.type === 'status')[0];
    return s ? String(s.value) : '';
}

// Read-only facts, stacked so long values wrap between words. One map per line.
export function SpeedStatus({rows}) {
    if (!rows.length) { return null; }
    return <section className="np-facts">{rows.map(row => {
        const s = row.setting;
        const lines = s.key === 'MAPS' ? String(s.value).split(', ') : [String(s.value)];
        return <div key={s.key} className="np-fact" data-status={s.key}>
            <div className="np-fact-label">{s.key === 'STATE' ? 'Now' : s.key === 'MAPS' ? 'Installed maps' : s.label}</div>
            {lines.map((line, i) => <div key={i} className="np-fact-value">{line}</div>)}
        </div>;
    })}</section>;
}

export function ServiceSummary({app, compact}) {
    const readOnly = app.settings && app.settings.length > 0 && app.settings.every(s => s.type === 'status');
    return <div className={compact ? 'np-compact' : 'np-visual'}><div>
        <Icon name="appserver"/>
        <div className={'np-caption' + (app.running ? ' np-running' : '')}>
            {app.running === null ? 'App service' : app.running ? 'Running' : 'Not running'}
        </div>
        <div className="np-head">{versionText(app.version)}{readOnly && ' · read-only'}</div>
    </div></div>;
}

export function Preview({item, values, update, remote}) {
    if (item.icon === 'aanav') { return <NavigationSummary item={item} values={values}/>; }
    if (item.platform) { return <PlatformSummary item={item} values={values}/>; }
    if (item.key === 'appserver') { return <ServiceSummary app={item.apps[0]}/>; }
    if (item.key === '#about') { return <AboutSummary/>; }
    if (item.key === 'speedlimit' && !item.apps[0].problem && item.apps[0].settings && item.apps[0].settings.length) {
        return <SpeedSummary item={item} values={values}/>;
    }
    if (item.key === '#log') {
        return <div className="np-visual"><div><Icon name="logs"/>
            <div className="np-caption">Save before restart</div>
            <div className="np-zone-text">Most logs are cleared when the NAC restarts.</div>
        </div></div>;
    }
    if (item.icon === 'topswipe') { return <SwipeSummary item={item} values={values}/>; }
    if (update) {
        return <div className="np-visual"><div><Icon name="usbupdate"/>
            <div className="np-caption">{item.key === '#result' ? 'USB update log' : update.title}</div>
            <div className="np-zone-text">{remote && item.key !== '#result' && 'Last USB update · '}{update.date}</div>
        </div></div>;
    }
    return <div className="np-visual"><div>
        <Icon name={item.icon} />
        {item.apps.map(app => <div key={app.app} className="np-info">
            <strong>{app.title}</strong>
            <div className="np-head">{versionText(app.version)}
                {app.running === true ? ' · running' : app.running === false ? ' · not running' : ''}
                {app.settings && app.settings.length ? (app.settings.some(s => s.type !== 'status') ?
                    (app.apply === 'reload' ? ' · changes are used at once' :
                        app.apply === 'restart' ? ' · changes may restart the app' : ' · changes are used from the next start') :
                    ' · read-only') : ''}
            </div>
        </div>)}
    </div></div>;
}
