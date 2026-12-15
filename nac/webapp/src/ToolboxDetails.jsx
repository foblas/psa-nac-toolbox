import {useEffect, useState} from 'react';
import {Row, Switch} from './shared/ui';
import {readLogs} from './model';
import {areaName, areaPresets, sensitivity} from './toolboxModel';

function Link({item, hint, enter}) {
    return <button type="button" className="st-item np-link" data-key={item.key} onClick={() => enter(item.key)}>
        <span className="st-ititle">{item.title}</span>
        {hint && <span className="st-isum">{hint}</span>}
    </button>;
}

function Toggle({row, label, on, flip, changed, state}) {
    return <Row path={row.setting.key} label={label} onTap={flip} changed={changed}
        tip={state && state.text} bad={!!(state && state.bad)}>
        <span className="np-toggle">{on ? 'On' : 'Off'}</span>
        <Switch id={'np-topswipe-' + row.setting.key} label={label} on={on} onToggle={flip}/>
    </Row>;
}

export function SwipeDetails({item, values, saved, states, edit, latest, enter, back, renderRow}) {
    const settings = item.apps[0].settings;
    const area = areaName(settings, values);
    const child = item.links[0];
    const presets = item.key === '#zone' && child ? areaPresets(settings) : [];
    const movement = item.key === '#gesture' && child && child.rows.filter(row =>
        row.setting.key === 'STEP_PX' && row.setting.type === 'int')[0];
    const amount = movement && sensitivity(movement.setting, values.STEP_PX);
    function adjust(direction) {
        const px = sensitivity(movement.setting, latest.current.topswipe.STEP_PX)[direction];
        if (px !== null) { edit(movement, px); }
    }
    function choose(preset) {
        child.rows.forEach(row => {
            const value = preset.values[row.setting.key];
            if (value !== undefined) { edit(row, value); }
        });
        back();
    }
    function hint(link) {
        if (link.rows.some(row => {
            const state = states['topswipe/' + row.setting.key];
            return state && state.bad;
        })) { return 'Check the highlighted value'; }
        if (link.key === '#zone') { return area; }
        if (link.key === '#gesture') { return 'Sensitivity and direction'; }
        if (link.key === '#movement') { return 'Step size, dead zone and limits'; }
        return '';
    }
    function control(row) {
        const s = row.setting;
        if (s.key === 'AXIS' && s.type === 'enum' && s.choices.length === 2 &&
            s.choices.indexOf('x') >= 0 && s.choices.indexOf('y') >= 0) {
            return <Toggle key={s.key} row={row} label="Vertical swipe" on={values.AXIS === 'y'}
                changed={saved.AXIS !== values.AXIS} state={states['topswipe/AXIS']}
                flip={() => edit(row, latest.current.topswipe.AXIS === 'x' ? 'y' : 'x')}/>;
        }
        if (s.type === 'bool' && (s.key === 'ENABLED' || s.key === 'INVERT')) {
            return <Toggle key={s.key} row={row} label={s.key === 'INVERT' ? 'Reverse direction' : 'Swipe to change volume'}
                on={values[s.key]} changed={saved[s.key] !== values[s.key]} state={states['topswipe/' + s.key]}
                flip={() => edit(row, !latest.current.topswipe[s.key])}/>;
        }
        return renderRow(row);
    }
    const compact = item.key === '#zone' || item.key === '#gesture';
    return <div className={'np-detail' + (compact ? ' np-four' : '')}>
        {presets.map(preset => <button key={preset.title} type="button" className="np-preset"
            aria-pressed={preset.title === area} onClick={() => choose(preset)}>
            {preset.title}{preset.title === area && <span aria-hidden="true">✓</span>}
        </button>)}
        {amount && <Row label="Sensitivity" changed={values.STEP_PX !== saved.STEP_PX}>
            <span className="st-step">
                <button type="button" aria-label="Decrease sensitivity" disabled={amount.minus === null}
                    onClick={() => adjust('minus')}>−</button>
                <span className="np-amount">{amount.label}</span>
                <button type="button" aria-label="Increase sensitivity" disabled={amount.plus === null}
                    onClick={() => adjust('plus')}>+</button>
            </span>
        </Row>}
        {item.rows.map(control)}
        {item.links.map(link => <Link key={link.key} item={link} enter={enter} hint={hint(link)}/>)}
    </div>;
}

function UsbDrive({bridge}) {
    const [status, setStatus] = useState('Checking…');
    useEffect(() => bridge.request('GET', 'logs.json', null, (problem, reply) => {
        const data = !problem && readLogs(reply);
        setStatus(!data ? 'Unavailable' : data.drives.length > 1 ? data.drives.length + ' detected' :
            data.drives.length ? 'Detected' : 'None detected');
    }), [bridge]);
    return <Row label="USB drive">{status}</Row>;
}

export function UsbDetails({bridge, item, update, enter}) {
    if (item.key === '#result') {
        return <div className="np-detail np-four">
            {update.lines.length ? <div>
                <Row label="Packages">{update.invalid ? 'Invalid archive' : update.installed + ' installed'}</Row>
                <Row label="Installation">{update.invalid ? 'Rejected' : update.title}</Row>
                <Row label="Errors">{update.issues ? update.issues + ' flagged' : 'None reported'}</Row>
            </div> : <div className="np-empty">No recent USB update details.</div>}
            <Link item={item.links[0]} hint="Recent updates and USB export" enter={enter}/>
            {update.lines.length > 0 && <pre className="np-log">{update.lines.join('\n')}</pre>}
        </div>;
    }
    return <div className="np-detail">
        <UsbDrive bridge={bridge}/>
        <Row label={update.attempted ? 'Attempted release' : 'Release'}>{update.release}</Row>
        <Link item={item.links[0]} hint="Last installation" enter={enter}/>
    </div>;
}
