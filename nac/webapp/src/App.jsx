import {useEffect, useRef, useState} from 'react';
import {Frame, Nav, Row, Switch, Choice, Options, Stepper, Button, RefreshButton} from './shared/ui';
import {readSettings, appSummary, versionText, stepOf, limits, parseInt10, rangeText, appliedText, valuesOf,
    changes, put, putIn} from './model';
import Logs from './Logs';
import {catalog, summary} from './catalog';
import {Settings, Home, Icon, Preview, ServiceSummary, PlatformSummary, NavigationSummary, SwipeSummary,
    SpeedSummary, SpeedStatus, About} from './Toolbox';
import {SwipeDetails, UsbDetails, ServiceDetails, GuidanceDetails} from './ToolboxDetails';
import {updateInfo} from './toolboxModel';
import PhoneUpdate from './PhoneUpdate';
import PhoneQr from './PhoneQr';

const settingDescriptions = {
    'topswipe/ZONE_X0': ['Left edge (px)'],
    'topswipe/ZONE_X1': ['Right edge (px)'],
    'topswipe/ZONE_Y0': ['Top edge (px)'],
    'topswipe/ZONE_Y1': ['Bottom edge (px)'],
    'topswipe/STEP_PX': ['Step size (px)', 'Shorter steps increase sensitivity.'],
    'topswipe/DEADZONE_PX': ['Dead zone (px)', 'Distance ignored at the start of a swipe.'],
    'topswipe/MAX_STEPS': ['Step limit', 'Maximum volume steps per touch report.'],
    'aawifi/WIRELESS': ['Wireless Android Auto', 'Restarts Bluetooth'],
    'aafs/FULLSCREEN': ['Full screen', 'Restarts Bluetooth'],
    'aawifi/CLIENT_OFF': ['Pause NAC Wi-Fi', 'Disconnect from other Wi-Fi networks during a wireless session.'],
    'aawifi/IDLE': ['Hotspot timeout (seconds)', 'Turn off the hotspot when no phone or session is connected.'],
    'aawifi/RESCUE': ['Automatic recovery', 'Restart Bluetooth or reset Wi-Fi if stuck, even with wireless off. Never during calls or sessions.'],
    'aawifi/STUCK': ['Connection timeout (seconds)', 'How long to wait for a phone to start Android Auto before treating it as stuck.'],
    'aafs/HIDE_COLUMNS': ['Hide side columns', 'Hide the NAC side panels while Android Auto is in full screen.'],
    'aanav/ENABLED': ['Turn-by-turn directions', 'Receive directions from Android Auto.'],
    'aanav/CLUSTER': ['Show on cluster', 'Show turns on the car’s displays.'],
    'aanav/START': ['Request directions', 'Ask the phone to start sending turns.'],
    'aanav/TURN_IMAGE': ['Turn images', 'Receive turn graphics from the phone on the next connection.'],
    'aanav/STREET_MAP': ['Street name characters', 'Replace letters the displays cannot show.'],
    'aanav/QUIET_NAV': ['Hide NAC guidance', 'Hide the NAC’s own directions while Android Auto guides.'],
    'aanav/LANES': ['Request lane guidance', 'Experimental. Request lane data using Android Auto 1.6 on the next connection.'],
    'aanav/LANE_TEXT': ['Lane details', 'Add street, distance remaining and arrival time to the lane image.'],
    'aanav/LANE_TEST': ['Test junction images', 'Experimental. Only while parked with no route active. Cycles through nine images.'],
    'aanav/LOG': ['Navigation logging', 'Record directions, including street names, and the NAC system log.'],
    'aanav/CLUSTER_OFFSET': ['Cluster signal ID offset', 'Only for firmware the app does not recognize.'],
    'speedlimit/ENABLED': ['Speed limits from OpenStreetMap', 'Send the map’s limit to the car in place of the NAC’s own.'],
    'speedlimit/LOG': ['Speed limit logging', 'Record the position, road and limit every second. The log shows where you drove.']
};

// One setting's control. Module-level, so the int input keeps its focus across renders.
// onStep(direction) and onFlip() work from the latest value, not this render's (App).
function SettingRow({app, setting, value, text, lo, hi, state, changed, onSet, onStep, onFlip, onText, onPick}) {
    const id = 'np-' + app + '-' + setting.key;
    // The save's outcome, then the range (an error alone, so it stands out)
    const range = rangeText(setting, lo, hi);
    const description = settingDescriptions[app + '/' + setting.key];
    const label = description ? description[0] :
        setting.key === 'ENABLED' && app === 'topswipe' ? 'Swipe to change volume' : setting.label;
    const tip = !state || !state.text ? range : state.bad ? state.text : state.text + ' · ' + range;
    let control;
    if (setting.type === 'bool') {
        control = <span><span className="np-toggle">{value ? 'On' : 'Off'}</span>
            <Switch on={value} label={description ? label : setting.label} id={id} onToggle={onFlip} /></span>;
    } else if (setting.type === 'enum') {
        control = <Choice label={setting.label} value={value} onPick={onSet}
            onOpen={onPick} choices={setting.choices.map(c => ({value: c, label: c}))} />;
    } else {
        control = <Stepper id={id} label={description ? label : setting.label} text={text} numeric
            down={typeof value === 'number' && value > lo} up={typeof value === 'number' && value < hi}
            onStep={onStep} onInput={onText} />;
    }
    const help = description && description[1];
    const hint = !help ? tip : setting.type === 'int' ? <span>{help}<br/>{tip}</span> :
        <span>{help}{setting.key === 'WIRELESS' || setting.key === 'FULLSCREEN' ? ' · ' : ' '}
            {state && state.text ? tip : <span style={{whiteSpace: 'nowrap'}}>{tip}</span>}</span>;
    return <Row path={setting.key} label={label} tip={hint}
        bad={!!(state && state.bad)}
        stack={!!description && setting.type === 'int'}
        changed={changed} onTap={setting.type === 'bool' ? onFlip : null}>{control}</Row>;
}

function Notice({title, children}) {
    return <div className="np-note"><div className="np-note-title">{title}</div><div>{children}</div></div>;
}

// View keys are local to the toolbox. Only Back at its root closes the bridge page.
export default function App({bridge, onClose, phone, http}) {
    const [loaded, setLoaded] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [path, setPath] = useState([]);
    const [picker, setPicker] = useState(null);
    const [drives, setDrives] = useState(null);
    const [showStatus, setShowStatus] = useState(true);
    const [saved, setSaved] = useState({});
    const [values, setValues] = useState({});
    const [texts, setTexts] = useState({});
    const [states, setStates] = useState({});
    const [leave, setLeave] = useState(null);
    const [progress, setProgress] = useState('');
    const [message, setMessage] = useState('');
    const [upload, setUpload] = useState(null);     // PhoneUpdate's
    const request = useRef(null);
    // Keep rapid taps ahead of the next render on the NAC.
    const latest = useRef({});

    const apps = loaded ? loaded.apps : [];
    const tiles = catalog(apps);
    const settings = {key: '#settings', title: 'Settings',
        links: tiles.concat({key: '#about', title: 'About', icon: 'about', apps: [], rows: [], links: []})};
    let current = null;
    let links = tiles.concat(settings);
    const valid = [];
    for (let i = 0; i < path.length; i++) {
        const key = path[i];
        const match = links.filter(item => item.key === key)[0];
        if (!match) { break; }
        current = match;
        valid.push(key);
        links = match.links;
    }
    const key = current && current.key;
    const rows = current && current.rows || [];
    const open = picker && rows.filter(row => idOf(row) === picker)[0];
    const pending = changes(apps, saved, values);
    const invalid = Object.keys(states).filter(id => states[id] && states[id].invalid);
    const dirty = pending.length || invalid.length;
    const busy = loading || !!progress;

    function reset(next) {
        latest.current = next;
        setValues(next);
        setTexts({});
        setStates({});
        setMessage('');
    }

    function load() {
        if (request.current || dirty) { return; }
        setLoading(true);
        setError('');
        request.current = bridge.request('GET', 'settings.json', null, (problem, data) => {
            request.current = null;
            setLoading(false);
            if (problem) { setError(problem.message); return; }
            const read = readSettings(data);
            setError(read.problem || '');
            if (read.problem) { return; }
            setLoaded(read);
            const shown = {};
            read.apps.forEach(app => { shown[app.app] = valuesOf(app); });
            setSaved(shown);
            reset(shown);
            setPicker(null);
        });
    }

    useEffect(() => {
        load();
        return () => { if (request.current) { request.current(); } };
    }, []);

    function navigate(next) {
        setPicker(null);
        setLeave(null);
        setMessage('');
        setPath(next);
    }
    function enter(id) {
        navigate(valid.concat(id));
        if (id === 'usbupdate') { load(); }
    }
    function installed(id) {
        const match = item => item.apps.some(app => app.app === id);
        const tile = tiles.filter(match)[0];
        navigate(valid.concat(tile ? [tile.key] : ['#more', id]));
    }
    function go(next) {
        if (progress) { return; }
        const parent = next[next.length - 1];
        if (dirty && (!parent || parent === '#settings' || parent === '#more')) {
            setLeave(next);
        } else { navigate(next); }
    }
    function back() {
        if (drives) { setDrives(null); return; }
        if (leave) { setLeave(null); return; }
        if (open) { setPicker(null); return; }
        if (valid.length) { go(valid.slice(0, -1)); return; }
        onClose();
    }

    function edit(row, value, text, problem) {
        if (request.current) { return; }
        const id = idOf(row);
        if (!problem) {
            latest.current = putIn(latest.current, row.app.app, row.setting.key, value);
            setValues(latest.current);
        }
        setTexts(all => put(all, id, text));
        setStates(all => put(all, id, problem ? {invalid: true, bad: true, text: problem} : null));
        setMessage('');
    }
    function renderRow(row) {
        const name = row.app.app;
        const s = row.setting;
        const id = idOf(row);
        if (s.type === 'status') {
            return <Row key={id} path={s.key} label={s.label} mods="np-status-row">{s.value}</Row>;
        }
        const value = values[name][s.key];
        const range = s.type === 'int' ? limits(name, s, values[name]) : {lo: 0, hi: 0};
        const changed = value !== saved[name][s.key];
        function step(direction) {
            const now = latest.current[name];
            const bounds = limits(name, s, now);
            edit(row, Math.max(bounds.lo, Math.min(bounds.hi, now[s.key] + direction * stepOf(s))));
        }
        function typed(text) {
            const bounds = limits(name, s, latest.current[name]);
            const parsed = parseInt10(text, bounds.lo, bounds.hi);
            edit(row, parsed.value, text, parsed.error);
        }
        return <SettingRow key={id} app={name} setting={s} value={value}
            text={texts[id] !== undefined ? texts[id] : String(value)} lo={range.lo} hi={range.hi}
            state={states[id]} changed={changed} onPick={() => setPicker(id)}
            onSet={choice => edit(row, choice)} onStep={step}
            onFlip={() => edit(row, !latest.current[name][s.key])} onText={typed} />;
    }

    // One POST per changed key. Checkpoint each acknowledgement, so a failed
    // batch can be retried without replaying successful writes or restarts.
    function apply() {
        if (request.current || invalid.length || !pending.length) { return; }
        setLeave(null);
        setError('');
        setMessage('');
        const next = leave;
        function send(i) {
            const change = pending[i];
            const id = change.app + '/' + change.key;
            setProgress('Saving ' + (i + 1) + ' of ' + pending.length + '...');
            request.current = bridge.request('POST', 'settings.json', change, (problem, reply) => {
                request.current = null;
                if (problem || !reply || reply.value !== change.value) {
                    const text = 'Not saved: ' + (problem ? problem.message : 'Unexpected response');
                    setStates(all => put(all, id, {bad: true, text}));
                    setError(id + ' · ' + text);
                    setProgress('');
                    return;
                }
                setSaved(all => putIn(all, change.app, change.key, change.value));
                setStates(all => put(all, id, {text: appliedText(reply.applied)}));
                if (i + 1 < pending.length) { send(i + 1); return; }
                setProgress('');
                setTexts({});
                if (next) { navigate(next); }
                setMessage('Changes saved');
            });
        }
        send(0);
    }

    const title = leave ? 'Unsaved changes' : open ? open.setting.label :
        phone && key === '#gesture' ? 'Gestures' : current ? current.title : 'NAC Toolbox';
    const update = (key === 'usbupdate' || key === '#result') && updateInfo(loaded.log);
    const logs = key === '#log';
    const about = key === '#about';
    const platform = current && current.platform;
    const swipe = current && current.icon === 'topswipe';
    const navigation = key === 'aanav' || key === '#guidance';
    const advanced = key === '#guidance' || (platform && key !== platform.key);
    const service = key === 'appserver' && rows.length && !current.apps[0].problem;
    const speed = key === 'speedlimit' && rows.length && !current.apps[0].problem;
    const side = current && (logs || about || (current.apps && current.apps.length)) && !leave && !open && !busy ?
        <Preview item={current} values={values} update={update} remote={!!phone} /> : null;
    const context = logs ? (drives ? 'Choose a drive' : 'Export and history') :
        about ? 'Project page' :
        service ? (rows.some(row => row.setting.key === 'PHONE') ? 'Remote access' : 'Service details') :
        update ? 'Updater ' + versionText(current.apps[0].version) :
        speed ? (phone ? 'OpenStreetMap' : 'Changes are used at once') :
        phone && key === 'topswipe' ? 'Volume control' :
        navigation ? (advanced ? 'Navigation' : 'Android Auto') :
        advanced ? platform.title : platform ? 'App settings' :
        current && current.apps && current.apps.length ?
        (current.title === current.apps[0].title ?
            appSummary(current.apps[0]) : current.apps[0].title) : plural(apps.length, 'app');
    const status = progress || (loading ? 'Reading the settings...' : error ||
        (invalid.length ? (phone && swipe ? 'Check value' : 'Check the highlighted value before applying') : pending.length ?
            plural(pending.length, 'unsaved change') : message || context));
    let body;
    if (busy) {
        body = <div className="np-empty">{status}</div>;
    } else if (!loaded) {
        body = <Notice title="The settings can't be read">
            {error}. If the App service on the NAC is older than this page, update it (USB stick or the manager).
            <div className="np-btns"><Button primary onClick={load}>Try again</Button></div></Notice>;
    } else if (leave) {
        body = <Notice title={invalid.length ? 'Fix the invalid value or discard your edits.' : 'Apply changes before leaving?'}>
            <div className="np-btns">
                <Button onClick={() => setLeave(null)}>Stay</Button>
                <Button onClick={() => { reset(saved); setError(''); navigate(leave); }}>Discard</Button>
                <Button primary disabled={!!invalid.length} onClick={apply}>Apply</Button>
            </div></Notice>;
    } else if (open) {
        const s = open.setting;
        body = <Options choices={s.choices.map(c => ({value: c, label: c}))} value={values[open.app.app][s.key]}
            onPick={choice => { setPicker(null); edit(open, choice); }} />;
    } else if (!current) {
        body = <Home items={tiles} values={values} showStatus={showStatus} open={enter} log={loaded.log} phone={phone} />;
    } else if (key === '#settings') {
        body = <Settings apps={apps} showStatus={showStatus} toggle={() => setShowStatus(v => !v)} open={installed}
            about={() => enter('#about')} />;
    } else if (about) {
        body = <About phone={!!phone}/>;
    } else if (key === '#log') {
        body = <Logs bridge={bridge} log={loaded.log} logsUrl={phone && phone + 'logs.zip'} logging={(values.aanav || {}).LOG}
            choices={drives} setChoices={setDrives} />;
    } else if (service) {
        body = <div>
            {phone && <ServiceSummary app={current.apps[0]} compact/>}
            <ServiceDetails rows={rows} values={values.appserver} saved={saved.appserver} states={states}
                edit={edit} latest={latest} renderRow={renderRow} remote={!!phone}/>
            {!phone && <PhoneQr bridge={bridge} on={!!saved.appserver.PHONE} />}
        </div>;
    } else if (update) {
        body = <div>
            {phone && http && key === 'usbupdate' ? <PhoneUpdate base={phone} http={http} apps={apps} onDone={load}
                state={upload} setState={setUpload} /> :
                null}
            {phone && <div className="np-compact">
                <Icon name="usbupdate"/><strong>{update.title}</strong>
                <div>Last USB update · {update.date}</div>
            </div>}
            <UsbDetails bridge={bridge} item={current} update={update} enter={enter}/>
            {current.apps[0].problem && <Notice title="USB updates">{current.apps[0].problem}</Notice>}
            {rows.map(renderRow)}
        </div>;
    } else if (speed) {
        body = <div className="np-platform np-controls np-primary np-speed">
            {phone && <SpeedSummary item={current} values={values} compact/>}
            {rows.filter(row => row.setting.type !== 'status').map(renderRow)}
            <SpeedStatus rows={rows.filter(row => row.setting.type === 'status')}/>
        </div>;
    } else if (swipe && current.apps[0].settings && current.apps[0].settings.length &&
        !current.apps[0].problem) {
        body = <div className="np-swipe np-controls">
            {phone && <SwipeSummary item={current} values={values} compact/>}
            <SwipeDetails item={current} values={values.topswipe} saved={saved.topswipe} states={states}
                edit={edit} latest={latest} enter={enter} back={back} renderRow={renderRow} />
        </div>;
    } else {
        const items = links.map(item => ({
            key: item.key, title: item.title,
            summary: key === '#more' || item.key === '#log' ? summary(item, values) : item.rows.some(row => invalid.indexOf(idOf(row)) >= 0) ?
                'Check the highlighted value' : plural(item.rows.length, 'setting')
        }));
        body = <div className={platform || navigation ? 'np-platform np-controls ' + (advanced ? 'np-advanced' : 'np-primary') :
            key === 'topswipe' ? 'np-primary' : ''}>
            {platform && phone && <PlatformSummary item={current} values={values} compact/>}
            {navigation && phone && <NavigationSummary item={current} values={values} compact/>}
            {current.apps.map(app => app.problem ?
                <Notice key={app.app} title="The settings description can't be read">{app.problem}</Notice> :
                !app.settings || !app.settings.length ? <div key={app.app} className="np-empty">
                    {app.title}: This app has no settings to change here.</div> : null)}
            {key === '#guidance' ? <GuidanceDetails rows={rows} renderRow={renderRow}/> : rows.map(renderRow)}
            {items.length ? <Nav items={items} label="More settings" onOpen={enter} /> : null}
        </div>;
    }
    const actions = leave || busy || open || drives ? null : dirty ?
        <Button primary disabled={!!invalid.length} onClick={apply}>Apply</Button> :
        <span><RefreshButton onClick={load} /><Button onClick={() => current ? go([]) : enter('#settings')}>
            <Icon name={current ? 'home' : 'settings'} />{current ? 'Home' : 'Settings'}</Button></span>;
    const responsive = logs || update || service || platform || navigation || swipe || speed || about;
    return <Frame wide={!!side} mods={responsive ? 'np np-responsive' : 'np'} label="NAC apps and settings" title={title} status={status}
        kind={error || invalid.length ? 'error' : ''} statusId="np-status" onBack={back} backDisabled={!!progress}
        nav={side} resetKey={key + '|' + picker + '|' + !!leave + '|' + !!drives} actions={actions}>{body}</Frame>;
}

function idOf(row) { return row.app.app + '/' + row.setting.key; }
function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
