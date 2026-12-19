import {useEffect, useLayoutEffect, useState} from 'react';
import {qrCode} from './qr';

// The App service view on the NAC: a QR code of the phone page's address
// (http://<NAC's Wi-Fi address>:18303/, from nac-appserver's GET phone.json), so a phone on the same
// Wi-Fi opens this page by scanning it. on: the saved phone access setting, asked again when it changes.
export default function PhoneQr({bridge, on}) {
    const [phone, setPhone] = useState(null);       // phone.json's data; null: not read (yet), or an older service
    useEffect(() => bridge.request('GET', 'phone.json', null, (problem, data) => {
        setPhone(!problem && data && typeof data.on === 'boolean' ? data : null);
    }), [on]);
    // The box arrives after the view is drawn. The view's Scroller (a shared copy) measures its content
    // only when it renders or the window resizes, so say "resize": it shows the NAC's up/down buttons
    // when the QR code makes the view taller than the screen.
    useLayoutEffect(() => {
        const event = document.createEvent('Event');
        event.initEvent('resize', false, false);
        window.dispatchEvent(event);
    }, [phone && phone.url, phone && phone.on]);

    if (!phone) { return null; }
    let body;
    if (!phone.on) {
        body = <div>Switch on Phone and PC access above and apply it: a QR code for your phone appears here.</div>;
    } else if (typeof phone.url !== 'string') {
        body = <div>The NAC isn't connected to a Wi-Fi network, so a phone can't reach it.</div>;
    } else {
        const code = qrCode(phone.url);
        body = <div>
            <div>Scan this with the phone's camera to open this page on the phone. The phone must be on the same
                Wi-Fi network as the NAC.</div>
            {code ? <QrImage code={code} /> : null}
            <div className="np-qr-url" data-testid="np-qr-url">{phone.url}</div>
        </div>;
    }
    return <div className="np-note" data-testid="np-qr"><div className="np-note-title">Open on a phone</div>{body}</div>;
}

// Dark modules on white with the 4-module quiet zone the standard asks for.
function QrImage({code}) {
    const n = code.size + 8;
    let path = '';
    for (let y = 0; y < code.size; y++) {
        for (let x = 0; x < code.size; x++) {
            if (code.dark(x, y)) { path += 'M' + (x + 4) + ' ' + (y + 4) + 'h1v1h-1z'; }
        }
    }
    return <svg className="np-qr" width="240" height="240" viewBox={'0 0 ' + n + ' ' + n}
        shape-rendering="crispEdges" role="img" aria-label="QR code">
        <rect width={n} height={n} fill="#fff" /><path d={path} fill="#000" /></svg>;
}
