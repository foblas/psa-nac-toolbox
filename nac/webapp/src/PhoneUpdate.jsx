import {useEffect, useRef, useState} from 'react';
import {Button} from './shared/ui';
import {updateFile, olderText} from './model';

const POLL = 2000;
const PATIENCE = 5 * 60 * 1000;     // for the updater to finish, nac-appserver restarts included

// "Install an update" on a phone: the file goes to nac-appserver's POST /update/<name>, into the
// USB updater's inbox, which installs it as from a stick; GET /update/<job> says how it goes
// (nac/apps/appserver/src/upload.h). base: http://<NAC>:18303/. http: the phone launcher's NAC_HTTP.
// onDone: read the settings again, which shows "Reading..." in place of this view for a moment, so
// the state is kept by App: {busy, bad, text, lines, job, since}.
export default function PhoneUpdate({base, http, apps, onDone, state, setState}) {
    const [ask, setAsk] = useState(null);           // {file, text}: older than installed
    const input = useRef(null);
    const cancel = useRef(null);
    const timer = useRef(null);

    // Back here (or after a reload) while an install runs: follow it again.
    useEffect(() => {
        if (state && state.busy && state.job) { follow(state.job, state.since); }
        return () => {
            clearTimeout(timer.current);
            if (cancel.current) { cancel.current(); }
        };
    }, []);

    function send(method, url, body, done, progress) {
        cancel.current = http(method, url, body, (status, text) => {
            cancel.current = null;
            let reply = null;
            try { reply = JSON.parse(text); } catch (e) { reply = null; }
            done(reply ? '' : status ? 'Unexpected answer (HTTP ' + status + ')' : 'No connection to the NAC', reply);
        }, progress);
    }
    function follow(job, since) {
        send('GET', base + 'update/' + job, null, (problem, reply) => {
            const late = Date.now() - since > PATIENCE;
            if (reply && reply.ok && reply.state === 'done') {
                const lines = reply.result.split('\n').filter(line => line);
                const bad = lines.some(line => !/: installed |is already installed$|^NAC (manager package|release) |: not used, /.test(line));
                setState({bad, text: bad ? 'Finished with problems:' : 'Installed.', lines});
                onDone();
            } else if (reply && reply.ok && reply.state === 'gone') {
                setState({bad: true, text: 'The NAC no longer knows this update. See the log below.'});
                onDone();
            } else if (late) {
                setState({bad: true, text: reply && reply.state === 'waiting' ?
                    'The USB updater hasn\'t taken the file. Is it installed and running?' :
                    'No result from the NAC yet. Look at the log below later.'});
            } else {
                setState({busy: true, job, since, text: !reply ? 'Installing (waiting for the NAC to answer)...' :
                    reply.state === 'waiting' ? 'Waiting for the USB updater...' : 'Installing...'});
                timer.current = setTimeout(() => follow(job, since), POLL);
            }
        });
    }
    function upload(file) {
        setAsk(null);
        setState({busy: true, text: 'Sending ' + file.name + '...'});
        send('POST', base + 'update/' + encodeURIComponent(file.name), file, (problem, reply) => {
            if (problem || !reply.ok) {
                setState({bad: true, text: 'Not sent: ' + (problem || reply.error)});
            } else {
                const since = Date.now();
                setState({busy: true, job: reply.job, since, text: 'Sent. Waiting for the USB updater...'});
                follow(reply.job, since);
            }
        }, part => setState({busy: true, text: 'Sending ' + file.name + ': ' + Math.round(part * 100) + '%'}));
    }
    function chosen(e) {
        const file = e.target.files && e.target.files[0];
        e.target.value = '';
        if (!file) { return; }
        const update = updateFile(file.name);
        if (!update) {
            setState({bad: true, text: file.name + ' isn\'t a NAC update file. Choose nac-release-<version>.tar.gz, ' +
                'nac-update-<app>-<version>.tar.gz or nac-speedmap-<region>-<date>.dat, renamed back if the ' +
                'phone added something like " (1)" to the name.'});
            return;
        }
        const older = olderText(update, apps);
        if (older) { setState(null); setAsk({file, text: older}); } else { upload(file); }
    }

    const busy = !!state && !!state.busy;
    return <div className="np-transfers" data-testid="np-upload">
        <input ref={input} type="file" accept=".gz,.dat" style={{display: 'none'}} onChange={chosen}
            data-testid="np-upload-file" />
        {ask ? <div className="np-downgrade" role="alertdialog" aria-label="Install older version" data-testid="np-upload-ask">
            <h2>Install an older version?</h2>
            <div>{ask.text} Installation will briefly stop affected apps.</div>
            <div className="np-btns np-confirm"><Button onClick={() => setAsk(null)}>Cancel</Button>
                <Button primary onClick={() => upload(ask.file)}>Install</Button></div></div> :
            <div className="np-transfer">
                <div><h2>Install an update from this device</h2>
                    Choose a NAC release, app update or speed limit map.
                    <strong className="np-install-warning">Installation starts immediately and briefly stops affected apps.</strong>
                </div>
                <div className="np-btns"><Button primary disabled={busy} onClick={() => input.current.click()}>
                    Choose file</Button></div>
            </div>}
        {state ? <div className={'np-copy' + (state.bad ? ' st-bad' : '')} role="status"
            data-testid="np-upload-status">{state.text}</div> : null}
        {state && state.lines ? <pre className="np-log">{state.lines.join('\n')}</pre> : null}
    </div>;
}
