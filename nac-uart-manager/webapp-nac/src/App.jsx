import {useEffect, useRef, useState} from 'react';
import {Frame, Nav, Dot, Row, Switch, Choice, Options, Stepper, Button, RefreshButton, useWide} from './shared/ui';
import {readSettings, appSummary, versionText, stepOf, limits, parseInt10, rangeText, appliedText, valuesOf,
    createSaver, INT_DELAY, put, putIn, zoneOf} from './model';

const LOG = '#log';

// One setting's control. Module-level, so the int input keeps its focus across renders.
// onStep(direction) and onFlip() work from the latest value, not this render's (App).
function SettingRow({app, setting, value, text, lo, hi, state, onSet, onStep, onFlip, onText, onPick}) {
    const id = 'np-' + app + '-' + setting.key;
    // The save's outcome, then the range (an error alone, so it stands out)
    const range = rangeText(setting, lo, hi);
    const tip = !state || !state.text ? range : state.bad ? state.text : state.text + ' · ' + range;
    let control;
    if (setting.type === 'bool') {
        control = <Switch on={value} label={setting.label} id={id} onToggle={onFlip} />;
    } else if (setting.type === 'enum') {
        control = <Choice label={setting.label} value={value} onPick={choice => onSet(choice, 0)}
            onOpen={() => onPick(setting.key)} choices={setting.choices.map(c => ({value: c, label: c}))} />;
    } else {
        control = <Stepper id={id} label={setting.label} text={text} numeric
            down={typeof value === 'number' && value > lo} up={typeof value === 'number' && value < hi}
            onStep={onStep} onInput={onText} />;
    }
    return <Row path={setting.key} label={setting.label} tip={tip} bad={!!(state && state.bad)}
        changed={!!(state && state.saving)}>{control}</Row>;
}

// Swipe volume's area drawn on the screen (1920 x 720, an eighth of the size), following the
// values as they are set.
function ZoneDrawing({zone}) {
    const b = zone.box;
    return <div className="np-zone" data-testid="np-zone">
        <div className="np-screen" aria-hidden="true">
            <div className={'np-area' + (zone.on ? '' : ' np-off')}
                style={{left: b.left, top: b.top, width: b.width, height: b.height}} />
        </div>
        <div className="np-zone-text">{zone.text}</div>
    </div>;
}

function Notice({title, children}) {
    return <div className="np-note"><div className="np-note-title">{title}</div><div>{children}</div></div>;
}

// The NAC page: the custom apps on the left, the chosen one's settings on the right (list,
// then detail, on narrow screens). `bridge` is the socket bridge to nac-appserver; `onClose`
// goes back to the web app.
export default function App({bridge, onClose}) {
    const [wide, root] = useWide();
    const [loaded, setLoaded] = useState(null);        // readSettings() of the last GET
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [active, setActive] = useState(null);         // app name or LOG; null: the list (narrow)
    const [values, setValues] = useState({});           // app -> key -> value shown
    const [texts, setTexts] = useState({});             // app/key -> int text being typed
    const [states, setStates] = useState({});           // app/key -> {saving, bad, text}
    const [picker, setPicker] = useState(null);         // enum key with its full-view picker open
    const saver = useRef(null);
    const cancelLoad = useRef(null);
    // The values as last set, ahead of the render: a second tap on + before the page has
    // re-rendered steps on from the first one's value (seen on the NAC).
    const latest = useRef({});

    function setState(id, state) { setStates(all => put(all, id, state)); }
    function show(app, key, value) {
        latest.current = putIn(latest.current, app, key, value);
        setValues(latest.current);
    }

    function load() {
        if (cancelLoad.current) { cancelLoad.current(); }
        setLoading(true);
        cancelLoad.current = bridge.request('GET', 'settings.json', null, (problem, data) => {
            cancelLoad.current = null;
            setLoading(false);
            if (problem) { setError(problem.message); return; }
            const read = readSettings(data);
            setError(read.problem || '');
            if (read.problem) { return; }
            setLoaded(read);
            const shown = {};
            read.apps.forEach(app => { shown[app.app] = valuesOf(app); });
            latest.current = shown;
            setValues(shown);
            setTexts({});
            setStates({});
            setActive(current => current || (wide && read.apps.length ? firstApp(read.apps) : current));
        });
    }

    useEffect(() => {
        saver.current = createSaver(bridge.request, (id, problem, reply) => {
            const pending = saver.current.pending(id);
            if (problem) {
                setState(id, {bad: true, text: 'Not saved: ' + problem.message});
            } else if (!pending) {
                const app = id.split('/')[0];
                const key = id.slice(app.length + 1);
                if (reply && reply.value !== undefined) { show(app, key, reply.value); }
                setState(id, {text: appliedText(reply && reply.applied)});
            }
        });
        load();
        return () => {
            saver.current.dispose();
            if (cancelLoad.current) { cancelLoad.current(); }
        };
    }, []);

    // On a wide screen an app is always open.
    useEffect(() => {
        if (wide && !active && loaded && loaded.apps.length) { setActive(firstApp(loaded.apps)); }
    }, [wide, loaded]);

    const apps = loaded ? loaded.apps : [];
    const current = apps.filter(app => app.app === active)[0];

    function set(app, setting, value, delay) {
        const id = app + '/' + setting.key;
        show(app, setting.key, value);
        setTexts(all => put(all, id, undefined));
        setState(id, {saving: true, text: 'Saving...'});
        saver.current.save(app, setting.key, value, delay);
    }

    // + or - on an int: from the latest value, within lo..hi
    function step(app, setting, direction, lo, hi) {
        const now = (latest.current[app] || {})[setting.key];
        if (typeof now !== 'number') { return; }
        const next = Math.max(lo, Math.min(hi, now + direction * stepOf(setting)));
        if (next !== now) { set(app, setting, next, INT_DELAY); }
    }
    function flip(app, setting) {
        const now = (latest.current[app] || {})[setting.key];
        if (typeof now === 'boolean') { set(app, setting, !now, 0); }
    }

    function typed(app, setting, text, lo, hi) {
        const id = app + '/' + setting.key;
        setTexts(all => put(all, id, text));
        const parsed = parseInt10(text, lo, hi);
        if (parsed.error) { setState(id, {bad: true, text: parsed.error}); return; }
        show(app, setting.key, parsed.value);
        setState(id, {saving: true, text: 'Saving...'});
        saver.current.save(app, setting.key, parsed.value, INT_DELAY);
    }

    function back() {
        if (picker) { setPicker(null); return; }
        if (!wide && active) { setActive(null); return; }
        onClose();
    }

    const items = apps.map(app => ({key: app.app, title: app.title, summary: appSummary(app),
        badge: app.running ? <Dot>on</Dot> : null}));
    if (loaded) { items.push({key: LOG, title: 'USB update log', summary: plural(loaded.log.length, 'line')}); }
    const nav = <Nav items={items} active={active} label="Apps" onOpen={key => { setPicker(null); setActive(key); }} />;

    let status = loading ? 'Reading the settings...' : error ? error : plural(apps.length, 'app');
    let body;
    if (error && !loaded) {
        body = <Notice title="The settings can't be read">
            {error}. If the App service on the NAC is older than this page, update it (USB stick or the manager).
            <div className="np-btns"><Button primary onClick={load}>Try again</Button></div></Notice>;
    } else if (!loaded) {
        body = <div className="np-empty">Reading the settings...</div>;
    } else if (!wide && !active) {
        body = nav;
    } else if (active === LOG) {
        body = loaded.log.length ? <pre className="np-log">{loaded.log.join('\n')}</pre> :
            <div className="np-empty">No USB stick has been used yet.</div>;
    } else if (current) {
        body = <AppDetail app={current} values={values[current.app] || {}} texts={texts} states={states}
            picker={picker} onPick={setPicker} onSet={set} onStep={step} onFlip={flip} onTyped={typed} />;
    } else {
        body = <div className="np-empty">Choose an app.</div>;
    }
    const title = !wide && active ? (active === LOG ? 'USB update log' : current ? current.title : 'NAC') : 'NAC apps';
    return <Frame root={root} wide={wide} mods="np" label="NAC apps and settings" title={title} status={status}
        kind={error ? 'error' : ''} statusId="np-status" onBack={back} nav={nav} resetKey={active + '|' + picker}
        actions={<RefreshButton disabled={loading} onClick={load} />}>{body}</Frame>;
}

function AppDetail({app, values, texts, states, picker, onPick, onSet, onStep, onFlip, onTyped}) {
    const editable = app.settings && app.settings.some(setting => setting.type !== 'status');
    const head = <div className="np-head">{versionText(app.version)}
        {app.running === true ? ' · running' : app.running === false ? ' · not running' : ''}
        {editable ? (app.apply === 'reload' ? ' · changes are used at once' :
            app.apply === 'restart' ? ' · changes may restart the app' : ' · changes are used from the next start') : ''}
        {!editable && app.settings && app.settings.length ? ' · read-only' : ''}</div>;
    if (app.problem) {
        return <div>{head}<Notice title="The settings description can't be read">{app.problem}</Notice></div>;
    }
    if (!app.settings) { return <div>{head}<div className="np-empty">This app has no settings to change here.</div></div>; }
    const open = picker && app.settings.filter(s => s.key === picker && s.type === 'enum')[0];
    if (open) {
        return <div>{head}<div className="np-pick-title">{open.label}</div>
            <Options choices={open.choices.map(c => ({value: c, label: c}))} value={values[open.key]}
                onPick={choice => { onPick(null); onSet(app.app, open, choice, 0); }} /></div>;
    }
    const zone = zoneOf(app.app, values);
    return <div>{head}{zone ? <ZoneDrawing zone={zone} /> : null}{app.settings.map(setting => {
        if (setting.type === 'status') {
            return <Row key={setting.key} path={setting.key} label={setting.label}>{setting.value}</Row>;
        }
        const id = app.app + '/' + setting.key;
        const value = values[setting.key];
        const range = setting.type === 'int' ? limits(app.app, setting, values) : {lo: 0, hi: 0};
        const text = texts[id] !== undefined ? texts[id] : String(value);
        return <SettingRow key={setting.key} app={app.app} setting={setting} value={value} text={text}
            lo={range.lo} hi={range.hi} state={states[id]} onPick={onPick}
            onSet={(v, delay) => onSet(app.app, setting, v, delay)}
            onStep={direction => onStep(app.app, setting, direction, range.lo, range.hi)}
            onFlip={() => onFlip(app.app, setting)}
            onText={t => onTyped(app.app, setting, t, range.lo, range.hi)} />;
    })}</div>;
}

// Prefer an app with editable settings.
function firstApp(apps) {
    const withSettings = apps.filter(app => app.settings && app.settings.some(setting => setting.type !== 'status'))[0];
    return (withSettings || apps[0]).app;
}

function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
