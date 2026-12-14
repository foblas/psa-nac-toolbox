"""NAC app service (nac-appserver): fetching the app from a bridge, the
start-up script, the NAC commands, and the install/remove Tasks. The C program
itself is tested on the build machine (nac/apps/appserver/src/test_appserver.py)."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import socket
import struct
import subprocess
import threading

import pytest

from nac_manager import appserver as asv
from nac_manager import remote_files as rf
from nac_manager.models import ActionStatus, CommandResult, JournalEntry

SH = shutil.which("sh")


class FakeBridge:
    """Serves the startup socket and the chunks-v1 bundle like the bridge."""

    def __init__(self, boot: bytes, bundle: bytes, meta_overrides: dict | None = None):
        self.boot, self.bundle = boot, bundle
        self.meta = {"ok": True, "id": "app-bundle", "type": "js", "transfer": "chunks-v1",
                     "totalBytes": len(bundle), "offset": 0,
                     "bundleId": hashlib.sha256(bundle).hexdigest()[:32]}
        self.meta.update(meta_overrides or {})
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    @staticmethod
    def _frame(opcode: int, payload: bytes) -> bytes:
        n = len(payload)
        head = bytes([0x80 | opcode])
        head += bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else \
            bytes([127]) + struct.pack(">Q", n)
        return head + payload

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            req = b""
            while b"\r\n\r\n" not in req:
                req += c.recv(4096)
            path = req.split(b" ")[1].decode()
            key = [line.split(b":", 1)[1].strip() for line in req.split(b"\r\n")
                   if line.lower().startswith(b"sec-websocket-key")][0]
            accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            if path == "/":
                c.sendall(self._frame(1, self.boot))
            else:
                c.sendall(self._frame(1, json.dumps(self.meta).encode()))
                for i in range(0, len(self.bundle), 8192):
                    c.sendall(self._frame(1, self.bundle[i:i + 8192]))
            c.sendall(self._frame(8, struct.pack(">H", 1000)))
            c.close()

    def close(self):
        self.srv.close()


BOOT = b"(function (startupSocket) {}(this));"
BUNDLE = json.dumps({"ok": True, "id": "app-bundle", "type": "js", "content": "x" * 20000}).encode()


def test_fetch_app_checks_size_and_bundle_id():
    bridge = FakeBridge(BOOT, BUNDLE)
    try:
        app = asv.fetch_app(f"127.0.0.1:{bridge.port}")
        assert app.bootloader == BOOT and app.bundle == BUNDLE
        assert app.bundle_id == hashlib.sha256(BUNDLE).hexdigest()[:32]
    finally:
        bridge.close()
    for bad, match in (({"totalBytes": len(BUNDLE) + 1}, "announced"),
                       ({"bundleId": "0" * 32}, "doesn't match"),
                       ({"transfer": "other"}, "metadata")):
        bridge = FakeBridge(BOOT, BUNDLE, bad)
        try:
            with pytest.raises(ValueError, match=match):
                asv.fetch_app(f"127.0.0.1:{bridge.port}")
        finally:
            bridge.close()


def test_status_and_remove_commands():
    s = asv.parse_status("AS_INSTALLED\r\nAS_RUNNING=123\r\nAS_LISTENING\r\nAS_COPY\r\n")
    assert s.installed and s.running == "123" and s.listening and s.copy
    assert not asv.parse_status("AS_STOPPED\n").running
    assert asv.WWW in asv.remove_command() and asv.WWW not in asv.remove_command(keep_copy=True)
    assert asv.PAGE in asv.remove_command(keep_copy=True)  # the settings page goes with the program
    assert asv.PAGE_LOADER in asv.remove_command(keep_copy=True)  # and so does its loader
    assert ":18300 " in asv.status_command()


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_start_script(tmp_path):
    script = rf.read(asv.START).decode()
    assert "\r" not in script
    fake = tmp_path / "nac-appserver"
    script = (script.replace(asv.BIN, fake.as_posix()).replace(asv.WWW, (tmp_path / "www").as_posix())
              .replace(asv.PIDFILE, (tmp_path / "pid").as_posix()))
    out = subprocess.run([SH, "-c", script], capture_output=True, text=True).stdout
    assert "missing" in out
    fake.write_text("#!/bin/sh\necho started \"$@\"\n")
    fake.chmod(0o755)
    out = subprocess.run([SH, "-c", script], capture_output=True, text=True).stdout
    assert "started -w" in out and (tmp_path / "www").is_dir()


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_start_script_switches_the_browsers_error_page_off(tmp_path):
    ini = tmp_path / "settings.ini"
    script = rf.read(asv.START).decode().replace(
        "/Data/mnt-wt/ovip-sys-brw-webbrowser/userdata/brw/uid0bcid0/settings.ini", ini.as_posix())
    head = script[:script.index('\n[ -x "$B" ]')].replace("sleep 3", "sleep 0.1")  # before the service starts

    def run(text: str) -> str:
        ini.write_bytes(text.encode())
        return subprocess.run([SH, "-c", head + "\nwait"], capture_output=True, text=True).stdout

    factory = "customErrorPagePath=/mnt/userdata/browser/uidXaidY/errorlogger/errorpage.html\n"
    rest = "[BrowserSettings]\ntemplates=User1, LANG:%LANG%\nerrorPageEnabled={}\n"
    assert "switched off" in run(rest.format("true") + factory)
    assert ini.read_bytes().decode() == rest.format("false") + factory  # nothing else changed
    assert not list(tmp_path.glob("*.fix"))
    for text in (rest.format("false") + factory, rest.format("true") + "customErrorPagePath=/Data/mine.html\n"):
        assert run(text) == "" and ini.read_bytes().decode() == text
    ini.unlink()
    assert subprocess.run([SH, "-c", head], capture_output=True, text=True).stdout == ""  # no browser yet


class Runner:
    """Records commands and answers like the NAC's shell would. log: the
    service's log, as it is when the install reads it."""

    def __init__(self, running: bool = True, log: str = "", copy: bool = False):
        self.commands: list[str] = []
        self.running, self.log, self.copy = running, log, copy

    def run(self, command, timeout=10.0):
        self.commands.append(command)
        out = ""
        status = "AS_INSTALLED\nAS_RUNNING=42\nAS_LISTENING\n" + ("AS_COPY\n" if self.copy else "")
        if "setsid sh" in command:
            out = status if self.running else "AS_STOPPED\n"
        elif command.startswith("cat ") and asv.LOG in command:
            out = self.log
        elif "AS_INSTALLED" in command:
            out = status
        elif "mkdir -p" in command and "echo ok" in command:
            out = "ok\n"
        elif "AS_REMOVED" in command:
            out = "AS_STOPPED_PID=42\nAS_REMOVED\n"
        return CommandResult(command=command, stdout=out, exit_code=0)


class Uploader:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def upload(self, path, data):
        self.files[path] = data
        return True


def _install(monkeypatch, runner, **kwargs):
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.actions import appserver as action_module
    from nac_manager.actions.registry import get_action_class
    monkeypatch.setattr(rf, "copy", lambda r, path, data, mode="644", uploader=None, binary=False:
                        (uploader.upload(path + ".tmp", data), rf.CopyResult(path, "ssh", True))[1])
    monkeypatch.setattr(rf, "read", lambda path: b"\x7fELF" if "/bin/" in path else b"#!/bin/sh\n")
    monkeypatch.setattr(action_module, "FIRST_CHECK_WAIT", 0.5)
    monkeypatch.setattr(asv, "fetch_app", lambda host: pytest.fail("the PC must not fetch the app"))
    action = get_action_class("appserver_install")(runner)
    action.uploader = Uploader()
    journal = JournalEntry(action_name="appserver_install")
    return action, action.apply(journal, **kwargs)


def test_install_copies_the_programs_and_reports_the_first_check(monkeypatch):
    runner = Runner(log="[46.2] nac-appserver x on 127.0.0.1:18300, www /Data/mnt-wt/custom/www\n"
                        "[47.0] start page: loader, bridge 192.168.100.15:80: downloaded app abc (218361 bytes)\n",
                    copy=True)
    action, journal = _install(monkeypatch, runner)
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert list(action.uploader.files) == [asv.BIN + ".tmp", asv.URLPSA_BIN + ".tmp", asv.START + ".tmp",
                                           asv.PAGE + ".tmp", asv.PAGE_LOADER + ".tmp"]
    assert action.uploader.files[asv.PAGE + ".tmp"] == rf.read(asv.PAGE)
    assert action.uploader.files[asv.PAGE_LOADER + ".tmp"] == rf.read(asv.PAGE_LOADER)
    assert journal.after_state["first check"].startswith("start page: loader, bridge 192.168.100.15")
    assert journal.after_state["app copy"] == "present"


def test_install_before_the_start_page_names_a_bridge(monkeypatch):
    runner = Runner(log="[46.2] nac-appserver x on 127.0.0.1:18300\n"
                        "[46.3] start page: factory (file:///usr/share/brw/local/index.html), no bridge to follow\n")
    _, journal = _install(monkeypatch, runner)
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert "no bridge to follow" in journal.after_state["first check"]
    assert journal.after_state["app copy"].startswith("none yet")


def test_install_without_a_first_check_and_a_failed_start(monkeypatch):
    _, journal = _install(monkeypatch, Runner(log="[46.2] nac-appserver x on 127.0.0.1:18300\n"))
    assert journal.status == ActionStatus.VERIFIED and "no result within" in journal.after_state["first check"]
    _, journal = _install(monkeypatch, Runner(running=False))
    assert journal.status == ActionStatus.FAILED and "didn't start" in journal.error


def test_tasks_are_wired():
    import nac_manager.app  # noqa: F401
    from nac_manager.tasks import coerce_values, get_task

    install = get_task("appserver_install")
    assert install.category == "Custom" and [s.action_id for s in install.steps] == ["appserver_install"]
    assert install.params == [] and install.load_values is None  # nothing about the bridge to enter
    values, errors = coerce_values(install, {})
    plan = install.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any("start page" in c for c in plan.nac_commands)
    remove = get_task("appserver_remove")
    assert remove.steps[0].action_id == "appserver_remove"
    values, _ = coerce_values(remove, {})
    plan = remove.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any(asv.WWW in c and asv.URLPSA_BIN in c for c in plan.nac_commands)