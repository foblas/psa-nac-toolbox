#!/bin/sh
# USB updates: started at every boot by /Data/mnt-wt/custom/start.sh.
# Installs, updates and removes NAC apps from a USB stick (see
# docs/development/USB_UPDATE_PLAN.md). Every 5 s it looks at the sticks
# the NAC has mounted under /media for
#   nac-update-<app>-<version>.tar.gz   install or update that app
#   nac-release-<version>.tar.gz        update the installed apps as a release
#   nac-remove-<app>.txt                remove that app
#   nac-remove-all.txt                  remove every app but this updater
#   nac-speedmap-<region>-<date>.dat    speed limit map (tools/make_speed_map.py)
#   nac-remove-speedmap-<region>.txt    remove that map
#   nac-allow-older.txt                 with a release or a map: go back to an older one
# and writes what it did to nac-update-result.txt on the stick (and to
# /Data/mnt-wt/custom/update.log). A stick is handled once per plug-in, also
# when it is plugged in again before the next round.
# NAC UART Manager submits the same packages through an inbox under CUSTOM.
# While it changes something from a stick, or has a problem to report, it opens
# the NAC's browser with a page that shows the progress and the result.
#
#   40-usbupdate.sh             the loop
#   40-usbupdate.sh --once      one round, then exit
#   40-usbupdate.sh --selftest  check this script can work here (exit 0 = yes)
#
# Installed by nac-uart-manager from
# nac/apps/usbupdate/start.d/40-usbupdate.sh.
# Written for the NAC's BusyBox 1.21.1 sh. Must keep LF line endings.

MEDIA=${MEDIA:-/media}
CUSTOM=${CUSTOM:-/Data/mnt-wt/custom}
STATE=${STATE:-/tmp}
LOGDIR=${LOGDIR:-/tmp/nac-custom}
INTERVAL=${INTERVAL:-5}
SETTLE=${SETTLE:-2}          # seconds to wait after a stick appears
MOUNTINFO=${MOUNTINFO:-/proc/self/mountinfo}
SYSBLOCK=${SYSBLOCK:-/sys/class/block}

APPS=$CUSTOM/apps
WORK=$CUSTOM/.update
SELF=$CUSTOM/start.d/40-usbupdate.sh
LOG=$CUSTOM/update.log
# The speed limit maps, <region>.dat: data of their own, which app updates leave
# alone. nac-appserver uses and checks them (its src/speedmap.c).
MAPS=$CUSTOM/speedmap
MAP_CHECK=${MAP_CHECK:-$CUSTOM/bin/nac-appserver}
MAP_RESERVE=${MAP_RESERVE:-10240}   # KB to leave free: the NAC writes there too
HANDLED=$STATE/nac-usbupdate.handled
# The sticks whose maps were handled: an updater from before the maps may have
# handled the rest of one and then handed over to this one.
MAPS_HANDLED=$STATE/nac-usbupdate.maps
RES=$STATE/nac-usbupdate.result
PIDFILE=$STATE/nac-usbupdate.pid
MANAGER_PIDFILE=$STATE/nac-usbupdate-manager.pid
# "-release2": takes a release's apps from the archive. An older updater
# (the -release.pid) only knew a fixed list, so the manager sets it up first.
RELEASE_PIDFILE=$STATE/nac-usbupdate-release2.pid
INBOX=$CUSTOM/.update-inbox
# Held while a drive is written to; nac-appserver takes it too, to copy the logs
# to a drive (nac/apps/appserver/src/logcopy.h). A link to "pid-<pid>".
DRIVE_LOCK=$STATE/nac-usbdrive.lock
RESULT_NAME=nac-update-result.txt
# The page on the NAC's screen: it reads status.js next to it every second, so
# it needs no server (nac-appserver is replaced by the same update).
UIDIR=$STATE/nac-usbupdate-ui
DBUS_SEND=${DBUS_SEND:-dbus-send}
UI_WAIT=${UI_WAIT:-2}        # seconds between two tries to reach the browser
UPTIME=${UPTIME:-/proc/uptime}
ME=usbupdate

# --- small helpers -----------------------------------------------------------

say() {                      # one line of the result
    echo "$*"
    echo "$*" >> "$RES"
}

fail() {                     # one line of the result, about a problem
    [ -n "$BAD" ] || FIRST_ERROR=$*
    BAD=1
    say "$*"
}

firstline() {                # first line of a file, without a CR
    head -n 1 "$1" 2>/dev/null | tr -d '\r'
}

valid_name() {
    case $1 in ""|-*|*[!a-z0-9-]*|all) return 1 ;; esac
    return 0
}

valid_version() {
    case $1 in ""|*[!0-9]*) return 1 ;; esac
    return 0
}

# stick_id DIR: what tells this plug-in of the stick from the next one: the
# mount's ID and the USB device number, which both change on every plug-in
# (the folder doesn't: it is /media/<UUID> each time). Empty if not mounted.
stick_id() {
    local id parent mm root mnt rest dev p i
    [ -r "$MOUNTINFO" ] || return 0
    while read -r id parent mm root mnt rest; do
        [ "$mnt" = "$1" ] || continue
        dev=${rest##* - }
        set -- $dev
        dev=${2##*/}
        p=$SYSBLOCK/$dev
        i=0
        while [ $i -lt 12 ] && [ -e "$p" ] && [ ! -f "$p/devnum" ]; do
            p=$p/..
            i=$((i + 1))
        done
        echo "$id $(cat "$p/devnum" 2>/dev/null)"
        return 0
    done < "$MOUNTINFO"
}

drive_lock() {               # take DRIVE_LOCK; fails while another program has it
    local pid
    ln -s "pid-$$" "$DRIVE_LOCK" 2>/dev/null && return 0
    pid=$(readlink "$DRIVE_LOCK" 2>/dev/null)
    pid=${pid#pid-}
    # left by a program that was stopped, or from before this one was restarted
    if [ -n "$pid" ] && [ "$pid" != $$ ] &&
        grep -q -e usbupdate -e appserver "/proc/$pid/cmdline" 2>/dev/null; then
        return 1
    fi
    rm -f "$DRIVE_LOCK"
    ln -s "pid-$$" "$DRIVE_LOCK" 2>/dev/null
}

drive_unlock() {
    [ "$(readlink "$DRIVE_LOCK" 2>/dev/null)" = "pid-$$" ] && rm -f "$DRIVE_LOCK"
}

# --- the page on the NAC's screen --------------------------------------------

js_text() {                  # lines safe inside a "..." of status.js
    tr -d '\r' | tr -c '\n -~' '?' | sed 's/[\\"]/\\&/g'
}

# app_title APP DIR: the app's name for the screen; DIR is its unpacked package
# or CUSTOM
app_title() {
    local t
    case $1 in
    appserver) t="App service" ;;
    "$ME") t="USB updater" ;;
    *) t=$(sed -n 's/^title=//p' "$2/share/$1/settings" 2>/dev/null | head -n 1) ;;
    esac
    echo "${t:-$1}"
}

ui_status() {                # ui_status true|false(busy) TITLE TEXT
    {
        printf 'nacUpdate({busy:%s,bad:%s,step:%s,total:%s,title:"%s",text:"%s",lines:[' \
            "$1" "${BAD:-0}" "$STEP" "$TOTAL" "$(echo "$2" | js_text)" "$(echo "$3" | js_text)"
        tail -n +2 "$RES" | js_text | sed 's/.*/"&",/'
        printf '""],release:"%s",saved:%s,error:"%s"});\n' \
            "${REL:-}" "${SAVED:-0}" "$(printf '%s' "$FIRST_ERROR" | tr '\n' ' ' | js_text)"
    } > "$UIDIR/status.new" && mv -f "$UIDIR/status.new" "$UIDIR/status.js"
}

ui_busy() {                  # ui_busy TITLE TEXT: show what is being done now
    [ -n "$UI" ] || return 0
    mkdir -p "$UIDIR"
    ui_status true "$1" "$2"
    ui_open
}

ui_done() {                  # the result; no page if there was nothing to do
    local title text
    [ -n "$UI" ] && [ -n "$UI_SHOWN$BAD" ] || return 0
    if [ -z "$BAD" ]; then
        title="The update is finished"
        [ -n "$REL" ] && title="NAC release $REL is installed"
    elif [ -n "$CHANGED" ]; then
        title="The update isn't complete"
    else
        title="Nothing was updated"
    fi
    text="You can remove the drive."
    [ -n "$BAD" ] && [ -n "$SAVED" ] &&
        text="$text The details below are also on it, in $RESULT_NAME."
    mkdir -p "$UIDIR"
    ui_status false "$title" "$text"
    ui_open
}

ui_open() {                  # bring the page up, once per stick
    [ -z "$UI_SHOWN" ] || return 0
    UI_SHOWN=1
    ui_page > "$UIDIR/update.html"
    UI_ID=$(cut -d' ' -f1 "$UPTIME" 2>/dev/null)-$$
    echo "$UI_ID" > "$UIDIR/id"
    # on its own: the browser may not be there yet, and the update doesn't wait
    ( ui_show "$UI_ID" > "$UIDIR/browser.log" 2>&1 < /dev/null & )
}

browser() {                  # browser OBJECT METHOD [ARG]: a call to its engine
    $DBUS_SEND --system --print-reply --dest=conn.brw.Browser1000000 "$@" 2>/dev/null
}

# Load the page into the browser and show the browser's screen (the same calls
# as manager/src/nac_manager/browser.py). Tries for 2 minutes. While the NAC
# starts, the browser loads its own start page a little later, over ours: look
# again for a while then, but not later, when the user may have left the page.
ui_show() {                  # ui_show ID
    local i w url up left
    DBUS_SYSTEM_BUS_ADDRESS=${DBUS_SYSTEM_BUS_ADDRESS:-unix:path=/run/dbus/system_bus_socket}
    export DBUS_SYSTEM_BUS_ADDRESS
    url="file://$UIDIR/update.html?$1"
    left=3
    i=0
    while [ $i -lt 60 ]; do
        [ "$(cat "$UIDIR/id" 2>/dev/null)" = "$1" ] || return 0   # a newer update's page
        i=$((i + 1))
        w=$(browser /Browser conn.brw.IBrowser.getPageWindows | grep -o 'int64 [0-9]*' | head -n 1)
        w=/Browser/IWebPageWindow${w#int64 }
        if [ "$w" != /Browser/IWebPageWindow ] &&
            ! browser "$w" conn.brw.IWebPageWindow.getUrl | grep -qF "update.html?$1"; then
            if browser "$w" conn.brw.IWebPageWindow.load "string:$url" | grep -q 'int32 0' &&
                $DBUS_SEND --system --print-reply --dest=com.ovip.hmi.PortalBrowserService \
                    /OPortalBrowserHMIService \
                    com.ovip.hmi.PortalBrowserHMIService.sltShowPortalBrowserScreen int32:0; then
                echo "shown ($i)"
                left=$((left - 1))
            fi
        fi
        if [ $left -lt 3 ]; then
            up=$(cut -d. -f1 "$UPTIME" 2>/dev/null)
            [ $left -gt 0 ] && [ "${up:-999}" -lt 180 ] || return 0
        fi
        sleep "$UI_WAIT"
    done
    echo "the browser didn't answer"
}

# ES5: the NAC's browser is an old WebKit.
ui_page() {
    cat << 'EOF'
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>USB update</title>
<style>
body { margin:0; background:#0b141e; color:#eef3f7; font:16px/1.3 sans-serif; }
#box { position:absolute; top:0; bottom:0; left:20px; right:20px; max-height:363px; }
#header { height:52px; border-bottom:1px solid #304658; }
#heading { display:inline-block; padding-top:5px; vertical-align:middle; }
h1 { margin:0; font-size:20px; line-height:24px; }
#source { font-size:14px; color:#b9cede; }
button { height:44px; margin:4px 0 0; padding:0 15px; border:1px solid #3b5368; border-radius:6px;
    background:#26394a; color:#eef3f7; font:bold 16px sans-serif; vertical-align:middle; }
button:active { background:#304658; }
button:disabled { opacity:.4; }
#back { display:none; margin-right:12px; }
#details { display:none; float:right; }
svg { vertical-align:middle; fill:none; stroke:currentColor; stroke-width:4; stroke-linecap:round; stroke-linejoin:round; }
button svg, #notice svg { width:1.35em; height:1.35em; margin-right:.45em; stroke-width:6; }
#main, #log { position:absolute; top:63px; bottom:73px; left:0; right:0; }
#panel { display:table; position:absolute; width:32%; height:100%; text-align:center;
    background:#132231; background-image:linear-gradient(125deg,#192c3d,#101c28);
    border:1px solid #304658; border-radius:10px; box-sizing:border-box; }
.cell { display:table-cell; vertical-align:middle; }
#panel svg { display:block; width:7.5em; height:7.5em; margin:0 auto .65em; }
#label { font-size:1.22em; }
#info { position:absolute; left:36%; width:63%; display:table; table-layout:fixed; height:100%; }
#context, #description, .result { color:#c3d7e8; }
#title { font-size:1.65em; line-height:1.2; margin:.2em 0 .45em; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
#description { line-height:1.4; max-height:4.2em; overflow:hidden; word-wrap:break-word; }
#bar { height:.55em; border-radius:1em; background:#2c4052; overflow:hidden; }
#fill { height:100%; border-radius:1em; background:currentColor; }
#recent { margin-top:1em; }
.entry { line-height:2.55em; border-top:1px solid #304658; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.result { float:right; margin-left:1em; }
.tick { color:#57deb4; margin-right:.65em; font-weight:bold; }
#notice { position:absolute; bottom:10px; width:100%; box-sizing:border-box; padding:0 1em;
    border-radius:7px; color:#ffca78; background:#2a241d; font-weight:bold; line-height:3.25em; }
#log, #safe, #done, #problem, #minus { display:none; }
#lines { height:100%; margin-right:5em; overflow:hidden; line-height:1.35; word-wrap:break-word; }
.line { padding:.28em 0; border-bottom:1px solid #304658; }
#log button { position:absolute; right:0; width:4em; height:48%; margin:0; padding:0; }
#up { top:0; }
#down { bottom:0; }
#log button svg { margin:0; }
.removing #arrow, .finished #drive, .finished #keep { display:none; }
.removing #minus, .finished #safe, .success #done, .failed #problem { display:inline; }
.finished #notice { background:#102c2b; color:#69e4be; }
.success #panel { color:#5cdeb2; }
.failed #panel, .warning { color:#ffbf63; }
@media screen and (min-width:900px) {
    body { font-size:24px; }
    #box { max-height:620px; left:40px; right:40px; }
    #header { height:72px; }
    #heading { padding-top:11px; }
    h1 { font-size:26px; line-height:31px; }
    #source { font-size:17px; }
    button { height:54px; margin-top:9px; font-size:20px; }
    #main, #log { top:85px; bottom:110px; }
    #notice { bottom:14px; }
}
</style>
<style id="theme">.accent { color:#4aa3f0; }</style>
</head>
<body>
<div id="box">
    <div id="header">
        <button id="details"><svg class="accent" viewBox="0 0 96 96"><path d="M18 10h43l17 17v59H18ZM60 10v19h18M32 43h32M32 56h32M32 69h18"/></svg>Details</button>
        <button id="back"><svg viewBox="0 0 96 96"><path d="M62 14L28 48l34 34"/></svg>Back</button>
        <div id="heading"><h1 id="headingText">USB update</h1><div id="source">USB drive</div></div>
    </div>
    <div id="main">
        <div id="panel" class="accent"><div class="cell">
            <svg viewBox="0 0 96 96" aria-hidden="true">
                <g id="drive">
                    <g stroke="#edf5ff" stroke-width="3">
                        <path d="M20 33V10H50V33M29 18v6m12-6v6M29 74h12"/>
                        <rect x="14" y="33" width="42" height="52" rx="8"/>
                    </g>
                    <path id="arrow" d="M76 22v42M64 52l12 12 12-12M63 74h26"/>
                    <path id="minus" d="M63 48h26"/>
                </g>
                <g id="done">
                    <path stroke="#edf5ff" d="M84 45a37 37 0 1 1-13-25"/>
                    <path stroke-width="5" d="M27 45l18 18 40-43"/>
                </g>
                <g id="problem">
                    <path stroke="#edf5ff" d="M44 13Q48 6 52 13L89 78Q92 84 85 84H11Q4 84 7 78Z"/>
                    <path stroke-width="6" d="M48 34v23m0 12v1"/>
                </g>
            </svg>
            <b id="label">USB update</b>
        </div></div>
        <div id="info"><div class="cell">
            <div id="context"></div>
            <h2 id="title">Reading update status…</h2>
            <div id="bar"><div id="fill" class="accent"></div></div>
            <div id="description"></div>
            <div id="recent"></div>
        </div></div>
    </div>
    <div id="log">
        <div id="lines"></div>
        <button id="up" aria-label="Scroll up"><svg viewBox="0 0 96 96"><path d="M15 64l33-32 33 32"/></svg></button>
        <button id="down" aria-label="Scroll down"><svg viewBox="0 0 96 96"><path d="M15 32l33 32 33-32"/></svg></button>
    </div>
    <div id="notice">
        <span id="keep"><svg viewBox="0 0 96 96"><path d="M45 13Q48 7 52 13L90 79Q92 85 85 85H11Q4 85 7 79ZM48 36v22m0 12v1"/></svg>Keep the car on and the USB drive connected.</span>
        <span id="safe"><svg viewBox="0 0 96 96"><circle cx="48" cy="48" r="39"/><path d="M29 49l13 13 25-28"/></svg>You can remove the USB drive.</span>
    </div>
</div>
<script>
'use strict';
var busy = true, inLog = false, lines = [], lastStatus = '';
function el(id) { return document.getElementById(id); }
function show(id, visible) { el(id).style.display = visible ? 'block' : 'none'; }
function text(id, value) { el(id).textContent = value; }

// Bright accents from nac/webapp/src/shared/theme.js, indexed by Device brand and ambience.
// The app service and its files may be replaced during this update.
var colours = {
    0: ['3fb4ff','c9a088','ff5363','b5ec1a','33c4e6','b2b409',null,null,'ff5363','cdb5a0'],
    1: ['feb73f','e8394d','1fb3d4','a5795c','4fb0b0','e8394d','1fb3d4','a5795c'],
    2: ['f1d384','ff4d7e','ff4d7e','5fd0d9',null,null,null,null,'ff4d7e','b2abff'],
    4: ['ff5363','e8394d'], 5: ['ff5363','e8394d']
};
function applyTheme() {
    var accent = '4aa3f0', entries, id;
    try {
        entries = colours[window.Device.GetCarBrand()];
        id = window.Device.GetHMITheme();
        if (entries) {
            accent = typeof id === 'number' && entries[id] || entries[0];
        }
    } catch (ignore) {}
    // Keep success and warning colours independent of the selected accent.
    text('theme', '.accent { color:#' + accent + '; }');
}
applyTheme();
try { window.HMI.Settings.addEventListener('themeSet', applyTheme); } catch (ignore) {}

function edges() {
    var log = el('lines');
    el('up').disabled = log.scrollTop <= 0;
    el('down').disabled = log.scrollTop + log.clientHeight >= log.scrollHeight - 1;
}
function scrollLog(direction) {
    var log = el('lines');
    log.scrollTop += direction * (log.clientHeight - 40);
    edges();
}
function view(details) {
    inLog = details;
    show('log', details);
    show('main', !details);
    el('back').style.display = details || !busy ? 'inline-block' : 'none';
    show('details', !details && lines.length > 0);
    text('headingText', details ? 'Update details' : 'USB update');
    if (details) { edges(); }
}
el('details').onclick = function () { view(true); };
el('up').onclick = function () { scrollLog(-1); };
el('down').onclick = function () { scrollLog(1); };
el('back').onclick = function () {
    if (inLog) { view(false); return; }
    if (busy) { return; }
    history.back();
    setTimeout(function () {
        location.href = 'file:///Data/mnt-wt/custom/share/appserver/nac-page.html';
    }, 3000);
};

function append(parent, tag, cls, value) {
    var node = document.createElement(tag);
    node.className = cls;
    node.textContent = value;
    parent.appendChild(node);
    return node;
}
var names = {aafs:'Android Auto full screen', aanav:'Android Auto turns',
    aawifi:'Wireless Android Auto', appserver:'App service', topswipe:'Swipe volume', usbupdate:'USB updater'};
function results(s) {
    var recent = el('recent'), log = el('lines'), pos = log.scrollTop, i, match, row;
    log.textContent = '';
    recent.textContent = '';
    for (i = 0; i < lines.length; i++) {
        append(log, 'div', lines[i] === s.error ? 'line warning' : 'line', lines[i]);
    }
    log.scrollTop = pos;
    if (s.bad && !s.busy) {
        if (s.saved) { append(recent, 'div', 'entry', 'Saved to nac-update-result.txt'); }
        return;
    }
    for (i = lines.length - 1; i >= 0 && recent.childNodes.length < 2; i--) {
        match = /^([a-z0-9-]+): (installed|removed)\b/.exec(lines[i]);
        if (!match) { continue; }
        row = append(recent, 'div', 'entry', '');
        append(row, 'span', 'result', match[2] === 'installed' ? 'Installed' : 'Removed');
        append(row, 'span', 'tick', '\u2713');
        append(row, 'span', '', Object.prototype.hasOwnProperty.call(names, match[1]) ? names[match[1]] : match[1]);
    }
}
function problem(error) {
    if (/: invalid NAC release archive$/.test(error)) {
        return 'The release archive is invalid. Copy a fresh release to the drive.';
    }
    if (/: install\.sh failed,/.test(error)) {
        var app = error.split(':')[0];
        return (Object.prototype.hasOwnProperty.call(names, app) ? names[app] : app) +
            ' failed to install. Remove the drive and plug it in again to retry.';
    }
    return error.length > 92 ? 'See Details for the full error message.' : error;
}
function nacUpdate(s) {
    var key = JSON.stringify(s), wasBusy = busy, removing = s.title === 'Removing',
        starting = s.text === 'Starting the apps', label, context, title, description = '';
    if (key === lastStatus) { return; }
    lastStatus = key;
    busy = s.busy;
    lines = s.lines.slice(0, -1);
    text('source', s.release ? 'NAC release ' + s.release : 'USB drive');
    document.body.className = busy ? (removing ? 'removing' : '') : 'finished ' + (s.bad ? 'failed' : 'success');
    if (busy) {
        label = removing ? 'Removing' : starting ? 'Starting apps' : 'Installing';
        context = removing ? 'Removing app' : starting ? 'Applying the update' :
            'Installing app ' + s.step + ' of ' + s.total;
        title = s.text.replace(/ \(\d+ of \d+\)$/, '');
        if (s.bad) { description = 'An earlier step failed. See Details.'; }
        el('fill').style.width = (s.total ? Math.round(100 * s.step / (s.total + 1)) : 5) + '%';
    } else {
        label = s.bad ? (s.title === 'Nothing was updated' ? 'Update failed' : 'Incomplete') : 'Complete';
        context = s.bad ? 'USB update' : 'USB update complete';
        title = s.title;
        if (s.bad) { description = problem(s.error); }
    }
    text('label', label);
    text('context', context);
    text('title', title);
    text('description', description);
    show('bar', busy && !removing && s.total > 0);
    results(s);
    // Always surface the final outcome, even if the driver was reading the log.
    view(inLog && !(wasBusy && !busy));
}
function read() {
    var s = document.createElement('script');
    // a new address each time: the browser keeps the files of earlier pages
    s.src = 'status.js?' + new Date().getTime();
    s.onload = s.onerror = function () {
        document.body.removeChild(s);
        if (busy) { setTimeout(read, 1000); }
    };
    document.body.appendChild(s);
}
read();
</script>
</body>
</html>
EOF
}

has_line() {                 # has_line LINE FILE
    local l
    [ -f "$2" ] || return 1
    while IFS= read -r l; do
        [ "$l" = "$1" ] && return 0
    done < "$2"
    return 1
}

owner_of() {                 # owner_of PATH APP: another app that has PATH
    local d a
    for d in "$APPS"/*; do
        [ -d "$d" ] || continue
        a=${d##*/}
        [ "$a" = "$2" ] && continue
        if has_line "$1" "$d/FILES"; then
            echo "$a"
            return 0
        fi
    done
    return 1
}

# --- services ----------------------------------------------------------------

# Stop every process whose program is one of the bin/ files listed in the
# files given (paths relative to CUSTOM), as the kernel names it in
# /proc/<pid>/exe (with " (deleted)" once the file was replaced).
stop_programs() {
    local progs f rel pids p exe i alive x
    progs=
    for f in "$@"; do
        [ -f "$f" ] || continue
        while IFS= read -r rel; do
            case $rel in bin/*) progs="$progs
$CUSTOM/$rel" ;; esac
        done < "$f"
    done
    [ -n "$progs" ] || return 0
    pids=
    for p in /proc/[0-9]*; do
        exe=$(readlink "$p/exe" 2>/dev/null) || continue
        exe=${exe% (deleted)}
        case "$progs
" in *"
$exe
"*) pids="$pids ${p#/proc/}" ;; esac
    done
    [ -n "$pids" ] || return 0
    echo "stopping$pids"
    kill $pids 2>/dev/null
    i=0
    while [ $i -lt 10 ]; do
        alive=
        for x in $pids; do
            kill -0 "$x" 2>/dev/null && alive="$alive $x"
        done
        [ -n "$alive" ] || return 0
        sleep 0.5
        i=$((i + 1))
    done
    kill -9 $alive 2>/dev/null
    return 0
}

# Start an app's start.d scripts, detached (a subshell that exits at once,
# so they don't stay children of this loop), logged like start.sh does.
start_services() {           # start_services FILES [release]
    local rel n
    mkdir -p "$LOGDIR"
    while IFS= read -r rel; do
        case $rel in
        start.d/*.sh)
            n=${rel##*/}
            n=${n%.sh}
            case "$2/$rel" in
            release/start.d/65-aanav.sh|release/start.d/66-aawifi.sh)
                # The wireless setup needs Android Auto's hook to be loaded first.
                sh "$CUSTOM/$rel" > "$LOGDIR/$n.log" 2>&1 < /dev/null ;;
            *) ( sh "$CUSTOM/$rel" > "$LOGDIR/$n.log" 2>&1 < /dev/null & ) ;;
            esac
            echo "started $rel"
            ;;
        esac
    done < "$1"
}

# --- removing ------------------------------------------------------------------

remove_app() {
    local app note rel
    app=$1
    if [ "$app" = "$ME" ]; then
        fail "$app: the USB updater can't remove itself"
        return
    fi
    if [ ! -d "$APPS/$app" ]; then
        say "$app: isn't installed"
        return
    fi
    CHANGED=1
    ui_busy "Removing" "$(app_title "$app" "$CUSTOM")"
    stop_programs "$APPS/$app/FILES"
    note=
    if [ -f "$APPS/$app/remove.sh" ]; then
        ( cd "$APPS/$app" && CUSTOM=$CUSTOM APP=$app sh ./remove.sh ) >> "$LOG" 2>&1 \
            || note=" (its remove.sh failed)"
    fi
    if [ -f "$APPS/$app/FILES" ]; then
        while IFS= read -r rel; do
            case $rel in
            ""|etc/*) ;;     # settings are kept
            *) rm -f "$CUSTOM/$rel" "$CUSTOM/$rel.old" ;;
            esac
        done < "$APPS/$app/FILES"
    fi
    rmdir "$CUSTOM/share/$app" 2>/dev/null
    rm -rf "$APPS/$app"
    sync
    say "$app: removed$note"
}

remove_map() {               # remove_map REGION
    if [ ! -f "$MAPS/$1.dat" ]; then
        say "speed limit map $1: isn't installed"
        return
    fi
    CHANGED=1
    ui_busy "Removing" "Speed limit map $1"
    rm -f "$MAPS/$1.dat"
    sync
    say "speed limit map $1: removed"
}

remove_all() {
    local d n
    for d in "$MAPS"/*.dat; do
        [ -f "$d" ] || continue
        d=${d##*/}
        remove_map "${d%.dat}"
    done
    n=0
    for d in "$APPS"/*; do
        [ -d "$d" ] || continue
        [ "${d##*/}" = "$ME" ] && continue
        remove_app "${d##*/}"
        n=$((n + 1))
    done
    [ $n -gt 0 ] || say "all: no apps to remove"
}

# --- unpacking -------------------------------------------------------------------

# Only these paths may be in a package.
allowed_path() {
    case $1 in
    APP|VERSION|install.sh|remove.sh) return 0 ;;
    bin|bin/|start.d|start.d/|etc|etc/|share|share/) return 0 ;;
    */../*|../*|*/..|..) return 1 ;;
    bin/?*|start.d/?*|etc/?*|share/?*) return 0 ;;
    esac
    return 1
}

# unpack FILE N: check and unpack a package into WORK/N; prints "N APP NAME"
# to WORK/pkgs. Any problem is reported and the package skipped.
unpack() {
    local f i base p app ver
    f=$1
    i=$2
    base=${f##*/}
    if ! gzip -t "$f" 2>/dev/null || ! gzip -dc "$f" 2>/dev/null | tar -tf - > "$WORK/$i.list" 2>/dev/null; then
        fail "$base: the file is damaged, copy it again"
        return
    fi
    while IFS= read -r p; do
        p=${p#./}
        [ -z "$p" ] && continue
        if ! allowed_path "$p"; then
            fail "$base: not a NAC update file ($p)"
            return
        fi
    done < "$WORK/$i.list"
    if [ "$3" = release ] && { ! gzip -dc "$f" 2>/dev/null | tar -tvf - > "$WORK/$i.types" 2>/dev/null ||
        grep -qv '^[-d]' "$WORK/$i.types"; }; then
        fail "$base: invalid file type in release package"
        return
    fi
    mkdir -p "$WORK/$i"
    if ! gzip -dc "$f" 2>/dev/null | tar -xf - -C "$WORK/$i" 2>/dev/null; then
        fail "$base: the file is damaged, copy it again"
        return
    fi
    app=$(firstline "$WORK/$i/APP")
    ver=$(firstline "$WORK/$i/VERSION")
    if ! valid_name "$app" || ! valid_version "$ver"; then
        fail "$base: not a NAC update file (APP or VERSION)"
        return
    fi
    if [ "$app" = "$ME" ] && [ ! -f "$WORK/$i/start.d/40-usbupdate.sh" ]; then
        fail "$base: not a NAC update file (no updater in it)"
        return
    fi
    echo "$i $app $base" >> "$WORK/pkgs"
}

# release_apps VERSION: the apps of a release, from its file list
# (WORK/release.list), sorted; nothing if a name isn't an app's or the updater
# isn't among them. The list is the archive's own, not one written here, so an
# app added later doesn't make an older updater refuse the release.
release_apps() {
    local p app apps
    apps=
    while IFS= read -r p; do
        case $p in
        RELEASE) continue ;;
        nac-update-?*-"$1".tar.gz) app=${p#nac-update-}; app=${app%-"$1".tar.gz} ;;
        *) return ;;
        esac
        valid_name "$app" || return
        apps="$apps $app"
    done < "$WORK/release.list"
    case " $apps " in *" $ME "*) ;; *) return ;; esac
    for app in $apps; do echo "$app"; done | sort -u
}

# A release contains one package per bundled app, all stamped with its version.
# Validate the whole bundle before any of its packages can be installed. Every
# app in it is installed: one new to this NAC comes with its settings file,
# which has it switched off until the NAC settings page switches it on.
unpack_release() {           # unpack_release ARCHIVE [manager]
    local f base ver app apps names i pkg
    f=$1
    base=${f##*/}
    ver=${base#nac-release-}
    ver=${ver%.tar.gz}
    apps=
    names=
    if valid_version "$ver" && gzip -t "$f" 2>/dev/null &&
        gzip -dc "$f" 2>/dev/null | tar -tf - > "$WORK/release.list" 2>/dev/null; then
        apps=$(release_apps "$ver")
        names=$(for app in $apps; do printf 'nac-update-%s-%s.tar.gz\n' "$app" "$ver"; done)
    fi
    if [ -z "$apps" ] ||
        [ "$(sort "$WORK/release.list")" != "$(printf 'RELEASE\n%s\n' "$names" | sort)" ] ||
        ! gzip -dc "$f" 2>/dev/null | tar -tvf - > "$WORK/release.types" 2>/dev/null ||
        grep -qv '^-' "$WORK/release.types"; then
        fail "$base: invalid NAC release archive"
        return 1
    fi
    if ! mkdir "$WORK/release" ||
        ! gzip -dc "$f" 2>/dev/null | tar -xf - -C "$WORK/release" 2>/dev/null ||
        [ "$(firstline "$WORK/release/RELEASE")" != "$ver" ]; then
        fail "$base: invalid NAC release version or contents"
        return 1
    fi
    i=0
    for app in $apps; do
        i=$((i + 1))
        pkg=nac-update-$app-$ver.tar.gz
        unpack "$WORK/release/$pkg" "$i" release
        if ! has_line "$i $app $pkg" "$WORK/pkgs" || [ "$(firstline "$WORK/$i/VERSION")" != "$ver" ]; then
            fail "$base: invalid package $pkg"
            return 1
        fi
    done
    # An old release on a stick left in the car would undo a newer one at the
    # next start. The manager shows both versions before it sends a release.
    if [ "$2" != manager ] && [ ! -f "${f%/*}/nac-allow-older.txt" ]; then
        for app in $apps; do
            pkg=$(firstline "$APPS/$app/VERSION")
            if valid_version "$pkg" && [ "$pkg" -gt "$ver" ]; then
                say "NAC release $ver is older than what is installed ($app: $pkg), not installed"
                say "To go back to it, put a file named nac-allow-older.txt on the stick"
                return 1
            fi
        done
    fi
    REL=$ver
    say "NAC release $ver"
}

# --- installing --------------------------------------------------------------------

install_pkg() {              # install_pkg DIR APP NAME [release]
    local dir app base ver rec old new d rel o dest ok
    dir=$1
    app=$2
    base=$3
    ver=$(firstline "$dir/VERSION")
    rec=$APPS/$app
    old=$(firstline "$rec/VERSION")
    if [ "$old" = "$ver" ]; then
        say "$app: $ver is already installed"
        return 1
    fi

    new=$WORK/$app.files
    : > "$new"
    for d in bin start.d etc share; do
        [ -d "$dir/$d" ] && ( cd "$dir" && find "$d" -type f )
    done | sort > "$new"

    while IFS= read -r rel; do
        o=$(owner_of "$rel" "$app")
        if [ -n "$o" ]; then
            fail "$app: $rel belongs to $o, not installed"
            return 1
        fi
    done < "$new"

    ui_busy "Installing ${REL:+NAC release $REL}" "$(app_title "$app" "$dir") ($STEP of $TOTAL)"
    if [ "$app" = "$ME" ]; then
        if ! sh -n "$dir/start.d/40-usbupdate.sh" 2>/dev/null; then
            fail "$app: the new updater is damaged, not installed"
            return 1
        fi
        rm -rf "$WORK/$ME.rec"
        [ -d "$rec" ] && cp -r "$rec" "$WORK/$ME.rec"
    else
        stop_programs "$new" "$rec/FILES"
    fi

    CHANGED=1
    # the files: a rename each, the replaced file kept as .old; settings
    # only where there are none
    while IFS= read -r rel; do
        dest=$CUSTOM/$rel
        mkdir -p "${dest%/*}"
        case $rel in
        etc/*)
            [ -e "$dest" ] || mv -f "$dir/$rel" "$dest"
            ;;
        *)
            [ -e "$dest" ] && mv -f "$dest" "$dest.old"
            mv -f "$dir/$rel" "$dest"
            case $rel in
            share/*) chmod 644 "$dest" ;;    # data, e.g. a settings description
            *) chmod 755 "$dest" ;;
            esac
            ;;
        esac
    done < "$new"

    # files the installed version had and this one hasn't
    if [ -f "$rec/FILES" ]; then
        while IFS= read -r rel; do
            case $rel in ""|etc/*) continue ;; esac
            has_line "$rel" "$new" || rm -f "$CUSTOM/$rel" "$CUSTOM/$rel.old"
        done < "$rec/FILES"
    fi

    ok=1
    if [ -f "$dir/install.sh" ]; then
        ( cd "$dir" && CUSTOM=$CUSTOM APP=$app VERSION=$ver sh ./install.sh ) >> "$LOG" 2>&1 || ok=
    fi

    # the record, the version last
    mkdir -p "$rec"
    cp "$new" "$rec/FILES.new" && mv -f "$rec/FILES.new" "$rec/FILES"
    if [ -f "$dir/remove.sh" ]; then
        cp "$dir/remove.sh" "$rec/remove.sh"
    else
        rm -f "$rec/remove.sh"
    fi
    if [ -n "$ok" ]; then
        echo "$ver" > "$rec/VERSION.new" && mv -f "$rec/VERSION.new" "$rec/VERSION"
    else
        rm -f "$rec/VERSION"
    fi
    sync

    if [ "$app" != "$ME" ] && [ "$4" != release ]; then
        start_services "$new"
    fi
    if [ -z "$ok" ]; then
        fail "$app: install.sh failed, plug the stick in again to retry"
        return 1
    fi
    # the updater's own line comes after its self-test (handle_stick)
    [ "$app" = "$ME" ] && return 0
    say "$app: installed $ver${old:+ (was $old)}"
    return 0
}

free_kb() {                  # what is free under CUSTOM: the column before the "%" one
    local w last
    last=
    for w in $(df -k "$CUSTOM" 2>/dev/null | tail -n 1); do
        case $w in *%) echo "$last"; return ;; esac
        last=$w
    done
}

# install_map FILE [manager]: the map is checked on the stick and again after
# copying, and replaces the old one only then.
install_map() {
    local f base info rc region date old olddate to need free cmd
    f=$1
    base=${f##*/}
    if [ ! -x "$MAP_CHECK" ]; then
        fail "$base: install the NAC apps first (the App service isn't installed)"
        return
    fi
    info=$("$MAP_CHECK" -m "$f" 2>/dev/null)
    rc=$?
    region=${info% *}
    date=${info##* }
    if [ $rc = 1 ]; then
        fail "$base: ${info:-not a speed limit map}, not installed"
        return
    elif [ $rc != 0 ] || ! valid_name "$region" || ! valid_version "$date"; then
        fail "$base: the installed App service doesn't know maps, update the NAC apps first"
        return
    fi
    to=$MAPS/$region.dat
    olddate=
    if [ -f "$to" ] && old=$("$MAP_CHECK" -m "$to" 2>/dev/null); then
        olddate=${old##* }
        if [ "$olddate" = "$date" ] && cmp -s "$f" "$to"; then
            say "speed limit map $region: $date is already installed"
            return
        fi
        if [ "$olddate" -gt "$date" ] && [ "$2" != manager ] && [ ! -f "${f%/*}/nac-allow-older.txt" ]; then
            say "speed limit map $region: $date is older than what is installed ($olddate), not installed"
            return
        fi
    fi
    cmd=cp
    need=$(($(wc -c < "$f") / 1024 + 1))
    if [ "$2" = manager ]; then    # it is on the NAC's flash already
        cmd=mv
        need=0
    fi
    free=$(free_kb)
    if [ -n "$free" ] && [ "$free" -lt $((need + MAP_RESERVE)) ]; then
        fail "$base: not enough room on the NAC ($((free / 1024)) MB free, $(((need + MAP_RESERVE) / 1024 + 1)) MB needed)"
        [ -n "$olddate" ] && say "Remove the installed map first, with a file named nac-remove-speedmap-$region.txt"
        return
    fi
    CHANGED=1
    ui_busy "Installing" "Speed limit map $region"
    mkdir -p "$MAPS"
    if ! $cmd "$f" "$to.new" 2>/dev/null || ! sync || [ "$("$MAP_CHECK" -m "$to.new" 2>/dev/null)" != "$info" ]; then
        rm -f "$to.new"
        fail "$base: copying it failed, not installed"
        return
    fi
    chmod 644 "$to.new"
    mv -f "$to.new" "$to"
    sync
    say "speed limit map $region: installed $date${olddate:+ (was $olddate)}"
}

has_maps() {                 # has_maps DIR
    local f
    for f in "$1"/nac-speedmap-*.dat; do
        [ -f "$f" ] && return 0
    done
    return 1
}

install_maps() {             # install_maps DIR [manager]: of each region the newest file
    local f g last
    rm -f "$MAPS"/*.new      # the power went while one was copied
    for f in "$1"/nac-speedmap-*.dat; do
        [ -f "$f" ] || continue
        last=$f
        for g in "${f%-*}"-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].dat; do
            [ -f "$g" ] && last=$g
        done
        if [ "$last" != "$f" ]; then
            say "${f##*/}: not used, ${last##*/} is"
        else
            install_map "$f" "$2"
        fi
    done
}

# The updater's own package, installed: check the new script, put the old
# one back if it fails.
check_new_self() {          # check_new_self OLDVERSION
    local old=$1
    if CUSTOM=$CUSTOM STATE=$STATE sh "$SELF" --selftest >> "$LOG" 2>&1; then
        return 0
    fi
    mv -f "$SELF.old" "$SELF"
    rm -rf "$APPS/$ME"
    [ -d "$WORK/$ME.rec" ] && cp -r "$WORK/$ME.rec" "$APPS/$ME"
    sync
    fail "$ME: the new updater failed its self-test, kept ${old:-the old one}"
    return 1
}

# --- one stick -----------------------------------------------------------------------

write_result() {             # write_result SOURCE [manager]
    cat "$RES" >> "$LOG"
    echo >> "$LOG"
    if [ "$2" = manager ]; then
        # Publish only a complete result, even if STATE is on a different filesystem.
        cp "$RES" "$1/$RESULT_NAME.tmp" && mv -f "$1/$RESULT_NAME.tmp" "$1/$RESULT_NAME"
        return
    fi
    rw=
    mount -o remount,rw "$1" 2>/dev/null && rw=1
    if [ "$2" = maps ]; then # after the rest of this stick's result
        cat "$RES" >> "$1/$RESULT_NAME" 2>/dev/null
    else
        cp "$RES" "$1/$RESULT_NAME" 2>/dev/null
    fi
    if [ $? = 0 ]; then
        echo "result written to $1"
        SAVED=1
    else
        echo "couldn't write the result to $1"
    fi
    sync
    [ -n "$rw" ] && mount -o remount,ro "$1" 2>/dev/null
}

collect_packages() {         # collect_packages DIR [manager]
    local stick f release best n i
    stick=$1
    release=
    best=
    for f in "$stick"/nac-release-*.tar.gz; do   # the newest one
        [ -f "$f" ] || continue
        n=${f##*/nac-release-}
        n=${n%.tar.gz}
        if ! valid_version "$n"; then
            [ -n "$release" ] || release=$f     # unless there is a proper one
        elif [ -z "$best" ] || [ "$n" -gt "$best" ]; then
            best=$n
            release=$f
        fi
    done
    if [ -n "$release" ]; then
        for f in "$stick"/nac-release-*.tar.gz; do
            [ "$f" = "$release" ] || say "${f##*/}: not used, ${release##*/} is"
        done
    fi
    if [ -n "$release" ]; then
        for f in "$stick"/nac-update-*.tar.gz "$stick"/nac-remove-*.txt; do
            [ -f "$f" ] || continue
            fail "Use the NAC release archive by itself, without individual updates or removal files"
            return 1
        done
        unpack_release "$release" "$2" || return 1
        : > "$WORK/release.start"
        return
    fi

    for f in "$stick"/nac-remove-*.txt; do
        [ "$2" = manager ] && break
        [ -f "$f" ] || continue
        n=${f##*/}
        n=${n#nac-remove-}
        n=${n%.txt}
        if [ "$n" = all ]; then
            remove_all
        elif [ "$n" != "${n#speedmap-}" ] && valid_name "${n#speedmap-}"; then
            remove_map "${n#speedmap-}"
        elif valid_name "$n"; then
            remove_app "$n"
        else
            fail "${f##*/}: not a NAC remove file"
        fi
    done

    i=0
    for f in "$stick"/nac-update-*.tar.gz; do
        [ -f "$f" ] || continue
        i=$((i + 1))
        unpack "$f" $i
    done
    return 0
}

handle_source() {            # handle_source DIR [manager|maps]; maps: only those
    local stick source i app base j a b self newself old_self mode
    stick=$1
    source=$2
    : > "$RES"
    BAD= FIRST_ERROR= CHANGED= REL= SAVED= UI_SHOWN= STEP=0 TOTAL=0
    UI=1
    [ "$source" = manager ] && UI=     # the manager shows it on the PC
    if [ "$source" = manager ]; then
        say "NAC manager package update, $(date '+%Y-%m-%d %H:%M:%S')"
    else
        [ "$source" = maps ] || echo "$stick|$(stick_id "$stick")" >> "$HANDLED"
        echo "$stick|$(stick_id "$stick")" >> "$MAPS_HANDLED"
        say "NAC USB update, $(date '+%Y-%m-%d %H:%M:%S')"
    fi
    rm -rf "$WORK"
    mkdir -p "$WORK" "$APPS"
    : > "$WORK/pkgs"
    [ "$source" = maps ] || collect_packages "$stick" "$source" || : > "$WORK/pkgs"
    mode=
    [ -f "$WORK/release.start" ] && mode=release

    # one package per app; the updater's own last
    self=
    while read -r i app base; do
        TOTAL=$((TOTAL + 1))
    done < "$WORK/pkgs"
    while read -r i app base; do
        [ "$app" = "$ME" ] || STEP=$((STEP + 1))
        n=0
        while read -r j a b; do
            [ "$a" = "$app" ] && n=$((n + 1))
        done < "$WORK/pkgs"
        if [ $n -gt 1 ]; then
            fail "$base: two files for $app on the stick, neither installed"
        elif [ "$app" = "$ME" ]; then
            self="$i $base"
        elif install_pkg "$WORK/$i" "$app" "$base" "$mode" && [ "$mode" = release ]; then
            cat "$APPS/$app/FILES" >> "$WORK/release.start"
            if [ "$app" = aawifi ] && [ -f "$CUSTOM/start.d/65-aanav.sh" ]; then
                echo start.d/65-aanav.sh >> "$WORK/release.start"
            fi
        fi
    done < "$WORK/pkgs"
    if [ "$mode" = release ]; then
        [ -n "$UI_SHOWN" ] && ui_busy "Installing NAC release $REL" "Starting the apps"
        sort -u "$WORK/release.start" > "$WORK/release.services"
        start_services "$WORK/release.services" release
    fi
    install_maps "$stick" "$source"    # the App service above checks them

    newself=
    if [ -n "$self" ]; then
        set -- $self
        STEP=$TOTAL
        old_self=$(firstline "$APPS/$ME/VERSION")
        if install_pkg "$WORK/$1" "$ME" "$2"; then
            if check_new_self "$old_self"; then
                newself=1
                say "$ME: installed $(firstline "$WORK/$1/VERSION")${old_self:+ (was $old_self)}"
            fi
        fi
    fi

    write_result "$stick" "$source"
    ui_done
    rm -rf "$WORK"
    rm -f "$RES"
    if [ -n "$newself" ]; then
        echo "running the new updater"
        drive_unlock
        rm -f "$MANAGER_PIDFILE" "$RELEASE_PIDFILE"
        exec sh "$SELF" $MODE
    fi
}

round() {
    local d f found line id h source
    # forget sticks that were unplugged, or unplugged and plugged in again
    # (the same folder, a new mount); a line without "|" is from an older
    # updater that handed over to this one: that stick counts as this mount
    for h in "$HANDLED" "$MAPS_HANDLED"; do
        [ -f "$h" ] || continue
        : > "$h.new"
        while IFS= read -r line; do
            d=${line%%|*}
            [ -d "$d" ] || continue
            id=$(stick_id "$d")
            case $line in
            *"|"*) [ "$line" = "$d|$id" ] || continue ;;
            esac
            echo "$d|$id" >> "$h.new"
        done < "$h"
        mv -f "$h.new" "$h"
    done
    for d in "$MEDIA"/*; do
        [ -d "$d" ] || continue
        id=$(stick_id "$d")
        found=
        source=
        if ! has_line "$d|$id" "$HANDLED"; then
            for f in "$d"/nac-update-*.tar.gz "$d"/nac-release-*.tar.gz "$d"/nac-remove-*.txt; do
                [ -f "$f" ] && found=1
            done
            has_maps "$d" && found=1
        elif ! has_line "$d|$id" "$MAPS_HANDLED" && has_maps "$d"; then
            found=1
            source=maps
        fi
        [ -n "$found" ] || continue
        echo "stick $d"
        sleep "$SETTLE"
        # the logs are being copied to a drive: next round
        if ! drive_lock; then
            echo "a drive is in use, waiting"
            continue
        fi
        [ -d "$d" ] && handle_source "$d" $source
        drive_unlock
    done
    for d in "$INBOX"/job-*; do
        [ -d "$d" ] && [ ! -f "$d/.started" ] || continue
        drive_lock || continue   # it may restart nac-appserver, which is copying
        : > "$d/.started" || { drive_unlock; continue; }
        handle_source "$d" manager
        drive_unlock
    done
}

selftest() {
    for t in sh tar gzip readlink ln find sort head tail tr sed cut mv cp rm mkdir chmod kill sleep mount sync date df wc cmp; do
        if ! which "$t" > /dev/null 2>&1; then
            echo "selftest: $t missing"
            return 1
        fi
    done
    if ! touch "$CUSTOM/.selftest" 2>/dev/null; then
        echo "selftest: can't write to $CUSTOM"
        return 1
    fi
    rm -f "$CUSTOM/.selftest"
    if [ -d "$APPS" ] && [ ! -r "$APPS" ]; then
        echo "selftest: can't read $APPS"
        return 1
    fi
    echo "selftest: ok"
    return 0
}

# --- main ----------------------------------------------------------------------------

MODE=
case $1 in
--selftest) selftest; exit $? ;;
--once) MODE=--once ;;
esac

mkdir -p "$STATE"
p=$(cat "$PIDFILE" 2>/dev/null)
if [ -n "$p" ] && [ "$p" != $$ ] && grep -q 40-usbupdate "/proc/$p/cmdline" 2>/dev/null; then
    echo "already running ($p)"
    exit 0
fi
echo $$ > "$PIDFILE"

if [ -n "$MODE" ]; then
    round
    exit 0
fi
echo $$ > "$MANAGER_PIDFILE"
echo $$ > "$RELEASE_PIDFILE"
while :; do
    round
    sleep "$INTERVAL"
done
