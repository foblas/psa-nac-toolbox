"""The NAC's web browser ("Connected Apps", the Portal Browser): open a URL in it.

Two programs make up the browser:
    /usr/bin/WebBrowser        the engine; D-Bus conn.brw.Browser1000000
    PortalBrowserApplication   the HMI screen; D-Bus com.ovip.hmi.PortalBrowserService

The engine has one page window, /Browser/IWebPageWindow<id>. Its id changes
when the browser restarts, so it is looked up each time
(conn.brw.IBrowser.getPageWindows). conn.brw.IWebPageWindow.load(url) loads a
page into it; it only appears on the screen once the HMI shows the browser
screen (PortalBrowserHMIService.sltShowPortalBrowserScreen, purpose 0 keeps
the loaded page). setVisible(true) alone doesn't bring it to the front.
"""

from __future__ import annotations

from dataclasses import dataclass

from nac_manager.shell.quoting import shell_quote

ENGINE = "conn.brw.Browser1000000"
PORTAL = "com.ovip.hmi.PortalBrowserService"

# Over SSH. On the UART console the whole command must fit its line limit
# (1000 bytes), which leaves about 250 characters for the URL.
MAX_URL = 2000


def check_url(url: str) -> str:
    """Why *url* can't be sent ("" = it can)."""
    if not url.strip():
        return "URL missing"
    if any(c in url for c in "\r\n\0"):
        return "URL must be one line"
    if len(url) > MAX_URL:
        return f"URL too long (max {MAX_URL} characters)"
    if ":" not in url:
        return "URL needs a scheme, e.g. http://, https://, data:, file://"
    return ""


def open_url_command(url: str, show: bool = True) -> str:
    """Load *url* into the browser's page window and (if *show*) bring up the
    browser screen. Prints BRW_WINDOW=<id>, BRW_LOAD=<retval>, BRW_URL=<url
    now>, BRW_SHOWN; or BRW_NO_WINDOW if the browser isn't running."""
    show_cmd = (f" dbus-send --system --print-reply --dest={PORTAL} /OPortalBrowserHMIService"
                " com.ovip.hmi.PortalBrowserHMIService.sltShowPortalBrowserScreen int32:0"
                " >/dev/null 2>&1 && echo BRW_SHOWN;") if show else ""
    return (
        f'brw_b="dbus-send --system --print-reply --dest={ENGINE}"; '
        "brw_w=$($brw_b /Browser conn.brw.IBrowser.getPageWindows 2>/dev/null"
        " | grep -o 'int64 [0-9]*' | head -n 1 | cut -d' ' -f2); "
        'if [ -z "$brw_w" ]; then echo BRW_NO_WINDOW; else '
        'brw_p="/Browser/IWebPageWindow$brw_w conn.brw.IWebPageWindow"; echo "BRW_WINDOW=$brw_w"; '
        f'echo "BRW_LOAD=$($brw_b $brw_p.load {shell_quote("string:" + url)} 2>&1'
        " | grep -o 'int32 -*[0-9]*' | head -n 1)\"; sleep 1; "
        'echo "BRW_URL=$($brw_b $brw_p.getUrl 2>/dev/null'
        r""" | sed -n 's/^ *string "\(.*\)"$/\1/p')";"""
        f"{show_cmd} fi"
    )


@dataclass
class OpenResult:
    window: str = ""
    loaded: bool = False
    url: str = ""
    shown: bool = False
    error: str = ""


def parse_open(output: str) -> OpenResult:
    r = OpenResult()
    for line in output.splitlines():
        line = line.strip()
        if line == "BRW_NO_WINDOW":
            r.error = "the browser isn't running (no page window): open Connected Apps once"
        elif line.startswith("BRW_WINDOW="):
            r.window = line.split("=", 1)[1]
        elif line.startswith("BRW_LOAD="):
            value = line.split("=", 1)[1]
            r.loaded = value == "int32 0"
            if not r.loaded:
                r.error = f"load() returned {value or 'nothing'}"
        elif line.startswith("BRW_URL="):
            r.url = line.split("=", 1)[1]
        elif line == "BRW_SHOWN":
            r.shown = True
    return r
