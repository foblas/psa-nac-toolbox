"""The NAC web browser's settings: the live settings.ini of Connected Apps.

The engine (/usr/bin/WebBrowser 0 0, the browser behind Connected Apps)
keeps all its settings in

    /Data/mnt-wt/ovip-sys-brw-webbrowser/userdata/brw/uid0bcid0/settings.ini

and that is the file it goes by. /usr/share/brw/uid0bcid0.ini (read-only
root fs) is only the factory template: it is copied to settings.ini when
settings.ini doesn't exist (first start, or the user data wiped). Values
the system sets later (e.g. [Certificates] importCertificates) are only in
settings.ini, so it is edited in place, never rebuilt. (Verified on the
bench: defaultZoom in settings.ini takes effect; in the factory file it
doesn't, while settings.ini exists.)

settings.ini is Qt's own ini format, rewritten by the engine when it
starts: no comments, keys sorted, string lists as "a, b". The help shown
for a key is its comment in the factory file. Editing changes only the
value part of the edited lines; every other byte stays as it is.

Saving stops the browser (it rewrites the file itself), writes the file,
keeps the file as it was before the first save as settings.ini.orig, and
starts the browser again.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass, field

from nac_manager.shell.quoting import shell_quote

USER_DIR = "/Data/mnt-wt/ovip-sys-brw-webbrowser/userdata/brw/uid0bcid0"
SETTINGS = f"{USER_DIR}/settings.ini"
ORIG = SETTINGS + ".orig"
FACTORY = "/usr/share/brw/uid0bcid0.ini"
NAME = "settings.ini"
APP_SERVICE = "ovip-sys-brw-webbrowser.service"  # PortalBrowserApplication (Connected Apps)
ENGINE_SERVICE = "ovip-pi-wb-0-0.service"         # /usr/bin/WebBrowser 0 0
FACTORY_SERVICE = "oip-pi-wbf.service"            # WebBrowserFactory: starts the engine
STAGE = "/tmp/nac-brw/settings.ini"
MODE = "770"  # as the engine makes it: -rwxrwx--- root root

PROTOCOLS = ("http", "https", "data", "file", "about", "ws", "wss", "tel", "geo", "ftp")

# Shown first, as "Most used".
COMMON = [
    ("BrowserSettings", "startUrl"),
    ("Common", "enabledOnlyProtocols"),
    ("Common", "blackListLocations"),
    ("Common", "accessibleOnlyLocations"),
    ("BrowserSettings", "javascriptEnabled"),
    ("BrowserSettings", "javascriptCanOpenWindows"),
    ("BrowserSettings", "popupAllowed"),
    ("BrowserSettings", "defaultZoom"),
    ("Certificates", "sslErrorHandling"),
    ("Plugin", "activated"),
    ("Gestures", "gesturePanSupport"),
    ("Gestures", "gesturePinchSupport"),
    ("Gestures", "gestureSwipeSupport"),
    ("Common", "watchdogTimeout"),
    ("ResourceManagement", "irreversibleMemoryThreshold"),
]
COMMON_TITLE = "* Most used"

# For keys the factory file has no comment for.
HELP = {
    ("BrowserSettings", "startUrl"): "Page loaded when the browser starts with no page to restore. Empty: none.",
    ("Common", "enabledOnlyProtocols"):
        "Only these URL schemes may be opened (none ticked: all, minus disabledProtocols). "
        "http isn't in the factory list.",
    ("Common", "disabledProtocols"): "URL schemes that may never be opened.",
    ("BrowserSettings", "javascriptEnabled"): "Run JavaScript on pages.",
    ("BrowserSettings", "javascriptCanOpenWindows"): "Let scripts open new windows (window.open).",
    ("BrowserSettings", "javascriptCanCloseWindows"): "Let scripts close windows (window.close).",
    ("BrowserSettings", "javascriptCanAccessClipboard"): "Let scripts read and write the clipboard.",
    ("BrowserSettings", "popupAllowed"): "Allow pop-up windows.",
    ("BrowserSettings", "defaultZoom"): "Page zoom when a page opens, 1.0 = 100 %.",
    ("BrowserSettings", "autoLoadImages"): "Load images on pages.",
    ("BrowserSettings", "localStorageEnabled"): "Let pages keep data (localStorage).",
    ("BrowserSettings", "privateBrowsingEnabled"): "Don't keep history, cookies or cache.",
    ("Plugin", "activated"):
        "The plugins the browser loads: the JS APIs pages get (Vehicle, Radio, Media, ...). "
        "Only plugins with a section in this file can be loaded.",
    ("Gestures", "gesturePanSupport"): "Drag to scroll pages.",
    ("Gestures", "gesturePinchSupport"): "Pinch to zoom.",
    ("Gestures", "gestureSwipeSupport"): "Swipe gestures.",
    ("Gestures", "gestureTapSupport"): "Tap to click.",
    ("Gestures", "multitouchEnabled"): "Pass multi-touch events to pages.",
    ("UserAgent", "templates"): "User agent strings; activeTemplate picks one, counting from 0.",
    ("UserAgent", "activeTemplate"): "Which of the templates is sent, counting from 0.",
    ("Certificates", "importCertificates"): "CA certificate file(s) the browser trusts, set by the system.",
}

_KEY = re.compile(r"^(\s*)([A-Za-z_][\w.]*)(\s*)=(.*)$")
_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_CHOICE = re.compile(r"^\s*(?:[A-Z_]+\s*=\s*)?(-?\d+)\s*-\s*(.+?)\s*$")
_INT = re.compile(r"^-?\d+$")
_FLOAT = re.compile(r"^-?\d+\.\d+$")


@dataclass
class Entry:
    section: str
    key: str
    line: int            # index into IniDoc.lines
    value: str           # without quotes, the inline comment and outer spaces
    help: str = ""       # the comment block above (in the factory file)
    kind: str = "text"   # bool, int, float, choice, set, plugins, text
    choices: list[tuple[str, str]] = field(default_factory=list)  # (value, label)
    quoted: bool = False  # value is in "..." (kept that way)
    inline: str = ""      # an inline comment, e.g. ";(0-no cache, 1 - only cache, 2 - mix)"

    @property
    def id(self) -> tuple[str, str]:
        return (self.section, self.key)


def _split_value(rest: str) -> tuple[str, str, str]:
    """'  0 ;(comment)' -> ('  ', '0', ' ;(comment)'): lead, value, tail.
    A ';' starts an inline comment unless inside quotes."""
    in_q = False
    for i, c in enumerate(rest):
        if c == '"':
            in_q = not in_q
        elif c == ";" and not in_q and (i == 0 or rest[i - 1] in " \t"):
            body, tail = rest[:i], rest[i:]
            break
    else:
        body, tail = rest, ""
    stripped = body.strip()
    lead = body[:len(body) - len(body.lstrip())]
    trail = body[len(lead) + len(stripped):]
    return lead, stripped, trail + tail


def _choices(help_text: str, inline: str) -> list[tuple[str, str]]:
    if "bitmask" in help_text.lower():
        return []
    out = []
    for line in help_text.splitlines():
        m = _CHOICE.match(line.split(";")[-1])
        if m:
            out.append((m.group(1), m.group(2)))
    if not out and inline:
        for part in inline.strip(" ;()").split(","):
            m = _CHOICE.match(part)
            if m:
                out.append((m.group(1), m.group(2)))
    return out


class IniDoc:
    """An ini file as lines. *help_from*: a document (the factory file)
    whose comments are the help for the same keys here."""

    def __init__(self, text: str, help_from: IniDoc | None = None) -> None:
        self.lines = text.split("\n")  # the last item is "" when the text ends with \n
        self.help_from = help_from
        self.entries: list[Entry] = []
        self._parse()

    def _parse(self) -> None:
        self.entries = []
        section = ""
        comment: list[str] = []
        for i, line in enumerate(self.lines):
            stripped = line.strip()
            m = _SECTION.match(line)
            if m:
                section, comment = m.group(1).strip(), []
                continue
            if stripped.startswith((";", "#")):
                text = stripped.lstrip(";#").strip()
                if not text.startswith("*****"):
                    comment.append(text)
                continue
            m = _KEY.match(line)
            if not m or not section:
                if not stripped:
                    comment = []
                else:  # an odd line, e.g. "cc;SPO_ENABLED_USER = 2 - ...": read as a comment
                    comment.append(stripped)
                continue
            _lead, value, tail = _split_value(m.group(4))
            quoted = len(value) >= 2 and value[0] == value[-1] == '"'
            e = Entry(section, m.group(2), i, value[1:-1] if quoted else value,
                      "\n".join(comment).strip(), quoted=quoted, inline=tail.strip())
            src = self.help_from.get(section, e.key) if self.help_from else None
            if src is not None:
                e.help, e.inline = e.help or src.help, e.inline or src.inline
            e.help = e.help or HELP.get(e.id, "")
            self._classify(e)
            self.entries.append(e)
            comment = []

    def _classify(self, e: Entry) -> None:
        v = e.value
        if e.section == "Plugin" and e.key == "activated":
            e.kind = "plugins"
        elif e.key in ("enabledOnlyProtocols", "disabledProtocols"):
            e.kind = "set"
            e.choices = [(p, p) for p in PROTOCOLS]
        elif v in ("true", "false"):
            e.kind = "bool"
        elif (ch := _choices(e.help, e.inline)) and v in {c for c, _ in ch}:
            e.kind, e.choices = "choice", ch
        elif _INT.match(v):
            e.kind = "int"
        elif _FLOAT.match(v):
            e.kind = "float"

    # --- reading -------------------------------------------------------------

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def sections(self) -> list[str]:
        seen: list[str] = []
        for e in self.entries:
            if e.section not in seen:
                seen.append(e.section)
        return seen

    def in_section(self, section: str) -> list[Entry]:
        if section == COMMON_TITLE:
            return [e for sid in COMMON if (e := self.get(*sid))]
        return [e for e in self.entries if e.section == section]

    def get(self, section: str, key: str) -> Entry | None:
        return next((e for e in self.entries if e.section == section and e.key == key), None)

    def plugin_sections(self) -> list[str]:
        """Sections that describe a plugin (they have a libraryPath)."""
        return [s for s in self.sections() if self.get(s, "libraryPath")]

    # --- editing -------------------------------------------------------------

    def set(self, section: str, key: str, value: str) -> bool:
        """Change one value in place; True if the text changed. A text value
        with , or ; is written in quotes: unquoted, Qt reads a , as a list
        separator and a ; as the start of a comment."""
        e = self.get(section, key)
        if e is None:
            raise KeyError(f"[{section}] {key}")
        if "\n" in value or "\r" in value:
            raise ValueError("a value must be one line")
        m = _KEY.match(self.lines[e.line])
        assert m
        lead, _old, tail = _split_value(m.group(4))
        quote = e.quoted or (e.kind == "text" and any(c in value for c in ",;"))
        shown = f'"{value}"' if quote else value
        new = f"{m.group(1)}{m.group(2)}{m.group(3)}={lead}{shown}{tail}"
        if new == self.lines[e.line]:
            return False
        self.lines[e.line] = new
        e.value, e.quoted = value, quote
        return True


def list_value(e: Entry) -> list[str]:
    """The items of a set ('a;b') or plugins ('a, b') value."""
    sep = "," if e.kind == "plugins" else ";"
    return [p.strip() for p in e.value.split(sep) if p.strip()]


def join_list(e: Entry, items: list[str]) -> str:
    return (", " if e.kind == "plugins" else ";").join(items)


def check_value(e: Entry, value: str) -> str:
    """Why *value* can't be stored for *e* ("" = it can)."""
    if "\n" in value or "\r" in value:
        return "must be one line"
    if e.kind == "bool" and value not in ("true", "false"):
        return "true or false"
    if e.kind == "int" and not _INT.match(value):
        return "a whole number"
    if e.kind == "float" and not (_FLOAT.match(value) or _INT.match(value)):
        return "a number, e.g. 1.0"
    if e.kind == "choice" and value not in {c for c, _ in e.choices}:
        return "one of " + ", ".join(c for c, _ in e.choices)
    if '"' in value or "\\" in value:
        return 'no " or \\ (Qt would read them as escapes)'
    return ""


def check_doc(doc: IniDoc) -> str:
    """Why the file shouldn't be saved as it is ("" = it can)."""
    on, page = doc.get("BrowserSettings", "errorPageEnabled"), doc.get("ErrorLogger", "customErrorPagePath")
    if on and on.value == "true" and page and "/uidXaidY/" in page.value:
        return ("errorPageEnabled=true needs an error page of your own in customErrorPagePath: the "
                "factory path doesn't exist, and Connected Apps then shows only \"No such file\" "
                "instead of any page while the NAC has no network. Set errorPageEnabled to false")
    return ""


def diff(old: str, new: str) -> list[str]:
    return list(difflib.unified_diff(old.split("\n"), new.split("\n"), f"{NAME} (on the NAC)",
                                     f"{NAME} (edited)", n=1, lineterm=""))


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# --- NAC commands -------------------------------------------------------------------

def read_command() -> str:
    """Prints BRWINI_SHA=<sha>, [BRWINI_ORIG], BRWINI_RUNNING=<0|1>,
    BRWINI_BEGIN, settings.ini, BRWINI_END, then BRWFAC_BEGIN, the factory
    file, BRWFAC_END; or BRWINI_MISSING."""
    return (f"F={shell_quote(SETTINGS)}; if [ -f $F ]; then echo BRWINI_SHA=$(sha256sum < $F | cut -c1-64); "
            "[ -f $F.orig ] && echo BRWINI_ORIG; "
            "if ps | grep -q '[W]ebBrowser 0 0 '; then echo BRWINI_RUNNING=1; else echo BRWINI_RUNNING=0; fi; "
            f"echo BRWINI_BEGIN; cat $F; echo BRWINI_END; echo BRWFAC_BEGIN; cat {shell_quote(FACTORY)} 2>/dev/null; "
            "echo BRWFAC_END; else echo BRWINI_MISSING; fi")


@dataclass
class ReadResult:
    text: str = ""
    factory: str = ""
    sha: str = ""
    has_orig: bool = False
    running: bool = False
    intact: bool = False
    error: str = ""

    def doc(self) -> IniDoc:
        return IniDoc(self.text, IniDoc(self.factory) if self.factory else None)


def _between(out: str, begin: str, end: str) -> str | None:
    if begin + "\n" not in out or end not in out:
        return None
    return out.split(begin + "\n", 1)[1].rsplit(end, 1)[0]


def parse_read(output: str) -> ReadResult:
    r = ReadResult()
    out = output.replace("\r\n", "\n")
    if "BRWINI_MISSING" in out:
        r.error = ("there is no settings.ini: the browser makes it when it first starts "
                   "(open Connected Apps once)")
        return r
    body = _between(out, "BRWINI_BEGIN", "BRWINI_END")
    if body is None:
        r.error = "no answer from the NAC"
        return r
    for line in out.split("BRWINI_BEGIN\n", 1)[0].splitlines():
        if line.startswith("BRWINI_SHA="):
            r.sha = line.split("=", 1)[1].strip()
        elif line.strip() == "BRWINI_ORIG":
            r.has_orig = True
        elif line.startswith("BRWINI_RUNNING="):
            r.running = line.strip().endswith("1")
    r.text = body
    r.factory = _between(out, "BRWFAC_BEGIN", "BRWFAC_END") or ""
    r.intact = bool(r.sha) and sha256(body) == r.sha
    if not r.intact:
        r.error = "the file didn't arrive intact (read it over SSH to edit it)"
    return r


def _stop() -> str:
    return f"systemctl stop {APP_SERVICE} {ENGINE_SERVICE}"


def write_command(base_sha: str, new_sha: str) -> str:
    """Stop the browser, then move the staged file into place, if
    settings.ini is still the one that was edited (*base_sha*; checked after
    the stop, as the browser may write it then). Keeps the file as it was
    before the first save as settings.ini.orig. Doesn't start the browser
    again (restart_command() does). Prints BRWINI_CHANGED, BRWINI_STAGE_BAD
    or BRWINI_WRITE_RC=<rc>, and BRWINI_SHA=<sha now>."""
    f, s = shell_quote(SETTINGS), shell_quote(STAGE)
    return (f"F={f}; S={s}; {_stop()}; "
            f'if [ "$(sha256sum < $F | cut -c1-64)" != {base_sha} ]; then echo BRWINI_CHANGED; '
            f'elif [ "$(sha256sum < $S | cut -c1-64)" != {new_sha} ]; then echo BRWINI_STAGE_BAD; '
            f"else {{ [ -f $F.orig ] || cp -p $F $F.orig; }} && cp $S $F.tmp && chmod {MODE} $F.tmp && "
            "mv $F.tmp $F && sync; echo BRWINI_WRITE_RC=$?; fi; "
            "echo BRWINI_SHA=$(sha256sum < $F | cut -c1-64); rm -f $S $S.bak")


def restore_command() -> str:
    """Stop the browser and put settings.ini.orig back (it stays, unchanged).
    Prints BRWINI_NO_ORIG or BRWINI_WRITE_RC=<rc>, and BRWINI_SHA=<sha now>."""
    return (f"F={shell_quote(SETTINGS)}; if [ ! -f $F.orig ]; then echo BRWINI_NO_ORIG; else {_stop()}; "
            f"cp -p $F.orig $F.tmp && chmod {MODE} $F.tmp && mv $F.tmp $F && sync; echo BRWINI_WRITE_RC=$?; "
            "echo BRWINI_SHA=$(sha256sum < $F | cut -c1-64); "
            "echo BRWINI_ORIG_SHA=$(sha256sum < $F.orig | cut -c1-64); fi")


def restart_command() -> str:
    """Restart the browser: Connected Apps and the engine stopped, the
    factory restarted, Connected Apps started (it has the factory start the
    engine and create the page window). Restarting only Connected Apps or
    only the engine leaves the factory out of step: no page window. Waits
    up to 20 s for the page window; now and then it doesn't come (about 1 in
    5 on the bench), then the whole restart is done once more. Prints
    BRW_RESTART_RC=<rc> and BRW_WINDOW=<id> or BRW_NO_WINDOW."""
    return (f"brw_w=; for brw_try in 1 2; do "
            f"{_stop()}; systemctl restart {FACTORY_SERVICE} && "
            f"sleep 1 && systemctl start {APP_SERVICE}; echo BRW_RESTART_RC=$?; i=0; "
            'while [ -z "$brw_w" ] && [ $i -lt 20 ]; do sleep 1; i=$((i+1)); '
            "brw_w=$(dbus-send --system --print-reply --dest=conn.brw.Browser1000000 /Browser "
            "conn.brw.IBrowser.getPageWindows 2>/dev/null | grep -o 'int64 [0-9]*' | head -n 1 | cut -d' ' -f2); done; "
            '[ -n "$brw_w" ] && break; done; '
            'if [ -n "$brw_w" ]; then echo BRW_WINDOW=$brw_w; else echo BRW_NO_WINDOW; fi')


@dataclass
class WriteResult:
    sha: str = ""
    error: str = ""


def parse_write(output: str, expect_sha: str | None = None) -> WriteResult:
    r = WriteResult()
    rc: int | None = None
    for line in output.splitlines():
        if line.startswith("BRWINI_SHA="):
            r.sha = line.split("=", 1)[1].strip()
        elif line.startswith("BRWINI_ORIG_SHA=") and expect_sha is None:
            expect_sha = line.split("=", 1)[1].strip()
        elif line.startswith("BRWINI_WRITE_RC="):
            try:
                rc = int(line.split("=", 1)[1])
            except ValueError:
                rc = -1
    if "BRWINI_CHANGED" in output:
        r.error = "settings.ini on the NAC changed since it was read: read it again"
    elif "BRWINI_STAGE_BAD" in output:
        r.error = "the new file didn't arrive intact"
    elif "BRWINI_NO_ORIG" in output:
        r.error = "there is no settings.ini.orig: this tool never changed the file"
    elif rc is None:
        r.error = "no answer from the NAC"
    elif rc != 0:
        r.error = f"writing settings.ini failed (rc {rc})"
    elif expect_sha and r.sha != expect_sha:
        r.error = "settings.ini on the NAC isn't the one that was sent"
    return r
