"""Temporary NAC diagnostic service and its WebSocket client."""

from __future__ import annotations

import hashlib
import json
import queue
import re
import socket
import subprocess
import threading
from collections.abc import Callable

from nac_manager.appserver import BIN
from nac_manager.bridge import BridgeError, WebSocket
from nac_manager.nac_ssh import NacSsh
from nac_manager.remote_files import local_path
from nac_manager.shell.quoting import shell_quote

REMOTE_PORT = 18301
READY = b"NAC_ELM327_READY"
REQUEST_TIMEOUT = 125


def exchange(ws: WebSocket, command: str, on_progress: Callable[[str], None]) -> str | dict:
    ws.send_text(command)
    while True:
        reply = ws.recv()
        if reply is None:
            raise BridgeError("The NAC diagnostic socket closed")
        if not reply.startswith("{"):
            return reply
        message = json.loads(reply)
        if not isinstance(message, dict) or message.get("type") not in {"event", "result"}:
            raise BridgeError("Unexpected reply from the NAC diagnostic socket")
        if message["type"] == "result":
            return message
        on_progress(str(message.get("state", "working")))


def _start_command(folder: str) -> str:
    directory = shell_quote(folder)
    return f"""d={directory}
pid=
cleanup() {{
    if [ -n "$pid" ]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; fi
    rm -f "$d/server" "$d/pid" "$d/log"
    rmdir "$d" 2>/dev/null
}}
trap cleanup 0
trap 'exit 0' HUP INT TERM
"$d/server" -l 127.0.0.1 -P {REMOTE_PORT} -p "$d/pid" -w "$d" -u /bin/false \
    -n -i 0 -s '' -E bench </dev/null >"$d/log" 2>&1 &
pid=$!
for attempt in 1 2 3 4 5; do
    if ! kill -0 "$pid" 2>/dev/null; then break; fi
    if [ "$(cat "$d/pid" 2>/dev/null)" = "$pid" ]; then
        echo {READY.decode()}
        read -r hold
        exit 0
    fi
    sleep 1
done
cat "$d/log" >&2
exit 1
"""


def _reserve_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _reap(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


class Elm327Console:
    """One diagnostic socket, with a loopback tunnel and temporary server over SSH."""

    def __init__(self, ssh: NacSsh) -> None:
        self.ssh = ssh
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._socket: WebSocket | None = None

    def _check_opening(self) -> None:
        if self._closed.is_set():
            raise BridgeError("ELM327 session closed")

    def open(self) -> None:
        self._check_opening()
        binary = local_path(BIN).read_bytes()
        checksum = hashlib.sha256(binary).hexdigest()
        folder = self.ssh.run_text("mktemp -d /tmp/nac-elm327.XXXXXX").strip()
        if not re.fullmatch(r"/tmp/nac-elm327\.[A-Za-z0-9]+", folder):
            raise BridgeError("The NAC did not return a temporary directory")
        destination = shell_quote(f"{folder}/server")
        try:
            self._check_opening()
            output = self.ssh.run_text(f"cat > {destination} && chmod 700 {destination} && sha256sum {destination}", binary)
            if output.split()[:1] != [checksum]:
                raise BridgeError("The temporary NAC server did not pass its checksum check")
            port = _reserve_port()
            argv = self.ssh.argv(_start_command(folder))
            argv[-2:-2] = ["-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{port}:127.0.0.1:{REMOTE_PORT}"]
            with self._lock:
                self._check_opening()
                proc = self._proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                     stderr=subprocess.PIPE,
                                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            assert proc.stdout is not None
            lines: queue.Queue[bytes] = queue.Queue(1)

            def read_ready() -> None:
                try:
                    lines.put(proc.stdout.readline().strip())
                except (OSError, ValueError):
                    lines.put(b"")

            threading.Thread(target=read_ready, daemon=True).start()
            for _ in range(60):
                self._check_opening()
                try:
                    marker = lines.get(timeout=0.2)
                    break
                except queue.Empty:
                    continue
            else:
                raise BridgeError("The temporary NAC diagnostic server did not start in time")
            if marker != READY:
                error = ""
                try:
                    proc.wait(timeout=1)
                    if proc.stderr:
                        error = proc.stderr.read().decode(errors="replace").strip()
                except (subprocess.TimeoutExpired, OSError, ValueError):
                    pass
                raise BridgeError(error or "The temporary NAC diagnostic server did not start")
            ws = WebSocket("127.0.0.1", "/elm327", port, timeout=5, origin="null")
            ws.sock.settimeout(REQUEST_TIMEOUT)
            with self._lock:
                if self._closed.is_set():
                    ws.sock.close()
                    self._check_opening()
                self._socket = ws
        except Exception:
            self.close()
            d = shell_quote(folder)
            try:
                self.ssh.run(f'd={d}; rm -f "$d/server" "$d/pid" "$d/log"; rmdir "$d" 2>/dev/null; true')
            except (OSError, RuntimeError):
                pass  # The remote launcher also removes its directory on exit.
            raise

    def request(self, command: str, on_progress: Callable[[str], None]) -> str | dict:
        with self._lock:
            ws = self._socket
        if ws is None:
            raise BridgeError("Open the ELM327 session first")
        return exchange(ws, command, on_progress)

    def close(self) -> None:
        """Close the tunnel promptly, including while a command is waiting."""
        with self._lock:
            self._closed.set()
            ws, self._socket = self._socket, None
            proc, self._proc = self._proc, None
        if ws:
            try:
                ws.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            ws.sock.close()
        if proc:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            threading.Thread(target=_reap, args=(proc,), daemon=True).start()
