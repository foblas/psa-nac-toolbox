"""Telecode with PyPSADiag through the NAC's Bluetooth ELM327.

Starts a temporary nac-appserver on the NAC that speaks the bridge's diagnostic protocol at
ws://<NAC>:<port>/ws over the paired ELM327 (nac/apps/appserver/src/elm327_psa.h), and opens that
port in the NAC's firewall while it runs. In PyPSADiag choose Websocket and enter
<NAC address>:<port>, e.g. 192.168.100.29:18302. Ctrl+C stops the service, closes the port and
removes the temporary files.

The service keeps the adapter connected and repairs the link itself (Bluetooth off, missing
pairing or endpoint, a stuck Bluetooth service, a pairing replaced by a PC); its log shows each
step. It remembers the adapter on the NAC (/Data/mnt-wt/custom/etc/elm327.conf), so --adapter
is needed only the first time if the NAC has several candidates. Keep the adapter free: a PC or
phone holding its link blocks the NAC.

    python tools/elm327_pypsadiag.py [--host 192.168.100.29] [--port 18302] [--adapter MAC]
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager" / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nac"))

from nac_manager.appserver import BIN  # noqa: E402
from nac_manager.nac_ssh import DEFAULT_HOST, DEFAULT_PORT, NacSsh, SshError  # noqa: E402
from nac_manager.remote_files import local_path  # noqa: E402
from nac_manager.shell.quoting import shell_quote  # noqa: E402

READY = "NAC_PYPSADIAG_READY"
# The service's own loopback listener; 18300 is the app service, 18301 the F12 session.
LOOPBACK_PORT = 18304
MAC = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")


def start_command(folder: str, port: int, adapter: str) -> str:
    d = shell_quote(folder)
    return f"""d={d}
P={port}
pid=
tailer=
open_port() {{
    iptables -C INPUT -p tcp --dport $P -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport $P -j ACCEPT
    iptables -C OUTPUT -p tcp --sport $P -j ACCEPT 2>/dev/null || iptables -I OUTPUT 1 -p tcp --sport $P -j ACCEPT
}}
close_port() {{
    while iptables -C INPUT -p tcp --dport $P -j ACCEPT 2>/dev/null; do iptables -D INPUT -p tcp --dport $P -j ACCEPT; done
    while iptables -C OUTPUT -p tcp --sport $P -j ACCEPT 2>/dev/null; do iptables -D OUTPUT -p tcp --sport $P -j ACCEPT; done
}}
cleanup() {{
    if [ -n "$pid" ]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; fi
    if [ -n "$tailer" ]; then kill "$tailer" 2>/dev/null; fi
    close_port
    rm -f "$d/server" "$d/pid" "$d/log"
    rmdir "$d" 2>/dev/null
}}
trap cleanup 0
trap 'exit 0' HUP INT TERM
"$d/server" -l 127.0.0.1 -P {LOOPBACK_PORT} -p "$d/pid" -w "$d" -u /bin/false \\
    -n -i 0 -s '' -E {shell_quote(adapter)} -D $P -v </dev/null >"$d/log" 2>&1 &
pid=$!
for attempt in 1 2 3 4 5; do
    if ! kill -0 "$pid" 2>/dev/null; then break; fi
    if [ "$(cat "$d/pid" 2>/dev/null)" = "$pid" ]; then
        open_port
        echo {READY}
        tail -f "$d/log" &
        tailer=$!
        read -r hold
        exit 0
    fi
    sleep 1
done
cat "$d/log" >&2
exit 1
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=DEFAULT_HOST, help="the NAC's address (default %(default)s)")
    parser.add_argument("--ssh-port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--port", type=int, default=18302, help="the port PyPSADiag connects to")
    parser.add_argument("--adapter", default="auto", help="the ELM327's Bluetooth address (default: first paired)")
    args = parser.parse_args()
    if args.adapter != "auto" and not MAC.fullmatch(args.adapter):
        parser.error("--adapter takes a Bluetooth address like 00:1D:A5:06:58:A8")
    if not 1024 <= args.port <= 65535 or args.port in (18300, 18301, LOOPBACK_PORT):
        parser.error("--port must be 1024..65535 and not one of the NAC services' own ports")

    ssh = NacSsh(args.host, args.ssh_port)
    binary = local_path(BIN).read_bytes()
    try:
        folder = ssh.run_text("mktemp -d /tmp/nac-pypsadiag.XXXXXX").strip()
        if not re.fullmatch(r"/tmp/nac-pypsadiag\.[A-Za-z0-9]+", folder):
            print("The NAC did not return a temporary directory", file=sys.stderr)
            return 1
        server = shell_quote(f"{folder}/server")
        output = ssh.run_text(f"cat > {server} && chmod 700 {server} && sha256sum {server}", binary)
    except SshError as error:
        print(error, file=sys.stderr)
        return 1
    if output.split()[:1] != [hashlib.sha256(binary).hexdigest()]:
        print("The service copied to the NAC did not pass its checksum check", file=sys.stderr)
        return 1

    proc = subprocess.Popen(ssh.argv(start_command(folder, args.port, args.adapter)), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line == READY:
                print(f"Ready. In PyPSADiag choose Websocket and enter {args.host}:{args.port}. Ctrl+C stops.",
                      flush=True)
            else:
                print(line, flush=True)
    except KeyboardInterrupt:
        print("Stopping: closing the port and removing the service from the NAC...", flush=True)
    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    return 0 if proc.returncode in (0, None, -2, 130, 255) else proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
