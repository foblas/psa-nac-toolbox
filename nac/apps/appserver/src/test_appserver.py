"""Tests for nac-appserver, run on the build machine by `make test` against the
native build (out/appserver-host): the WebSocket handshake, the bootloader and
bundle transfers with the bridge's rules (chunks-v1, resume by bundleId), the
api=1 placeholder answer and the Origin check.

    python3 test_appserver.py OUT_DIR
"""

import base64
import hashlib
import io
import json
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
SERVER = os.path.join(OUT, "appserver-host")
# share/appserver/settings as installed (the build machine gets only the sources)
DESCRIPTION = """title=App service
file=etc/appserver.conf
apply=live
PHONE  bool  -      0        "Open this page from a phone on the bridge's Wi-Fi (http://<bridge>/nac)"
"""
failures = []


def check(cond, what):
    if not cond:
        failures.append(what)
        print("FAIL:", what)


class Ws:
    """A minimal client: handshake, masked sends, messages and the close code."""

    def __init__(self, port, path="/", origin="null", key=None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.key = key or base64.b64encode(os.urandom(16)).decode()
        head = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        head += f"Sec-WebSocket-Key: {self.key}\r\nSec-WebSocket-Version: 13\r\n"
        if origin is not None:
            head += f"Origin: {origin}\r\n"
        self.sock.sendall((head + "\r\n").encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            data += chunk
        status, _, self.buf = data.partition(b"\r\n\r\n")
        self.status = status.split(b"\r\n")[0].decode()
        self.headers = {}
        for line in status.split(b"\r\n")[1:]:
            name, _, value = line.decode().partition(":")
            self.headers[name.strip().lower()] = value.strip()
        self.close_code = None

    def read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def send(self, opcode, payload=b""):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        else:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def message(self):
        """The next text message, or None after a close frame (close_code set)."""
        b0, b1 = self.read(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self.read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self.read(8))[0]
        check(not b1 & 0x80, "server frames are not masked")
        check(b0 & 0x80, "server frames are not fragmented")
        payload = self.read(n)
        if b0 & 0x0F == 0x8:
            self.close_code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else None
            self.send(0x8, payload[:2])
            return None
        check(b0 & 0x0F == 0x1, f"text frame, got opcode {b0 & 0x0F}")
        return payload

    def all(self):
        out = []
        while True:
            m = self.message()
            if m is None:
                return out
            out.append(m)

    def close(self):
        self.sock.close()


def accept_of(key):
    return base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()


def bundle_id(data):
    return hashlib.sha256(data).hexdigest()[:32]


def envelope(size, seed=1):
    rnd = random.Random(seed)
    body = "".join(rnd.choice("abcdefghij =;(){}") for _ in range(size))
    return json.dumps({"ok": True, "id": "app-bundle", "type": "js", "content": body}).encode()


def start(www, *extra):
    port = 20000 + os.getpid() % 20000
    if "-u" not in extra:  # no start page: the keeper finds nothing to fetch
        extra = ("-u", os.path.join(www, "no-urlpsa"), "-i", "0", *extra)
    p = subprocess.Popen([SERVER, "-P", str(port), "-w", www, "-p", os.path.join(www, "pid"), *extra],
                         stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return p, port
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


def write(www, name, data):
    with open(os.path.join(www, name), "wb") as f:
        f.write(data)


def test_without_copy(port):
    ws = Ws(port)
    check(ws.status.endswith("101 Switching Protocols"), f"handshake: {ws.status}")
    check(ws.headers.get("sec-websocket-accept") == accept_of(ws.key), "Sec-WebSocket-Accept")
    check(ws.all() == [] and ws.close_code == 1011, f"no copy: startup closes 1011, got {ws.close_code}")
    ws = Ws(port, "/?resource=app-bundle&transfer=chunks-v1")
    check(ws.all() == [] and ws.close_code == 1011, "no copy: bundle closes 1011")


def test_transfers(port, www):
    boot = b"(function (startupSocket) { /* bootloader */ }(this));"
    app = envelope(30000)
    write(www, "bootloader.js", boot)
    check(Ws(port).all() == [], "bootloader alone is not served without the bundle")
    write(www, "app-bundle.json", app)

    ws = Ws(port)
    msgs = ws.all()
    check(msgs == [boot] and ws.close_code == 1000, f"startup socket: {len(msgs)} messages, close {ws.close_code}")

    ws = Ws(port, "/?resource=app-bundle&transfer=chunks-v1")
    msgs = ws.all()
    meta = json.loads(msgs[0])
    check(meta == {"ok": True, "id": "app-bundle", "type": "js", "transfer": "chunks-v1",
                   "totalBytes": len(app), "offset": 0, "bundleId": bundle_id(app)}, f"metadata {meta}")
    check(all(len(m) <= 8192 for m in msgs[1:]), "chunks at most 8192 bytes")
    check(b"".join(msgs[1:]) == app and ws.close_code == 1000, "chunks join to the envelope")

    for offset in (1, 8192, 20000, len(app) - 1):
        ws = Ws(port, f"/?resource=app-bundle&transfer=chunks-v1&offset={offset}&bundleId={bundle_id(app)}")
        msgs = ws.all()
        meta = json.loads(msgs[0])
        check(meta["offset"] == offset and b"".join(msgs[1:]) == app[offset:], f"resume at {offset}")

    for query, why in ((f"offset=100&bundleId={'0' * 32}", "other bundle"),
                       (f"offset={len(app)}&bundleId={bundle_id(app)}", "offset at the end"),
                       (f"offset={len(app) + 5}&bundleId={bundle_id(app)}", "offset past the end")):
        msgs = Ws(port, "/?resource=app-bundle&transfer=chunks-v1&" + query).all()
        check(json.loads(msgs[0])["offset"] == 0 and b"".join(msgs[1:]) == app, f"restart from 0: {why}")

    for query in ("offset=100", "offset=&bundleId=x", "offset=1x&bundleId=x", "offset=-1&bundleId=x"):
        msgs = Ws(port, "/?resource=app-bundle&transfer=chunks-v1&" + query).all()
        check(msgs == [b'{"ok":false,"error":"Invalid app resume request."}'], f"invalid resume {query}: {msgs[:1]}")

    msgs = Ws(port, "/?resource=app-bundle").all()
    check(msgs == [app], "legacy transfer: one message")

    msgs = Ws(port, "/?resource=other").all()
    check(msgs == [b'{"ok":false,"id":null,"error":"Unknown app resource."}'], f"unknown resource {msgs}")

    # A new copy is served at once.
    app2 = envelope(5000, seed=2)
    write(www, "app-bundle.json", app2)
    msgs = Ws(port, "/?resource=app-bundle&transfer=chunks-v1").all()
    check(json.loads(msgs[0])["bundleId"] == bundle_id(app2) and b"".join(msgs[1:]) == app2, "new copy")


def test_api(port):
    ws = Ws(port, "/?api=1")
    ws.send(0x9, b"hi")
    b0, b1 = ws.read(2)
    check(b0 & 0x0F == 0xA and ws.read(b1 & 0x7F) == b"hi", "ping answered with pong")
    ws.send(0x1, json.dumps({"method": "GET", "path": "carstate.json", "data": {}}).encode())
    msgs = ws.all()
    check(msgs == [b'{"ok":false,"error":"bridge-offline"}'] and ws.close_code == 1000, f"api: {msgs}")


def test_refusals(port):
    for origin in ("http://example.com", "file:///x", "file", "nullx", None):
        ws = Ws(port, origin=origin)
        check(ws.status.split()[1] == "403", f"origin {origin}: {ws.status}")
    # a file: page on the NAC (share/appserver/nac-page.html) sends exactly "file://"
    ws = Ws(port, origin="file://")
    check(ws.status.split()[1] == "101", f"origin file://: {ws.status}")
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    check(b" 400 " in s.recv(1024).split(b"\r\n")[0], "plain HTTP refused")
    s.close()
    check(Ws(port, "/other").status.split()[1] == "400", "other paths refused")
    ws = Ws(port, "/ws")  # no bridge known: the diagnostic socket is closed
    check(ws.all() == [] and ws.close_code == 1011, f"/ws without a bridge: {ws.close_code}")
    check(Ws(port, "/?report=1").status.split()[1] == "400", "report=1 refused")


def test_slow_client_does_not_block(port):
    silent = socket.create_connection(("127.0.0.1", port), timeout=5)
    t0 = time.time()
    check(len(Ws(port).all()) == 1, "served next to a silent connection")
    check(time.time() - t0 < 1, "no wait behind a silent connection")
    silent.close()


def test_hashes(port, www):
    """SHA-256 padding edges, through the bundle ID."""
    for size in (0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 128, 1000):
        data = os.urandom(size) if size else b""
        write(www, "app-bundle.json", data or b"x")
        data = data or b"x"
        meta = json.loads(Ws(port, "/?resource=app-bundle&transfer=chunks-v1").all()[0])
        check(meta["bundleId"] == bundle_id(data), f"sha256 of {len(data)} bytes")
    for key in ("dGhlIHNhbXBsZSBub25jZQ==", "x", "a" * 24, "0123456789abcdef0123456789abcdef0123456789"):
        ws = Ws(port, key=key)
        check(ws.headers.get("sec-websocket-accept") == accept_of(key), f"sha1/base64 for key {key!r}")
        ws.close()


def main():
    with tempfile.TemporaryDirectory() as www:
        p, port = start(www)
        try:
            test_without_copy(port)
            test_transfers(port, www)
            test_api(port)
            test_refusals(port)
            test_slow_client_does_not_block(port)
            test_hashes(port, www)
        finally:
            p.terminate()
            p.wait(5)
        check(not os.path.exists(os.path.join(www, "pid")), "pidfile removed on exit")
    with tempfile.TemporaryDirectory() as www:
        p, port = start(www, "-o")
        try:
            check(Ws(port, origin="http://example.com").status.split()[1] == "101", "-o accepts any origin")
        finally:
            p.terminate()
            p.wait(5)


# --- step 2: the service keeps its copy from the bridge on the start page -------

class FakeBridge:
    """The bridge's two app resources: the startup socket and chunks-v1."""

    def __init__(self, boot, bundle, port=0):
        self.boot, self.bundle = boot, bundle
        self.meta_override = {}
        self.cut = None  # stop sending after this many bytes of the bundle
        self.requests = []
        self.user_agents = []
        self.api_requests = []
        # as the bridge writes it (CarStateJson): values above 2^53 as decimal strings
        self.carstate = {"Trip1Speed": 42, "Speed": 9999, "AlertHistory1": str(2 ** 60)}
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    @staticmethod
    def frame(opcode, payload):
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        return head + payload

    @staticmethod
    def recv_frame(c, pending=b""):
        """(opcode, payload) of one client frame (masked)."""
        buf = bytearray(pending)

        def need(n):
            while len(buf) < n:
                chunk = c.recv(65536)
                if not chunk:
                    raise EOFError
                buf.extend(chunk)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        b0, b1 = need(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", need(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", need(8))[0]
        mask = need(4) if b1 & 0x80 else b"\0\0\0\0"
        data = need(n)
        return b0 & 0x0F, bytes(x ^ mask[i % 4] for i, x in enumerate(data))

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            try:
                req = b""
                while b"\r\n\r\n" not in req:
                    req += c.recv(4096)
                req, _, rest = req.partition(b"\r\n\r\n")
                path = req.split(b" ")[1].decode()
                self.requests.append(path)
                self.user_agents += [line.split(b":", 1)[1].strip().decode() for line in req.split(b"\r\n")
                                     if line.lower().startswith(b"user-agent:")]
                key = [line.split(b":", 1)[1].strip() for line in req.split(b"\r\n")
                       if line.lower().startswith(b"sec-websocket-key")][0]
                c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          b"Sec-WebSocket-Accept: " + base64.b64encode(hashlib.sha1(
                              key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()) + b"\r\n\r\n")
                if path.startswith("/?api=1"):
                    op, request = self.recv_frame(c, rest)
                    self.api_requests.append(request)
                    if b'"carstate.json"' in request:
                        reply = {"ok": True, "data": self.carstate}
                    else:
                        reply = {"ok": True, "data": {"echo": json.loads(request)}}
                    c.sendall(self.frame(1, json.dumps(reply, separators=(",", ":")).encode()))  # compact, like cJSON
                elif path.startswith("/ws"):
                    pending = rest
                    while True:  # echo until the client closes
                        op, msg = self.recv_frame(c, pending)
                        pending = b""
                        if op == 8:
                            c.sendall(self.frame(8, msg[:2]))
                            break
                        c.sendall(self.frame(op, b"echo:" + msg))
                    continue
                elif path == "/":
                    c.sendall(self.frame(1, self.boot))
                else:
                    # resume like the bridge: only for the same bundle and an offset inside it
                    query = dict(kv.split("=", 1) for kv in path.split("?", 1)[1].split("&") if "=" in kv)
                    offset = int(query.get("offset", "0") or 0)
                    if query.get("bundleId") != bundle_id(self.bundle) or not 0 < offset < len(self.bundle):
                        offset = 0
                    meta = {"ok": True, "id": "app-bundle", "type": "js", "transfer": "chunks-v1",
                            "totalBytes": len(self.bundle), "offset": offset, "bundleId": bundle_id(self.bundle)}
                    meta.update(self.meta_override)
                    c.sendall(self.frame(1, json.dumps(meta).encode()))
                    data = self.bundle[offset:]
                    if self.cut is not None:
                        data = data[:self.cut]
                    for i in range(0, len(data), 8192):
                        c.sendall(self.frame(1, data[i:i + 8192]))
                c.sendall(self.frame(8, struct.pack(">H", 1000)))
                time.sleep(0.05)
            except (OSError, EOFError, ValueError, IndexError):
                pass  # a client that went away early
            finally:
                c.close()

    def close(self):
        self.srv.close()


def start_page(www, text):
    """A stand-in for nac-urlpsa printing text."""
    with open(os.path.join(www, "urlpsa.out"), "w") as f:
        f.write(text)
    script = os.path.join(www, "fake-urlpsa")
    with open(script, "w") as f:
        f.write(f"#!/bin/sh\ncat '{os.path.join(www, 'urlpsa.out')}'\n")
    os.chmod(script, 0o755)
    return script


def loader_page(port):
    return f"URLPSA_KIND=loader\nURLPSA_HOST=127.0.0.1\nURLPSA_PORT={port}\nURLPSA_URL=data:text/html,x\n"


def check_once(www, script, *extra):
    p = subprocess.run([SERVER, "-c", "-w", www, "-u", script, *extra], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout.strip()


def files(www):
    out = {}
    for name in ("bootloader.js", "app-bundle.json"):
        path = os.path.join(www, name)
        out[name] = open(path, "rb").read() if os.path.exists(path) else None
    return out


def test_keeping_the_copy():
    boot, app = b"(function (s) { /* bootloader */ }(this));", envelope(40000, seed=3)
    bridge = FakeBridge(boot, app)
    try:
        with tempfile.TemporaryDirectory() as www:
            factory = start_page(www, "URLPSA_KIND=factory\nURLPSA_URL=file:///usr/share/brw/local/index.html\n")
            rc, out = check_once(www, factory)
            check(rc == 0 and "no bridge to follow" in out and files(www)["app-bundle.json"] is None,
                  f"factory page: nothing fetched ({rc} {out})")
            check(bridge.requests == [], "factory page: the bridge isn't contacted")

            page = start_page(www, loader_page(bridge.port))
            rc, out = check_once(www, page, "-n")
            check(rc == 0 and "not downloading (-n)" in out and files(www)["app-bundle.json"] is None,
                  f"-n: the bridge is named but nothing is fetched ({rc} {out})")
            check(bridge.requests == [], "-n: the bridge isn't contacted for the app")

            rc, out = check_once(www, page)
            check(rc == 0 and "downloaded app " + bundle_id(app) in out, f"loader page: download ({rc} {out})")
            check(files(www) == {"bootloader.js": boot, "app-bundle.json": app}, "downloaded files")
            check(not [n for n in os.listdir(www) if n.endswith(".new")], "no temporary files left")

            bridge.requests.clear()
            rc, out = check_once(www, page)
            check(rc == 0 and "up to date" in out, f"same app again: {out}")
            check(bridge.requests == ["/?resource=app-bundle&transfer=chunks-v1"],
                  f"same app: only the metadata is read, {bridge.requests}")

            # a new app on the bridge replaces the copy
            app2 = envelope(9000, seed=4)
            bridge.bundle = app2
            rc, out = check_once(www, page)
            check(rc == 0 and files(www)["app-bundle.json"] == app2, f"new app: {out}")

            # broken transfers leave the copy alone
            for override, cut, what in (({"bundleId": "0" * 32}, None, "bundle ID"),
                                        ({}, 5000, "got 5000 bytes"),
                                        ({"totalBytes": len(app2) - 10}, None, "")):
                bridge.bundle, bridge.meta_override, bridge.cut = envelope(7000, seed=5), override, cut
                rc, out = check_once(www, page)
                check(rc == 1 and what in out and files(www)["app-bundle.json"] == app2,
                      f"broken transfer ({what or 'too long'}) keeps the copy: {rc} {out}")
            bridge.meta_override, bridge.cut, bridge.bundle = {}, None, app2

            rc, out = check_once(www, start_page(www, "URLPSA_ERROR=pclInitLibrary failed: -36\n"))
            check(rc == 1 and "start page not read" in out and "-36" in out, f"urlpsa error: {out}")
            rc, out = check_once(www, os.path.join(www, "missing-urlpsa"))
            check(rc == 1 and "start page not read" in out, f"no nac-urlpsa: {out}")
            rc, out = check_once(www, page, "-B", f"10.255.255.1:{bridge.port}")
            check(rc == 1 and "download failed" in out, f"-B overrides the start page: {out}")
            rc, out = check_once(www, start_page(www, "URLPSA_KIND=loader\nURLPSA_HOST=127.0.0.1\n"
                                                      "URLPSA_PORT=1\nURLPSA_URL=x\n"))
            check(rc == 1 and "can't connect" in out, f"unreachable bridge: {out}")
            check(files(www)["app-bundle.json"] == app2, "failed checks keep the copy")

        # the running service: no copy at first, the start page changes, a refresh fetches
        with tempfile.TemporaryDirectory() as www:
            page = start_page(www, "URLPSA_KIND=factory\nURLPSA_URL=file:///x\n")
            p, port = start(www, "-u", page, "-i", "0")
            try:
                time.sleep(0.5)
                check(Ws(port).all() == [], "service: no copy while the start page is the factory page")
                start_page(www, loader_page(bridge.port))
                check(Ws(port, "/?refresh=1").all() == [b'{"ok":true}'], "refresh answer")
                got = []
                for _ in range(50):
                    time.sleep(0.1)
                    got = Ws(port).all()
                    if got:
                        break
                check(got == [boot], f"service: the copy appears after a refresh ({got[:1]})")
                bridge.bundle = app
                p.send_signal(signal.SIGUSR1)
                for _ in range(50):
                    time.sleep(0.1)
                    if files(www)["app-bundle.json"] == app:
                        break
                check(files(www)["app-bundle.json"] == app, "SIGUSR1 checks again")
            finally:
                p.terminate()
                p.wait(5)

        # a failed check (at boot: no Wi-Fi yet) is retried after 15 s, without a refresh
        with tempfile.TemporaryDirectory() as www:
            page = start_page(www, "URLPSA_KIND=loader\nURLPSA_HOST=127.0.0.1\nURLPSA_PORT=1\nURLPSA_URL=x\n")
            p, port = start(www, "-u", page, "-i", "0")
            try:
                time.sleep(1)
                check(files(www)["app-bundle.json"] is None, "retry: the first check failed")
                start_page(www, loader_page(bridge.port))
                for _ in range(200):
                    time.sleep(0.1)
                    if files(www)["app-bundle.json"] is not None:
                        break
                check(files(www)["app-bundle.json"] == bridge.bundle, "retry: fetched within 20 s")
            finally:
                p.terminate()
                p.wait(5)
    finally:
        bridge.close()


def parts(www):
    return sorted(n for n in os.listdir(www) if n.endswith(".part"))


def test_resume():
    """A broken download is kept and continued; a changed app starts over."""
    app_a, app_b = envelope(40000, seed=11), envelope(30000, seed=12)
    bridge = FakeBridge(b"boot", app_a)
    try:
        with tempfile.TemporaryDirectory() as www:
            page = start_page(www, loader_page(bridge.port))
            bridge.cut = 20000  # three complete messages: 8192 + 8192 + 3616
            rc, out = check_once(www, page)
            check(rc == 1 and parts(www) == [f"app-bundle.{bundle_id(app_a)}.part"],
                  f"broken download kept: {rc} {out} {parts(www)}")
            check(files(www)["app-bundle.json"] is None, "a part isn't served")
            check(open(os.path.join(www, parts(www)[0]), "rb").read() == app_a[:20000], "the part's bytes")

            bridge.cut, bridge.requests[:] = None, []
            rc, out = check_once(www, page)
            check(rc == 0 and "continued at 20000" in out, f"continued: {out}")
            check(any(f"offset=20000&bundleId={bundle_id(app_a)}" in r for r in bridge.requests),
                  f"resume request: {bridge.requests}")
            check(files(www)["app-bundle.json"] == app_a and parts(www) == [], "complete app, part gone")

            # broken again, then the bridge gets another app: start over from 0
            bridge.bundle, bridge.cut = app_b, 10000
            rc, out = check_once(www, page)
            check(rc == 1 and parts(www) == [f"app-bundle.{bundle_id(app_b)}.part"], f"part of B: {parts(www)}")
            bridge.bundle, bridge.cut = envelope(25000, seed=13), None
            rc, out = check_once(www, page)
            check(rc == 0 and "continued" not in out and parts(www) == [] and
                  files(www)["app-bundle.json"] == bridge.bundle, f"changed app starts over: {out}")
    finally:
        bridge.close()


# --- step 3: API calls and the diagnostic socket go through to the bridge --------

def test_bridge_down_is_remembered():
    # a failed connect is remembered for a few seconds: calls are bridge-offline at once, and a
    # bridge that comes back is asked again only after that
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    bport = free.getsockname()[1]
    free.close()
    with tempfile.TemporaryDirectory() as www:
        p, port = start(www, "-u", start_page(www, loader_page(bport)), "-i", "0")
        bridge = None
        try:
            time.sleep(0.3)
            check(api(port, "time") == {"ok": False, "error": "bridge-offline"}, "nothing listens: bridge-offline")
            bridge = FakeBridge(b"boot", envelope(100), port=bport)
            t0 = time.time()
            check(api(port, "time") == {"ok": False, "error": "bridge-offline"}, "right after: still bridge-offline")
            check(time.time() - t0 < 1.0 and bridge.api_requests == [], "remembered: answered at once, the bridge not asked")
            time.sleep(4.2)
            reply = api(port, "time")
            check(reply and reply.get("ok") and len(bridge.api_requests) == 1, f"after the pause: asked again, {reply}")
            check(api(port, "time").get("ok"), "and it stays reachable")
        finally:
            p.terminate()
            p.wait(5)
            if bridge:
                bridge.close()


def test_refresh_wait():
    # /?refresh=1&wait=1 answers after the check it asked for, so a reload right after it gets
    # the bridge's newest app; plain /?refresh=1 answers at once
    boot, app = b"(function (s) { /* bootloader */ }(this));", envelope(3000, seed=7)
    bridge = FakeBridge(boot, app)
    try:
        with tempfile.TemporaryDirectory() as www:
            p, port = start(www, "-u", start_page(www, loader_page(bridge.port)), "-i", "0")
            try:
                check(wait_for(lambda: files(www)["app-bundle.json"] == app), "first copy downloaded")
                # the browser loads the app: that bundle is the one served
                Ws(port, "/?resource=app-bundle&transfer=chunks-v1").all()
                msgs = Ws(port, "/?refresh=1&wait=1").all()
                reply = json.loads(msgs[0]) if msgs else {}
                check(reply.get("copy") == bundle_id(app) and reply.get("served") == bundle_id(app),
                      f"nothing new: copy and served are the same, {reply}")
                newer = envelope(3000, seed=8)
                bridge.bundle = newer
                msgs = Ws(port, "/?refresh=1&wait=1").all()
                reply = json.loads(msgs[0]) if msgs else {}
                check(reply.get("ok") is True and "downloaded app " + bundle_id(newer) in reply.get("result", ""),
                      f"wait=1: answered with the check's result: {reply}")
                check(files(www)["app-bundle.json"] == newer, "wait=1: the new copy is in place when it answers")
                check(reply.get("copy") == bundle_id(newer) and reply.get("served") == bundle_id(app),
                      f"a newer copy than the running app: copy differs from served, {reply}")
                t0 = time.time()
                msgs = Ws(port, "/?status=1").all()
                status = json.loads(msgs[0]) if msgs else {}
                check(status == {"ok": True, "copy": bundle_id(newer), "served": bundle_id(app)} and time.time() - t0 < 1.0,
                      f"status=1: the same IDs at once, no check: {status}")
                msgs = Ws(port, "/?refresh=1&wait=1").all()
                reply = json.loads(msgs[0]) if msgs else {}
                check("up to date" in reply.get("result", ""), f"wait=1 again: up to date, {reply}")
                t0 = time.time()
                msgs = Ws(port, "/?refresh=1").all()
                check(msgs and json.loads(msgs[0]) == {"ok": True} and time.time() - t0 < 1.0,
                      "plain refresh=1 answers at once")
            finally:
                p.terminate()
                p.wait(5)
    finally:
        bridge.close()


def test_relay():
    bridge = FakeBridge(b"boot", envelope(100))
    try:
        with tempfile.TemporaryDirectory() as www:
            p, port = start(www, "-u", os.path.join(www, "none"), "-i", "0", "-B", f"127.0.0.1:{bridge.port}")
            try:
                for _ in range(50):  # the first check records the bridge
                    time.sleep(0.1)
                    if os.path.exists(os.path.join(www, "app-bundle.json")):
                        break
                request = {"method": "GET", "path": "time", "data": None}
                ws = Ws(port, "/?api=1")
                ws.send(0x1, json.dumps(request).encode())
                msgs = ws.all()
                check(len(msgs) == 1 and json.loads(msgs[0]) == {"ok": True, "data": {"echo": request}}
                      and ws.close_code == 1000, f"api relayed: {msgs} {ws.close_code}")
                check("/?api=1" in bridge.requests, "the bridge got the API call")

                ws = Ws(port, "/ws?x=1")
                ws.send(0x1, b"DIAG 1")
                check(ws.message() == b"echo:DIAG 1", "/ws: first message")
                ws.send(0x1, b"second")
                check(ws.message() == b"echo:second", "/ws: second message")
                ws.send(0x8, struct.pack(">H", 1000))
                b0, b1 = ws.read(2)
                check(b0 & 0x0F == 0x8, "/ws: the close is answered")
                check("/ws?x=1" in bridge.requests, "the bridge got /ws with its query")
            finally:
                p.terminate()
                p.wait(5)

            # a bridge that doesn't answer: bridge-offline at once, /ws closed with 1011
            p, port = start(www, "-u", os.path.join(www, "none"), "-i", "0", "-B", "127.0.0.1:1")
            try:
                time.sleep(0.5)
                t0 = time.time()
                ws = Ws(port, "/?api=1")
                ws.send(0x1, b'{"method":"GET","path":"time","data":null}')
                msgs = ws.all()
                check(msgs == [b'{"ok":false,"error":"bridge-offline"}'] and time.time() - t0 < 3,
                      f"unreachable bridge: {msgs} after {time.time() - t0:.1f} s")
                ws = Ws(port, "/ws")
                check(ws.all() == [] and ws.close_code == 1011, f"unreachable bridge: /ws closes {ws.close_code}")
            finally:
                p.terminate()
                p.wait(5)
    finally:
        bridge.close()


def test_large_relay():
    """A message over 64 KiB through /ws (64-bit lengths both ways)."""
    bridge = FakeBridge(b"boot", envelope(100))
    try:
        with tempfile.TemporaryDirectory() as www:
            p, port = start(www, "-u", os.path.join(www, "none"), "-i", "0", "-B", f"127.0.0.1:{bridge.port}")
            try:
                time.sleep(0.5)
                ws = Ws(port, "/ws")
                big = bytes(random.Random(7).getrandbits(8) for _ in range(70000))
                mask = os.urandom(4)
                ws.sock.sendall(bytes([0x82, 0x80 | 127]) + struct.pack(">Q", len(big)) + mask +
                                bytes(b ^ mask[i % 4] for i, b in enumerate(big)))
                b0, b1 = ws.read(2)
                n = b1 & 0x7F
                n = struct.unpack(">Q", ws.read(8))[0] if n == 127 else \
                    struct.unpack(">H", ws.read(2))[0] if n == 126 else n
                check(b0 == 0x82 and ws.read(n) == b"echo:" + big, "70 KB binary message relayed both ways")
            finally:
                p.terminate()
                p.wait(5)
    finally:
        bridge.close()


# --- step 4: car data from the NAC's own CAN frames (vuc_spy) --------------------

def spy_copy(can_id, data, kind=0x03, from_vuc=1, channel=0x02):
    """One vuc_spy copy, as the driver writes it: an 8-byte header, then the link
    frame aa aa <seq> <len> <channel> <message> <checksum>."""
    if kind in (0x03, 0x04):
        message = bytes([kind]) + (1234).to_bytes(4, "big") + can_id.to_bytes(2, "big") + bytes([len(data)]) + data
    elif kind == 0x01:
        message = bytes([kind]) + can_id.to_bytes(2, "big") + bytes([len(data)]) + data
    else:
        message = bytes([kind]) + data  # a status message
    payload = bytes([channel]) + message
    link = b"\xaa\xaa\x11" + bytes([len(payload)]) + payload + b"\x00"
    return bytes([from_vuc, 1, 0, 0]) + (5000).to_bytes(4, "little") + link


def api(port, path, data=None, method="GET", raw=None):
    ws = Ws(port, "/?api=1")
    ws.send(0x1, raw if raw is not None else json.dumps({"method": method, "path": path, "data": data}).encode())
    msgs = ws.all()
    return json.loads(msgs[0]) if msgs else None


def wait_for(cond, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def test_car_data():
    bridge = FakeBridge(b"boot", envelope(100))
    try:
        with tempfile.TemporaryDirectory() as www:
            fifo = os.path.join(www, "spy")
            sock = os.path.join(www, "spy.sock")
            os.mkfifo(fifo)
            page = start_page(www, "URLPSA_KIND=loader\nURLPSA_HOST=127.0.0.1\nURLPSA_PORT=1\nURLPSA_URL=x\n")
            p, port = start(www, "-u", page, "-i", "0", "-s", fifo, "-S", sock)
            try:
                check(wait_for(lambda: os.path.exists(sock)), "spy socket created")
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                listener.connect(sock)
                listener.settimeout(5)
                time.sleep(0.2)

                # nothing received yet, bridge unreachable: nothing to say
                check(api(port, "carstate.json") == {"ok": False, "error": "bridge-offline"}, "no data yet")

                frames = [
                    spy_copy(0x0B6, bytes([0x0C, 0x80, 0x1F, 0x40, 0, 0, 0, 0xD0])),        # 3200 rpm, 80.00 km/h
                    spy_copy(0x0F6, bytes([0x08, 0x50, 0x01, 0x02, 0x03, 0x60, 0x60, 0x00])),  # key on, coolant, odometer
                    spy_copy(0x161, bytes([0, 0, 0x55, 33, 0x64, 0, 0x40]), kind=0x01),     # fuel 33 %
                    spy_copy(0x0E6, bytes(8), kind=0x06),                                  # a status message: ignored
                    spy_copy(0x0B6, bytes(8), from_vuc=0),                                 # to the VUC: ignored
                ]
                with open(fifo, "wb") as f:
                    for frame in frames:
                        f.write(len(frame).to_bytes(2, "little") + frame)
                got = [listener.recv(4096) for _ in frames]
                check(got == frames, "every copy is passed on, unchanged")

                # nac-vucspy reads the service's socket instead of the device, same output
                spy = subprocess.Popen([os.path.join(OUT, "vucspy-host"), "-t", "2", "-S", sock],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                time.sleep(0.5)
                with open(fifo, "wb") as f:
                    f.write(len(frames[0]).to_bytes(2, "little") + frames[0])
                out, _ = spy.communicate(timeout=10)
                listener.recv(4096)
                check(out.startswith("# copies from nac-appserver") and
                      " ".join(f"{b:02x}" for b in frames[0]) in out, f"nac-vucspy via the socket: {out[:120]!r}")
                # the service decodes nothing: without a bridge, carstate.json is bridge-offline
                # (the web app decodes canframes.json itself)
                check(api(port, "carstate.json") == {"ok": False, "error": "bridge-offline"},
                      "frames received, still bridge-offline")
                check(bridge.api_requests == [], "the bridge wasn't asked (unreachable)")

                # the raw frames: first the latest of every ID, then only the new ones
                raw = (api(port, "canframes.json") or {}).get("data") or {}
                check(raw.get("protocol") == "AEE2010" and raw.get("snapshot") is True, f"canframes snapshot: {raw}")
                ids = {f[0]: f[1] for f in raw.get("frames", [])}
                check(ids == {"0B6": "0C801F40000000D0", "0F6": "0850010203606000", "161": "00005521640040"},
                      f"the latest frame of every received ID: {ids}")
                check(all(isinstance(f[2], int) and 0 <= f[2] < 60000 for f in raw["frames"]), "ages in ms")
                since = {"since": raw["seq"], "run": raw["run"]}
                check(((api(port, "canframes.json", since) or {}).get("data") or {}).get("frames") == [],
                      "nothing new: no frames")
                with open(fifo, "wb") as f:
                    for d in (b"\x01" * 8, bytes([0x0C, 0x80, 0x1F, 0x40, 0, 0, 0, 0xD0])):
                        frame = spy_copy(0x0B6, d)
                        f.write(len(frame).to_bytes(2, "little") + frame)
                listener.recv(4096), listener.recv(4096)
                new = (api(port, "canframes.json", since) or {}).get("data") or {}
                check(new.get("snapshot") is False and [f[:2] for f in new.get("frames", [])] ==
                      [["0B6", "0101010101010101"], ["0B6", "0C801F40000000D0"]], f"the new frames, in order: {new}")
                other_run = (api(port, "canframes.json", {"since": raw["seq"], "run": raw["run"] + 1}) or {}).get("data")
                check(other_run and other_run["snapshot"] is True and len(other_run["frames"]) == 3,
                      "another run's seq: a snapshot")
                check(bridge.api_requests == [], "canframes.json isn't passed to the bridge")
                other = api(port, "time")
                check(other == {"ok": False, "error": "bridge-offline"}, f"other calls: bridge-offline, {other}")

                # the bridge becomes reachable: its reply is passed on
                start_page(www, loader_page(bridge.port))
                Ws(port, "/?refresh=1").all()
                check(wait_for(lambda: os.path.exists(os.path.join(www, "app-bundle.json"))), "bridge found")
                reply = api(port, "carstate.json")
                check(reply == {"ok": True, "data": bridge.carstate}, f"bridge reply passed on: {reply}")

                # and gone again: bridge-offline again
                start_page(www, "URLPSA_KIND=loader\nURLPSA_HOST=127.0.0.1\nURLPSA_PORT=1\nURLPSA_URL=x\n")
                Ws(port, "/?refresh=1").all()
                time.sleep(1)
                check(api(port, "carstate.json") == {"ok": False, "error": "bridge-offline"}, "gone again: bridge-offline")
                listener.close()
            finally:
                p.terminate()
                p.wait(5)
    finally:
        bridge.close()


# --- Android Auto turn-by-turn from libnac-aanav.so (nav.c) ---------------------

def nav_send(path, obj_or_bytes):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    data = obj_or_bytes if isinstance(obj_or_bytes, bytes) else json.dumps(obj_or_bytes, separators=(",", ":")).encode()
    s.sendto(data, path)
    s.close()


def nav(port):
    return ((api(port, "navigation.json") or {}).get("data")) or {}


def test_navigation():
    with tempfile.TemporaryDirectory() as www:
        sock = os.path.join(www, "aanav.sock")
        p, port = start(www, "-s", "", "-A", sock)
        try:
            check(wait_for(lambda: os.path.exists(sock)), "nav socket created")
            check(os.stat(sock).st_mode & 0o777 == 0o666, "nav socket world-writable (the AA service is conaap)")
            empty = nav(port)
            check(empty == {"source": "android-auto", "active": False, "messages": 0, "turn": None,
                            "turnAgeMs": None, "distance": None, "distanceAgeMs": None, "focus": None,
                            "focusAgeMs": None}, f"nothing yet: {empty}")

            # nac-aanavmon reads the service's copies instead of taking the socket
            mon = subprocess.Popen([os.path.join(OUT, "aanavmon-host"), "-t", "3", "-S", sock],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            check(wait_for(lambda: os.path.exists(sock + ".mon")), "nac-aanavmon listens on the copy socket")

            turn = {"t": 1000, "type": "turn", "road": "Ihász u. \"x\"", "side": 2, "event": 4, "number": 0,
                    "angle": 0, "imageLen": 0}
            dist = {"t": 1001, "type": "distance", "meters": 93, "seconds": 17, "display": 90000, "unit": 1}
            nav_send(sock, {"t": 999, "type": "status", "msg": "hooked"})
            nav_send(sock, turn)
            nav_send(sock, dist)
            check(wait_for(lambda: nav(port).get("messages") == 3), "three messages taken")
            got = nav(port)
            check(got.get("active") is True and got.get("turn") == turn and got.get("distance") == dist,
                  f"turn and distance as sent: {got}")
            check(isinstance(got.get("turnAgeMs"), int) and 0 <= got["turnAgeMs"] < 5000, "turn age in ms")
            check(got.get("focus") is None, "no focus yet")

            # anything else on the socket is ignored
            for junk in (b"not json", b'{"t":1,"type":"turn"', b'{"t":1,"type":"turn"}{"t":2}',
                         b'{"t":1,"type":"turn","road":"a\nb"}', b'{"t":1,"type":"other"}', b"{}",
                         b'{"t":1,"type":"turn","road":"' + b"x" * 1100 + b'"}'):
                nav_send(sock, junk)
            time.sleep(0.3)
            got = nav(port)
            check(got.get("messages") == 3 and got.get("turn") == turn, f"junk ignored: {got.get('messages')}")

            # focus released after the last turn: no guidance; a new turn: guidance again
            nav_send(sock, {"t": 1002, "type": "focus", "mode": 1})
            check(wait_for(lambda: nav(port).get("focus") == 1), "focus taken")
            check(nav(port).get("active") is False, "focus mode 1 after the turn: not active")
            nav_send(sock, dict(turn, t=1003))
            check(wait_for(lambda: nav(port).get("active") is True), "a new turn: active again")
            other = api(port, "time")
            check(other == {"ok": False, "error": "bridge-offline"}, "other calls still go to the bridge")

            out, _ = mon.communicate(timeout=10)
            lines = out.splitlines()
            check(lines[:1] == ["# copies from nac-appserver"] and json.loads(lines[2]) == turn and
                  len(lines) == 1 + 5, f"nac-aanavmon got a copy of every message taken: {lines}")

            # no turn for NAV_STALE_MS (5 s): not active, the last values kept
            time.sleep(5.3)
            got = nav(port)
            check(got.get("active") is False and got.get("turn", {}).get("t") == 1003 and got["turnAgeMs"] >= 5000,
                  f"stale after 5 s: {got.get('active')}, {got.get('turnAgeMs')}")
        finally:
            p.terminate()
            p.wait(5)

    # without the service, nac-aanavmon binds the socket itself
    with tempfile.TemporaryDirectory() as tmp:
        sock = os.path.join(tmp, "aanav.sock")
        mon = subprocess.Popen([os.path.join(OUT, "aanavmon-host"), "-t", "2", "-S", sock],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        check(wait_for(lambda: os.path.exists(sock)), "nac-aanavmon binds the socket itself")
        nav_send(sock, {"t": 5, "type": "turn", "road": "x"})
        out, _ = mon.communicate(timeout=10)
        check(out.splitlines() == ['{"t":5,"type":"turn","road":"x"}'], f"nac-aanavmon alone: {out!r}")


# --- the turns on the car's displays (cluster.c), through the -y sink ------------

def sink_calls(path, repeats=False):
    """The sender's calls; its repeats (the same as the last of that message) only when asked for"""
    try:
        with open(path) as f:
            calls = [dict(item.split(":", 1) for item in line.split()[1:]) for line in f if line.startswith("setSignals")]
    except FileNotFoundError:
        return []
    if repeats:
        return calls
    out, last = [], {}
    for call in calls:
        kind = next((k for k in ("90", "943", "946", "919") if k in call), None)
        if kind and last.get(kind) == call:
            continue
        last[kind] = call
        out.append(call)
    return out


def test_navturn():
    with tempfile.TemporaryDirectory() as www:
        sock, image = os.path.join(www, "aanav.sock"), os.path.join(www, "turn.img")
        p, port = start(www, "-s", "", "-A", sock, "-T", image)
        try:
            check(wait_for(lambda: os.path.exists(sock)), "nav socket created")
            got = api(port, "navturn.json")
            check(got == {"ok": True, "data": {"seq": None, "png": None}}, f"no picture yet: {got}")

            # a 256x256 PNG as the hook keeps it (only the header matters here), and a turn naming it
            png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + (256).to_bytes(4, "big") * 2 +
                   b"\x08\x06\x00\x00\x00" + bytes(range(256)) * 20)
            with open(image, "wb") as f:
                f.write(png)
            nav_send(sock, {"t": 1, "type": "turn", "road": "Route 21", "side": 2, "event": 13, "number": 2,
                            "angle": 180, "imageLen": len(png), "imageSeq": 17})
            check(wait_for(lambda: nav(port).get("messages") == 1), "turn taken")
            got = (api(port, "navturn.json") or {}).get("data") or {}
            check(got.get("seq") == 17 and got.get("type") == "image/png" and got.get("width") == 256 and
                  got.get("height") == 256 and got.get("bytes") == len(png) and
                  base64.b64decode(got.get("png") or "") == png,
                  f"the picture, base64, with the turn's imageSeq: { {k: v for k, v in got.items() if k != 'png'} }")

            # not a PNG (or too big): no picture
            with open(image, "wb") as f:
                f.write(b"GIF89a" + b"\x00" * 40)
            got = api(port, "navturn.json")
            check(got == {"ok": True, "data": {"seq": None, "png": None}}, f"not a PNG: {got}")
        finally:
            p.terminate()
            p.wait(5)


def test_media():
    with tempfile.TemporaryDirectory() as www:
        p, port = start(www, "-s", "", "-A", "", "-M")
        try:
            got = api(port, "media.json")
            aa = ((got or {}).get("data") or {}).get("androidAuto") or {}
            check(got and got.get("ok") is True and got["data"].get("source") is None and
                  aa.get("connectionState") is None and aa.get("song") is None and aa.get("playing") is None,
                  f"-M: answered by the NAC, nothing known: {got}")
            got = api(port, "mediaart.json")
            check(got and got.get("ok") is True and got["data"] == {"art": None, "png": None},
                  f"mediaart.json: no cover: {got}")
        finally:
            p.terminate()
            p.wait(5)


SETTINGS_DESC = """\
title=Fake app
file=etc/fake.conf
apply=hup {pidfile}
# KEY      TYPE  RANGE    DEFAULT  LABEL
ENABLED    bool  -        1        "On (really)"
AXIS       enum  x|y      x        "Direction: x = across"
STEP_PX    int   5..1000  80       "Step (pixels)"
MAX_STEPS  int   1..20    3        "Most steps"
"""

SETTINGS_CONF = """\
# Fake app settings
ENABLED=0   # off for now
 AXIS = y
STEP_PX=80
STEP_PX=7000
"""


def test_settings():
    got_hup = []
    signal.signal(signal.SIGHUP, lambda *_: got_hup.append(1))
    with tempfile.TemporaryDirectory() as www:
        custom = os.path.join(www, "custom")
        pidfile = os.path.join(custom, "fake.pid")
        conf = os.path.join(custom, "etc", "fake.conf")

        def put(rel, text, mode=0o644):
            path = os.path.join(custom, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, mode)

        put("apps/fake/VERSION", "3\n")
        put("apps/fake/FILES", "bin/nac-fake\nshare/fake/settings\n")
        put("share/fake/settings", SETTINGS_DESC.format(pidfile=pidfile))
        put("etc/fake.conf", SETTINGS_CONF)
        put("apps/lib/VERSION", "1\n")
        put("apps/lib/FILES", "bin/libx.so\nbin/helper.sh\netc/lib.conf\n")
        put("apps/broken/VERSION", "2\n")
        put("apps/broken/FILES", "bin/nac-broken\n")
        put("share/broken/settings", "file=etc/broken.conf\nSPEED int 9..1 5 \"Speed\"\n")
        put("update.log", "".join(f"line {i}\n" for i in range(30)))
        os.makedirs(os.path.join(custom, "bin"))
        # a program of the app: a copy of the shell, waiting (sleep may be a
        # coreutils multi-call binary, which refuses another name)
        shutil.copy(shutil.which("dash") or shutil.which("sh"), os.path.join(custom, "bin", "nac-fake"))
        fake = subprocess.Popen([os.path.join(custom, "bin", "nac-fake"), "-c", "read x"], stdin=subprocess.PIPE)
        put("fake.pid", f"{fake.pid}\n")

        p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom)
        try:
            got = api(port, "settings.json")
            data = (got or {}).get("data") or {}
            apps = {a["app"]: a for a in data.get("apps", [])}
            check(got and got.get("ok") is True and data.get("api") == 1 and
                  [a["app"] for a in data["apps"]] == ["broken", "fake", "lib"], f"settings.json: the apps: {got}")
            check(data.get("log") == [f"line {i}" for i in range(10, 30)], f"settings.json: the log's end: {data.get('log')}")
            f = apps.get("fake", {})
            check(f.get("version") == "3" and f.get("running") is True and f.get("title") == "Fake app" and
                  f.get("file") == "etc/fake.conf" and f.get("apply") == "reload", f"fake app: {f}")
            s = {x["key"]: x for x in f.get("settings") or []}
            check(list(s) == ["ENABLED", "AXIS", "STEP_PX", "MAX_STEPS"], f"fake settings in order: {list(s)}")
            check(s.get("ENABLED") == {"key": "ENABLED", "type": "bool", "label": "On (really)",
                                       "default": True, "value": False}, f"ENABLED: {s.get('ENABLED')}")
            check(s.get("AXIS") == {"key": "AXIS", "type": "enum", "label": "Direction: x = across",
                                    "choices": ["x", "y"], "default": "x", "value": "y"}, f"AXIS: {s.get('AXIS')}")
            check(s.get("STEP_PX") == {"key": "STEP_PX", "type": "int", "label": "Step (pixels)", "min": 5,
                                       "max": 1000, "default": 80, "value": 80, "invalid": "7000"},
                  f"STEP_PX: the last line counts, an invalid value shows the default: {s.get('STEP_PX')}")
            check((s.get("MAX_STEPS") or {}).get("value") == 3, f"MAX_STEPS: missing, the default: {s.get('MAX_STEPS')}")
            lib = apps.get("lib", {})
            check(lib.get("running") is None and lib.get("settings") is None and "problem" not in lib,
                  f"lib: no programs, no settings: {lib}")
            br = apps.get("broken", {})
            check(br.get("running") is False and br.get("settings") is None and
                  "line 2" in (br.get("problem") or ""), f"broken description: {br}")

            def post(data, raw=None):
                return api(port, "settings.json", data, "POST", raw)

            before = open(conf).read()
            refusals = [
                ({"app": "fake", "key": "SPEED", "value": 1}, "unknown setting"),
                ({"app": "fake", "key": "STEP_PX", "value": 4}, "out of range 5..1000"),
                ({"app": "fake", "key": "STEP_PX", "value": 1001}, "out of range"),
                ({"app": "fake", "key": "STEP_PX", "value": "90"}, "out of range"),
                ({"app": "fake", "key": "STEP_PX", "value": 90.5}, "out of range"),
                ({"app": "fake", "key": "AXIS", "value": "z"}, "not one of"),
                ({"app": "fake", "key": "AXIS", "value": "x\nSTEP_PX=1"}, "not one of"),
                ({"app": "fake", "key": "ENABLED", "value": 2}, "true or false"),
                ({"app": "fake", "key": "ENABLED", "value": "1"}, "true or false"),
                ({"app": "../fake", "key": "ENABLED", "value": True}, "unknown app"),
                ({"app": "nope", "key": "ENABLED", "value": True}, "unknown app"),
                ({"app": "lib", "key": "ENABLED", "value": True}, "no settings"),
                ({"app": "broken", "key": "SPEED", "value": 5}, "line 2"),
                ({"app": "fake", "key": "ENABLED"}, "data must be"),
                (None, "data must be"),
            ]
            for data, why in refusals:
                got = post(data)
                check(got and got.get("ok") is False and why in (got.get("error") or ""),
                      f"POST {data} refused ({why}): {got}")
            for raw in (b'{"method":"POST","path":"settings.json","data":{"app":"fake","key":"STEP_PX","value":90}',
                        b'{"method":"POST","path":"settings.json","path":"x","data":{}}',
                        b'{"method":"POST","path":"settings.json","data":{"app":"fake","key":"STEP_PX","value":90,"value":91}}'):
                got = post(None, raw)
                check(got and got.get("ok") is False and got.get("error") == "bad request", f"bad JSON {raw}: {got}")
            got = api(port, "settings.json", method="PUT")
            check(got and got.get("ok") is False, f"PUT refused: {got}")
            check(open(conf).read() == before, "nothing written by the refusals")

            got = post({"app": "fake", "key": "STEP_PX", "value": 90})
            check(got == {"ok": True, "data": {"app": "fake", "key": "STEP_PX", "value": 90, "applied": "reloaded"}},
                  f"STEP_PX=90: {got}")
            check(wait_for(lambda: fake.poll() is not None) and fake.returncode == -signal.SIGHUP,
                  f"the program got SIGHUP: {fake.returncode}")
            got = post({"app": "fake", "key": "AXIS", "value": "x"})
            check(got and got.get("ok") is True and got["data"]["applied"] == "not running",
                  f"AXIS=x, the program gone: {got}")
            got = post({"app": "fake", "key": "MAX_STEPS", "value": 5})
            check(got and got.get("ok") is True and got["data"]["value"] == 5, f"MAX_STEPS=5: {got}")
            put("fake.pid", f"{os.getpid()}\n")
            got = post({"app": "fake", "key": "ENABLED", "value": True})
            check(got and got.get("ok") is True and got["data"]["value"] is True and
                  got["data"]["applied"] == "not running" and not got_hup,
                  f"ENABLED=true, a pid that isn't the app's: not signalled: {got} {got_hup}")
            check(open(conf).read() == "# Fake app settings\nENABLED=1   # off for now\n AXIS = x\n"
                  "STEP_PX=90\nSTEP_PX=90\nMAX_STEPS=5\n", f"the file rewritten line by line: {open(conf).read()!r}")
            check(sorted(os.listdir(os.path.dirname(conf))) == ["fake.conf"], "no temporary file left")
            got = api(port, "settings.json")
            s = {x["key"]: x for x in got["data"]["apps"][1]["settings"]}
            check(s["STEP_PX"]["value"] == 90 and "invalid" not in s["STEP_PX"] and s["AXIS"]["value"] == "x"
                  and s["ENABLED"]["value"] is True, f"GET after the changes: {s}")

            os.remove(conf)
            got = post({"app": "fake", "key": "AXIS", "value": "y"})
            check(got and got.get("ok") is True and open(conf).read() == "AXIS=y\n",
                  f"no settings file yet: written with the one key: {got}")
        finally:
            p.terminate()
            p.wait(5)
            if fake.poll() is None:
                fake.kill()
                fake.wait()
            signal.signal(signal.SIGHUP, signal.SIG_DFL)


RESTART_SCRIPT = """\
#!/bin/sh
echo "{name} out"
echo "{name}-start $(sed -n 's/^WIRELESS=//p' {conf}) sid=$(cut -d' ' -f6 /proc/$$/stat) pid=$$ \
sockets=$(ls -l /proc/$$/fd | grep -c socket) in=$(readlink /proc/$$/fd/0) dbus=$DBUS_SYSTEM_BUS_ADDRESS" >> {ran}
sleep 1
echo "{name}-end" >> {ran}
"""


def test_logcopy():
    """logs.json: the USB drives, and copying the logs to one, in a stand-in for the NAC's /"""
    with tempfile.TemporaryDirectory() as www:
        root, custom = os.path.join(www, "root"), os.path.join(www, "custom")
        media = os.path.join(root, "media")
        lock = os.path.join(root, "tmp", "nac-usbdrive.lock")

        def put(base, rel, text, mode=0o644):
            path = os.path.join(base, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, mode)

        def read(*rel):
            with open(os.path.join(*rel)) as f:
                return f.read()

        def mounts(*drives):
            text = "/dev/root / ext4 rw 0 0\n/dev/mmcblk1p4 " + media + "/nav ext4 ro 0 0\n"
            for dev, name, kind in drives:
                os.makedirs(os.path.join(media, name), exist_ok=True)
                text += f"/dev/{dev} {media}/{name} {kind} ro,nosuid,nodev,noexec 0 0\n"
            put(root, "proc/mounts", text)

        put(root, "bin/mount", f"#!/bin/sh\necho \"$*\" >> {root}/mount.log\nsleep 0.3\n[ ! -e {root}/refuse ]\n", 0o755)
        put(root, "sys/block/sda/device/vendor", "Kingston\n")
        put(root, "sys/block/sda/device/model", 'Data "T"   100 \n')
        put(root, "tmp/nac-aanav-raw.log", "raw\n" * 20000)
        put(root, "tmp/nac-aanav-raw.log.1", "older\n")
        put(root, "tmp/nac-aawifi.state", "not a log")
        put(root, "tmp/other.log", "not ours")
        put(root, "secret", "secret")
        os.symlink(os.path.join(root, "secret"), os.path.join(root, "tmp", "nac-link.log"))
        put(root, "tmp/nac-custom/60-appserver.log", "started\n")
        put(custom, "update.log", "installed\n")
        put(custom, "var/aawifi-events.log", "event\n")
        put(custom, "var/aanav-phones", "AA:BB phone\n")
        put(custom, "apps/aanav/VERSION", "7\n")
        put(custom, "etc/aanav.conf", "# comment\nLANES=1\n")
        put(custom, "etc/elm327.conf", "pin=4321\nwebsocket=8765\n")
        put(custom, "etc/aawifi.key", "hotspotkey\n")
        put(root, "tmp/nac-syslog/syslog-0001.dlt.gz", "packed")
        put(root, "tmp/nac-syslog/syslog-0002.dlt", "plain")
        put(root, "tmp/nac-syslog/syslog-0001.dlt.gz.new", "unfinished")
        put(root, "tmp/crash_reports/report.txt", "crashed\n")
        put(root, "tmp/crash_reports/dlt-transfer/full/report.txt", "crashed too\n")
        put(root, "bin/dmesg", "#!/bin/sh\necho usb 3-1: USB disconnect\n", 0o755)
        put(root, "usr/bin/journalctl", "#!/bin/sh\necho \"journal $*\"\n", 0o755)
        put(root, "bin/ps", "#!/bin/sh\nexit 1\n", 0o755)

        p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom, "-L", root)
        try:
            def get():
                return api(port, "logs.json")["data"]

            def copy(drive):
                return api(port, "logs.json", {"drive": drive}, "POST")

            def finished():
                return wait_for(lambda: get()["copy"]["state"] != "copying", 10)

            mounts()
            got = get()
            check(got["api"] == 1 and got["drives"] == [] and got["copy"]["state"] == "idle", f"no drives: {got}")
            mounts(("sda1", "1234-ABCD", "vfat"), ("sdb1", "5678-EF01", "vfat"), ("sdc1", "ext", "ext4"))
            drives = get()["drives"]
            check([d["id"] for d in drives] == ["1234-ABCD", "5678-EF01"], f"only the FAT USB drives: {drives}")
            check(drives[0]["name"] == "Kingston Data T 100" and drives[1]["name"] == "USB drive" and
                  drives[0]["size"] >= drives[0]["free"] > 0, f"their names and sizes: {drives}")

            for bad in ("nope", "../root", "", None, 5):
                got = copy(bad)
                check(got["ok"] is False and "plugged in" in got["error"], f"drive {bad!r} refused: {got}")
            got = api(port, "logs.json", raw=b'{"method":"POST","path":"logs.json","data":{"drive":"1234-ABCD"}')
            check(got == {"ok": False, "error": "bad request"}, f"bad JSON: {got}")

            got = copy("1234-ABCD")
            check(got["ok"] is True and got["data"]["copy"]["state"] == "copying", f"started: {got}")
            got = copy("5678-EF01")
            check(got["ok"] is False and "already running" in got["error"], f"one at a time: {got}")
            finished()
            result = get()["copy"]
            check(result["state"] == "done" and result["error"] == "" and result["drive"] == "1234-ABCD" and
                  result["files"] == 12, f"copied: {result}")
            folder = os.path.join(media, "1234-ABCD", result["folder"])
            found = sorted(os.path.relpath(os.path.join(d, n), folder) for d, _, ns in os.walk(folder) for n in ns)
            check(found == ["aawifi-events.log", "crash/dlt-transfer_full_report.txt", "crash/report.txt", "info.txt",
                            "nac-aanav-raw.log", "nac-aanav-raw.log.1", "startup/60-appserver.log",
                            "syslog/syslog-0001.dlt.gz", "syslog/syslog-0002.dlt", "system/dmesg.txt",
                            "system/journal.txt", "update.log"], f"the files: {found}")
            check("USB disconnect" in read(folder, "system", "dmesg.txt") and
                  read(folder, "system", "journal.txt") == "journal -b --no-pager\n", "what the programs print")
            check(read(folder, "nac-aanav-raw.log") == "raw\n" * 20000, "the log is whole")
            check(result["bytes"] == sum(os.path.getsize(os.path.join(folder, n)) for n in found), f"bytes: {result}")
            info = read(folder, "info.txt")
            check("aanav: 7" in info and "LANES=1" in info and "websocket=8765" in info, f"info.txt: {info}")
            check("4321" not in info and "hotspotkey" not in info and "pin=<left out>" in info, f"no secrets: {info}")
            check(read(root, "mount.log") == f"-o remount,rw {media}/1234-ABCD\n-o remount,ro {media}/1234-ABCD\n",
                  "writable only for the copy")
            check(not os.path.lexists(lock), "the lock is gone")

            copy("1234-ABCD")
            finished()
            again = get()["copy"]
            check(again["state"] == "done" and again["folder"] != result["folder"], f"its own folder each time: {again}")

            # the updater has the drive: wait for it; a lock nobody holds is taken over
            holder = subprocess.Popen(["sh", "-c", "sleep 30; :", "40-usbupdate.sh"])
            os.symlink(f"pid-{holder.pid}", lock)
            copy("5678-EF01")
            time.sleep(1)
            check(get()["copy"]["state"] == "copying" and not os.listdir(os.path.join(media, "5678-EF01")),
                  "waits for the updater")
            holder.kill()
            holder.wait()
            finished()
            check(get()["copy"]["state"] == "done", f"copied after it: {get()['copy']}")

            put(root, "refuse", "")
            copy("5678-EF01")
            finished()
            got = get()["copy"]
            check(got["state"] == "failed" and "can't be written" in got["error"], f"no remount: {got}")
            check(not os.path.lexists(lock), "the lock is gone after a failure")
        finally:
            p.terminate()
            p.wait(5)


def test_dltlog():
    """The system log is recorded while LOG=1, in files of a limited size, with the port open only then"""
    with tempfile.TemporaryDirectory() as www:
        root, conf = os.path.join(www, "root"), os.path.join(www, "aanav.conf")
        logs = os.path.join(root, "tmp", "nac-syslog")
        rules = os.path.join(root, "rules")
        os.makedirs(os.path.join(root, "tmp"))

        def program(rel, text):
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("#!/bin/sh\n" + text)
            os.chmod(path, 0o755)

        def setting(text):
            with open(conf, "w") as f:
                f.write(text)

        def listed():
            return sorted(os.listdir(logs)) if os.path.isdir(logs) else []

        def open_rules():
            with open(rules) as f:
                return sorted(f.read().splitlines())

        # -w, then -C, -I or -D, then the rule; one rule a line
        program("usr/sbin/iptables", f"""shift; what=$1; shift; rule="$*"; touch {rules}
case $what in
-C) grep -qxF -- "$rule" {rules} ;;
-I) echo "$rule" >> {rules} ;;
-D) grep -qxF -- "$rule" {rules} || exit 1
    grep -vxF -- "$rule" {rules} > {rules}.new; mv {rules}.new {rules} ;;
esac
""")
        program("usr/bin/dlt-receive", f"""[ "$1" = -o ] && [ "$3" = 127.0.0.1 ] || exit 1
echo $$ >> {root}/pids
while :; do head -c 5000 /dev/urandom >> "$2"; sleep 0.1; done
""")
        program("bin/gzip", 'exec gzip "$@"\n')
        ports = ["INPUT -i lo -p tcp --dport 3490 -j ACCEPT", "OUTPUT -o lo -p tcp --sport 3490 -j ACCEPT"]
        with open(rules, "w") as f:
            f.write(ports[0] + "\n")  # left by a service that was killed
        setting("LOG=0\n")
        os.environ.update(NAC_DLT_SEGMENT="60000", NAC_DLT_TOTAL="600000")
        p, port = start(www, "-s", "", "-A", "", "-M", "-L", root, "-K", conf)
        try:
            check(wait_for(lambda: open_rules() == []), "a port left open is closed")
            time.sleep(2)
            check(listed() == [], f"nothing recorded with LOG=0: {listed()}")

            setting("LOG=1\n")
            check(wait_for(lambda: len([n for n in listed() if n.endswith(".gz")]) >= 2, 30),
                  f"full files are compressed: {listed()}")
            check(open_rules() == ports, f"the port is open on lo only: {open_rules()}")
            check(os.stat(logs).st_mode & 0o777 == 0o700, "only root can read the folder")
            packed = os.path.join(logs, [n for n in listed() if n.endswith(".gz")][0])
            check(subprocess.run(["gzip", "-t", packed]).returncode == 0, "a whole gzip file")
            check(wait_for(lambda: listed() and not listed()[0].startswith("syslog-0001"), 40),
                  f"the oldest goes: {listed()}")

            with open(os.path.join(root, "pids")) as f:
                last = int(f.read().split()[-1])
            before = listed()[-1]
            os.kill(last, 9)
            check(wait_for(lambda: listed()[-1][:11] > before[:11], 25), "the receiver is started again")

            setting("LOG=0\n")
            check(wait_for(lambda: open_rules() == [], 10), "the port is closed with LOG=0")
            check(wait_for(lambda: listed() and all(n.endswith(".gz") for n in listed()), 10),
                  f"what was recorded stays: {listed()}")
            kept = listed()
            setting("LOG=1\n")
            check(wait_for(lambda: open_rules() == ports and listed()[-1] > kept[-1], 10), "on again: goes on")
        finally:
            p.terminate()
            p.wait(30)
            for name in ("NAC_DLT_SEGMENT", "NAC_DLT_TOTAL"):
                del os.environ[name]
        check(open_rules() == [], f"the port is closed when the service ends: {open_rules()}")
        with open(os.path.join(root, "pids")) as f:
            pids = [int(v) for v in f.read().split()]
        check(wait_for(lambda: not any(os.path.exists(f"/proc/{pid}") for pid in pids)), "no receiver is left")


def test_appservice_settings():
    with tempfile.TemporaryDirectory() as www:
        custom = os.path.join(www, "custom")
        os.makedirs(os.path.join(custom, "apps", "appserver"))
        os.makedirs(os.path.join(custom, "etc"))
        path = os.path.join(custom, "etc", "elm327.conf")

        def status(port):
            reply = api(port, "settings.json")
            rows = reply["data"]["apps"][0]["settings"]
            check(all(row["type"] == "status" for row in rows), f"App service read-only rows: {rows}")
            return {row["key"]: row["value"] for row in rows}

        p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom)
        try:
            check(status(port) == {"WEBSOCKET": "Off", "ADAPTER": "Automatic", "PIN": "Default PIN"},
                  "missing ELM327 config shows defaults")
            conf = "websocket=8765\naddress=02:00:00:00:00:01\npin=012345\n"
            with open(path, "w") as f:
                f.write(conf)
            check(status(port) == {"WEBSOCKET": "8765", "ADAPTER": "02:00:00:00:00:01", "PIN": "Custom PIN"},
                  "configured ELM327 settings are shown without the PIN")
            got = api(port, "settings.json", {"app": "appserver", "key": "websocket", "value": 8766}, "POST")
            check(got and not got.get("ok") and "no settings" in got.get("error", ""),
                  f"App service writes are refused without a description: {got}")
            with open(path) as f:
                check(f.read() == conf, "POST did not change ELM327 config")

            # With its description (share/appserver/settings): PHONE first, then the ELM327 rows
            os.makedirs(os.path.join(custom, "share", "appserver"))
            with open(os.path.join(custom, "share", "appserver", "settings"), "w") as f:
                f.write(DESCRIPTION)
            app = api(port, "settings.json")["data"]["apps"][0]
            rows = app["settings"]
            check([r["key"] for r in rows] == ["PHONE", "WEBSOCKET", "ADAPTER", "PIN"] and
                  rows[0]["type"] == "bool" and rows[0]["value"] is False and app.get("apply") == "reload",
                  f"App service: the phone switch, off, then the ELM327 rows: {app}")
            got = api(port, "settings.json", {"app": "appserver", "key": "PHONE", "value": True}, "POST")
            check(got and got.get("ok") and got["data"]["applied"] == "reloaded", f"PHONE switched on: {got}")
            with open(os.path.join(custom, "etc", "appserver.conf")) as f:
                check(f.read().strip() == "PHONE=1", "PHONE=1 written")
            got = api(port, "settings.json", {"app": "appserver", "key": "WEBSOCKET", "value": "1"}, "POST")
            check(got and not got.get("ok"), f"the ELM327 rows stay read-only: {got}")
        finally:
            p.terminate()
            p.wait(5)


def http_get(port, path, host=None):
    """(status line, headers, body) of a plain GET"""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{port}'}\r\n\r\n".encode())
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
    return lines[0], headers, body


def http_post(port, path, body, origin=None, host=None, expect=False, cut=0):
    """(status line, parsed JSON or text) of a POST with a Content-Length; cut: send that many bytes
    less and close the sending side"""
    host = host or f"127.0.0.1:{port}"
    head = f"POST {path} HTTP/1.1\r\nHost: {host}\r\nContent-Length: {len(body)}\r\n"
    if origin is not None:
        head += f"Origin: {origin}\r\n"
    if expect:
        head += "Expect: 100-continue\r\n"
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    if expect:
        s.sendall((head + "\r\n").encode())
        got = s.recv(100)
        if not got.startswith(b"HTTP/1.1 100 Continue\r\n\r\n"):
            s.close()
            return got.split(b"\r\n")[0].decode(), None
        s.sendall(body[:len(body) - cut])
    else:
        s.sendall((head + "\r\n").encode() + body[:len(body) - cut])
    if cut:
        s.shutdown(socket.SHUT_WR)
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    head, _, payload = data.partition(b"\r\n\r\n")
    try:
        payload = json.loads(payload)
    except ValueError:
        payload = payload.decode(errors="replace")
    return head.decode().split("\r\n")[0], payload


def test_phone_page():
    """-W: the launcher over http and the page and its API over WebSocket, only while PHONE=1,
    and only from a page of that address."""
    with tempfile.TemporaryDirectory() as www:
        custom = os.path.join(www, "custom")
        os.makedirs(os.path.join(custom, "share", "appserver"))
        os.makedirs(os.path.join(custom, "etc"))
        conf = os.path.join(custom, "etc", "appserver.conf")
        launcher = b"<!DOCTYPE html><title>launcher</title>"
        with open(os.path.join(custom, "share", "appserver", "nac-page.html"), "wb") as f:
            f.write(launcher)
        with open(os.path.join(custom, "share", "appserver", "nac-page.js"), "wb") as f:
            f.write(b"page();")
        phone = 20000 + os.getpid() % 20000 + 1
        origin = f"http://127.0.0.1:{phone}"
        root = os.path.join(www, "root")
        os.makedirs(os.path.join(root, "tmp", "nac-custom"))
        log = bytes(range(256)) * 300 + b"end\n"
        with open(os.path.join(root, "tmp", "nac-test.log"), "wb") as f:
            f.write(log)
        with open(os.path.join(root, "tmp", "nac-custom", "60-appserver.log"), "w") as f:
            f.write("started\n")
        os.environ["NAC_PHONE_IFACE"] = "lo"   # the QR code's address: the loopback's here
        try:
            p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom, "-L", root, "-W", str(phone))
        finally:
            del os.environ["NAC_PHONE_IFACE"]
        try:
            status, headers, body = http_get(phone, "/")
            check(status.startswith("HTTP/1.1 403") and b"off" in body, f"PHONE missing: off: {status} {body[:80]}")
            ws = Ws(phone, "/?nacpage=1", origin=origin)
            check(ws.status.startswith("HTTP/1.1 403"), f"PHONE missing: no WebSocket: {ws.status}")

            with open(conf, "w") as f:
                f.write("PHONE=1\n")
            status, headers, body = http_get(phone, "/?x=1")
            check(status == "HTTP/1.1 200 OK" and body == launcher and headers.get("cache-control") == "no-store" and
                  headers.get("content-type", "").startswith("text/html"), f"the launcher: {status} {headers} {body}")
            status, _, _ = http_get(phone, "/nac-page.js")
            check(status.startswith("HTTP/1.1 404"), f"nothing else over http: {status}")

            ws = Ws(phone, "/?nacpage=1", origin=origin)
            msgs = ws.all()
            check(ws.status.startswith("HTTP/1.1 101") and len(msgs) == 2 and msgs[1] == b"page();",
                  f"the page from the same address: {ws.status} {msgs}")
            ws = Ws(phone, "/?api=1", origin=origin)
            ws.send(0x1, json.dumps({"method": "GET", "path": "nacpage.json", "data": None}).encode())
            msgs = ws.all()
            check(msgs and json.loads(msgs[0]).get("ok") is True, f"its API: {msgs}")
            for path, o in (("/?nacpage=1", "null"), ("/?nacpage=1", "file://"), ("/?nacpage=1", "http://evil.example"),
                            ("/?nacpage=1", None), ("/", origin), ("/?resource=app-bundle", origin),
                            ("/?refresh=1", origin), ("/ws", origin)):
                ws = Ws(phone, path, origin=o)
                check(not ws.status.startswith("HTTP/1.1 101"), f"refused on the phone port: {path} {o}: {ws.status}")
                ws.close()
            ws = Ws(port, "/?nacpage=1", origin=origin)
            check(ws.status.startswith("HTTP/1.1 403"), f"the local port keeps its Origin rule: {ws.status}")

            # the logs as one download: a ZIP with the files a copy to USB has
            status, headers, body = http_get(phone, "/logs.zip")
            check(status == "HTTP/1.1 200 OK" and headers.get("content-type") == "application/zip" and
                  "attachment" in headers.get("content-disposition", ""), f"the logs download: {status} {headers}")
            try:
                z = zipfile.ZipFile(io.BytesIO(body))
                names = z.namelist()
                check(z.testzip() is None, "every entry's CRC is right")
                folder = names[0].split("/")[0]
                check(folder.startswith("nac-logs_") and all(n.startswith(folder + "/") for n in names),
                      f"all in one folder: {names}")
                check(z.read(folder + "/nac-test.log") == log, "a log as it is")
                check(z.read(folder + "/startup/60-appserver.log") == b"started\n", "the startup logs")
                check(z.read(folder + "/info.txt").startswith(b"NAC logs, ") and
                      b"PHONE=1" in z.read(folder + "/info.txt"), "info.txt with the settings")
            except zipfile.BadZipFile as e:
                check(False, f"a valid ZIP: {e}")
            got = api(port, "logs.json")
            check(got["data"]["copy"]["state"] == "idle" and got["data"]["copy"]["files"] == 0,
                  f"a download leaves the USB copy's state alone: {got}")
            check(not os.listdir(os.path.join(root, "tmp")) or
                  not [n for n in os.listdir(os.path.join(root, "tmp")) if n.startswith("nac-logzip")],
                  f"no work folder is left: {os.listdir(os.path.join(root, 'tmp'))}")

            # the address the NAC page shows as a QR code
            got = api(port, "phone.json")
            check(got == {"ok": True, "data": {"on": True, "address": "127.0.0.1", "url": f"http://127.0.0.1:{phone}/"}},
                  f"phone.json: {got}")

            # an update from the phone, into the USB updater's inbox
            inbox = os.path.join(custom, ".update-inbox")
            package = bytes(range(256)) * 800
            status, got = http_post(phone, "/update/nac-update-topswipe-4.tar.gz", package, origin)
            check(status == "HTTP/1.1 200 OK" and got.get("ok") and got["job"].startswith("job-phone-"),
                  f"an update is taken: {status} {got}")
            job = got["job"]
            check(sorted(os.listdir(inbox)) == [job], f"one complete job: {os.listdir(inbox)}")
            with open(os.path.join(inbox, job, "nac-update-topswipe-4.tar.gz"), "rb") as f:
                check(f.read() == package, "the file as it was sent")
            status, _, body = http_get(phone, "/update/" + job)
            check(json.loads(body) == {"ok": True, "state": "waiting", "result": ""}, f"waiting: {body}")
            open(os.path.join(inbox, job, ".started"), "w").close()
            status, _, body = http_get(phone, "/update/" + job)
            check(json.loads(body)["state"] == "installing", f"installing: {body}")
            with open(os.path.join(inbox, job, "nac-update-result.txt"), "w") as f:
                f.write('NAC manager package update, 2026-12-18 20:00:00\ntopswipe: installed 4 (was "3")\n')
            status, _, body = http_get(phone, "/update/" + job)
            check(json.loads(body) == {"ok": True, "state": "done", "result":
                  'NAC manager package update, 2026-12-18 20:00:00\ntopswipe: installed 4 (was "3")\n'},
                  f"done, with the result: {body}")

            status, got = http_post(phone, "/update/nac-release-22.tar.gz", b"r" * 3000, origin, expect=True)
            check(status == "HTTP/1.1 200 OK" and got["job"] != job, f"with Expect: 100-continue: {status} {got}")
            check(sorted(os.listdir(inbox)) == [got["job"]], f"the finished job is cleared: {os.listdir(inbox)}")
            status, _, body = http_get(phone, "/update/" + job)
            check(json.loads(body)["state"] == "gone", f"a cleared job: {body}")
            status, got = http_post(phone, "/update/nac-speedmap-hu-20261201.dat", b"m" * 10, origin)
            check(status == "HTTP/1.1 200 OK", f"a speed limit map: {status} {got}")

            for name in ("nac-update-all-3.tar.gz", "nac-release-22%20(1).tar.gz", "nac-update-x-.tar.gz",
                         "..%2Fx.tar.gz", "nac-speedmap-hu-2026.dat", "nac-remove-topswipe.txt"):
                status, got = http_post(phone, "/update/" + name, b"x", origin)
                check(status.startswith("HTTP/1.1 400"), f"{name} refused: {status} {got}")
            for bad in (None, "null", "http://evil.example", f"http://127.0.0.1:{phone + 1}"):
                status, got = http_post(phone, "/update/nac-release-23.tar.gz", b"x", bad)
                check(status.startswith("HTTP/1.1 403"), f"origin {bad} refused: {status}")
            before = sorted(os.listdir(inbox))
            status, got = http_post(phone, "/update/nac-release-23.tar.gz", b"y" * 50000, origin, cut=1000)
            check(status.startswith("HTTP/1.1 500") and "in full" in got["error"], f"a cut-off upload: {status} {got}")
            check(sorted(os.listdir(inbox)) == before, f"leaves nothing behind: {os.listdir(inbox)}")
            status, _, _ = http_get(phone, "/update/../etc")
            check(status.startswith("HTTP/1.1 400"), f"no other folder: {status}")
            status, _ = http_post(phone, "/logs.zip", b"x", origin)
            check(status.startswith("HTTP/1.1 405"), f"POST only for updates: {status}")

            with open(conf, "w") as f:
                f.write("PHONE=0\n")
            status, _, _ = http_get(phone, "/")
            check(status.startswith("HTTP/1.1 403"), f"PHONE=0 counts at once: {status}")
            status, _ = http_post(phone, "/update/nac-release-24.tar.gz", b"x", origin)
            check(status.startswith("HTTP/1.1 403"), f"PHONE=0: no uploads: {status}")
            got = api(port, "phone.json")
            check(got["data"]["on"] is False and got["data"]["address"] == "127.0.0.1", f"phone.json, PHONE=0: {got}")
            status, _, _ = http_get(phone, "/logs.zip")
            check(status.startswith("HTTP/1.1 403"), f"PHONE=0: no download either: {status}")
        finally:
            p.terminate()
            p.wait(5)

    bridge = FakeBridge(b"boot", envelope(100))
    with tempfile.TemporaryDirectory() as www:
        p, port = start(www, "-s", "", "-A", "", "-M", "-B", f"127.0.0.1:{bridge.port}")
        try:
            api(port, "carstate.json")
            check(bridge.user_agents and set(bridge.user_agents) == {"nac-appserver"},
                  f"the service names itself to the bridge: {bridge.user_agents}")
        finally:
            p.terminate()
            p.wait(5)


def test_speedlimit_settings():
    """The switch counts at once (apply=live); the maps and the state are rows of their own."""
    with tempfile.TemporaryDirectory() as www:
        custom = os.path.join(www, "custom")
        for folder in ("apps/speedlimit", "share/speedlimit", "etc", "speedmap"):
            os.makedirs(os.path.join(custom, folder))
        with open(os.path.join(custom, "share/speedlimit/settings"), "w") as f:
            f.write("title=Speed limits\nfile=etc/speedlimit.conf\napply=live\n"
                    'ENABLED bool - 0 "On"\n')
        with open(os.path.join(custom, "speedmap/x.dat"), "w") as f:
            f.write("not a map")
        p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom)
        try:
            def rows():
                app = api(port, "settings.json")["data"]["apps"][0]
                check(app["apply"] == "reload", f"used at once: {app}")
                return {row["key"]: row["value"] for row in app["settings"]}

            check(rows() == {"ENABLED": False, "STATE": "Off", "MAPS": "x.dat: not a speed limit map"},
                  f"speed limits off: {rows()}")
            got = api(port, "settings.json", {"app": "speedlimit", "key": "ENABLED", "value": True}, "POST")
            check(got and got.get("ok") and got["data"]["applied"] == "reloaded", f"switched on: {got}")
            for _ in range(50):
                if rows()["STATE"] != "Off":
                    break
                time.sleep(0.1)
            check(rows()["STATE"] == "Waiting for a GPS position", f"on: {rows()}")
            api(port, "settings.json", {"app": "speedlimit", "key": "ENABLED", "value": False}, "POST")
            for _ in range(100):
                if rows()["STATE"] == "Off":
                    break
                time.sleep(0.1)
            check(rows()["STATE"] == "Off", f"off again: {rows()}")
        finally:
            p.terminate()
            p.wait(5)


def test_settings_restart():
    """apply=restart: the scripts run again, in order, detached; saves during a round queue one more."""
    with tempfile.TemporaryDirectory() as www:
        custom = os.path.join(www, "custom")
        conf = os.path.join(custom, "etc", "wifi.conf")
        ran = os.path.join(www, "ran")

        def put(rel, text):
            path = os.path.join(custom, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)

        put("apps/wifi/VERSION", "1\n")
        put("apps/wifi/FILES", "start.d/91-one.sh\nstart.d/92-two.sh\nshare/wifi/settings\n")
        put("share/wifi/settings", "title=Wifi\nfile=etc/wifi.conf\n"
            "apply=restart start.d/91-one.sh  start.d/92-two.sh\nWIRELESS bool - 0 \"Wireless on\"\n")
        put("etc/wifi.conf", "WIRELESS=0\n")
        for name in ("91-one", "92-two"):
            put(f"start.d/{name}.sh", RESTART_SCRIPT.format(name=name, conf=conf, ran=ran))
        bad = {"b1": "restart", "b2": "restart start.d/../x.sh", "b3": "restart bin/x.sh",
               "b4": "restart start.d/x.sh;reboot", "b5": "restart start.d/a.sh start.d/b.sh start.d/c.sh "
                                                         "start.d/d.sh start.d/e.sh"}
        for app, apply_line in bad.items():
            put(f"apps/{app}/VERSION", "1\n")
            put(f"share/{app}/settings", f"file=etc/{app}.conf\napply={apply_line}\nX bool - 0 \"X\"\n")
        saved_dbus = os.environ.pop("DBUS_SYSTEM_BUS_ADDRESS", None)
        p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom)
        try:
            got = api(port, "settings.json")
            apps = {a["app"]: a for a in ((got or {}).get("data") or {}).get("apps", [])}
            check(apps.get("wifi", {}).get("apply") == "restart", f"apply restart: {apps.get('wifi')}")
            for app in bad:
                check(apps.get(app, {}).get("settings") is None and "restart" in (apps[app].get("problem") or ""),
                      f"{bad[app]!r} refused: {apps.get(app)}")

            def lines():
                return open(ran).read().split("\n")[:-1] if os.path.exists(ran) else []

            got = api(port, "settings.json", {"app": "wifi", "key": "WIRELESS", "value": True}, "POST")
            check(got and got.get("ok") is True and got["data"]["applied"] == "restarting", f"WIRELESS=1: {got}")
            check(wait_for(lambda: len(lines()) == 4, 10), f"one round: {lines()}")
            first = lines()
            check([x.split(" ")[0] for x in first] == ["91-one-start", "91-one-end", "92-two-start", "92-two-end"],
                  f"the scripts in order, one after the other: {first}")
            fields = dict(f.split("=", 1) for f in first[0].split(" ")[2:])
            check(first[0].split(" ")[1] == "1", f"the script read the new value: {first[0]}")
            check(fields["sid"] == fields["pid"], f"in a session of its own (setsid): {first[0]}")
            check(fields["in"] == "/dev/null" and fields["sockets"] == "0",
                  f"stdin /dev/null, none of the server's sockets: {first[0]}")
            check(fields["dbus"] == "unix:path=/run/dbus/system_bus_socket", f"the D-Bus address set: {first[0]}")
            log = "/tmp/nac-custom/91-one.log"
            check(open(log).read() == "91-one out\n", f"its output in {log}")

            # three saves while a round runs: one more round after it, with the last value; no overlap
            os.remove(ran)
            for value in (True, False, True, False):
                got = api(port, "settings.json", {"app": "wifi", "key": "WIRELESS", "value": value}, "POST")
                check(got and got["data"]["applied"] == "restarting", f"WIRELESS={value}: {got}")
                if value is True and not lines():
                    wait_for(lambda: lines(), 5)   # the first round has started
            check(wait_for(lambda: len(lines()) == 8, 15), f"two rounds: {lines()}")
            time.sleep(2.5)
            got_lines = lines()
            check([x.split(" ")[0] for x in got_lines] == ["91-one-start", "91-one-end", "92-two-start", "92-two-end"] * 2,
                  f"two rounds, never overlapping, no third: {got_lines}")
            check(got_lines[4].split(" ")[1] == "0", f"the second round read the last value: {got_lines[4]}")
        finally:
            p.terminate()
            p.wait(5)
            if saved_dbus is not None:
                os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = saved_dbus
            for name in ("91-one", "92-two"):
                if os.path.exists(f"/tmp/nac-custom/{name}.log"):
                    os.remove(f"/tmp/nac-custom/{name}.log")


def test_nac_page():
    with tempfile.TemporaryDirectory() as www:
        custom = os.path.join(www, "custom")
        os.makedirs(os.path.join(custom, "share", "appserver"))
        page_path = os.path.join(custom, "share", "appserver", "nac-page.js")
        p, port = start(www, "-s", "", "-A", "", "-M", "-C", custom)
        try:
            got = api(port, "nacpage.json")
            check(got == {"ok": False, "error": "no NAC page"}, f"nacpage.json without a page: {got}")
            ws = Ws(port, "/?nacpage=1")
            msgs = ws.all()
            check(len(msgs) == 1 and json.loads(msgs[0]).get("ok") is False and ws.close_code == 1000,
                  f"?nacpage=1 without a page: {msgs} {ws.close_code}")

            page = bytes(random.Random(7).choice(b"abcdefghij;() \n") for _ in range(20000))
            with open(page_path, "wb") as f:
                f.write(page)
            pid = hashlib.sha256(page).hexdigest()[:32]
            got = api(port, "nacpage.json")
            check(got == {"ok": True, "data": {"title": "NAC", "api": 1, "size": len(page), "id": pid}},
                  f"nacpage.json: {got}")

            def fetch(query):
                ws = Ws(port, "/?nacpage=1" + query)
                msgs = ws.all()
                meta = json.loads(msgs[0]) if msgs else {}
                return meta, b"".join(m if isinstance(m, bytes) else m.encode() for m in msgs[1:]), msgs, ws

            meta, data, msgs, ws = fetch("")
            check(meta == {"ok": True, "id": "nac-page", "type": "js", "transfer": "chunks-v1",
                           "totalBytes": len(page), "offset": 0, "bundleId": pid}, f"page metadata: {meta}")
            check(data == page and all(len(m) <= 8192 for m in msgs[1:]) and len(msgs) == 4 and ws.close_code == 1000,
                  f"the page in chunks of at most 8192: {[len(m) for m in msgs]} {ws.close_code}")
            meta, data, _, _ = fetch(f"&offset=12345&bundleId={pid}")
            check(meta.get("offset") == 12345 and data == page[12345:], f"page resumed at 12345: {meta}")
            meta, data, _, _ = fetch("&offset=12345&bundleId=" + "0" * 32)
            check(meta.get("offset") == 0 and data == page, f"another page's ID: from the start: {meta}")
            meta, data, _, _ = fetch(f"&offset=999999&bundleId={pid}")
            check(meta.get("offset") == 0 and data == page, f"offset past the end: from the start: {meta}")
            meta, _, msgs, _ = fetch(f"&offset=x&bundleId={pid}")
            check(meta.get("ok") is False and len(msgs) == 1, f"invalid offset refused: {msgs}")
        finally:
            p.terminate()
            p.wait(5)


def test_cluster_sender():
    with tempfile.TemporaryDirectory() as www:
        sock, conf, sink = (os.path.join(www, n) for n in ("aanav.sock", "aanav.conf", "sink"))
        with open(conf, "w") as f:
            f.write("ENABLED=1\nCLUSTER=0\n")
        p, port = start(www, "-s", "", "-A", sock, "-K", conf, "-y", sink)
        try:
            check(wait_for(lambda: os.path.exists(sock)), "nav socket created")
            turn = {"t": 1, "type": "turn", "road": "Ihász u.", "side": 2, "event": 4, "number": 0,
                    "angle": 0, "imageLen": 0}
            dist = {"t": 2, "type": "distance", "meters": 1200, "seconds": 40, "display": 1200000, "unit": 2}

            # CLUSTER=0: guidance, but nothing goes to the displays
            nav_send(sock, turn)
            nav_send(sock, dist)
            time.sleep(1.5)
            check(sink_calls(sink) == [], "CLUSTER=0: nothing sent")

            # switched on: the turn, then the street name, in two calls (in one call
            # SensorFramework never sends the multi-frame 0x229)
            with open(conf, "w") as f:
                f.write("ENABLED=1\nCLUSTER=1   # on\n")
            check(wait_for(lambda: len(sink_calls(sink)) == 2, 4), "CLUSTER=1: sent")
            calls = sink_calls(sink) + [{}, {}]
            first, street = calls[0], calls[1]
            check(first.get("90") == "01" and first.get("92") == "07" and first.get("97") == "00,14" and
                  first.get("93") == "3f,ff" and first.get("99") == "3f" and "945" not in first,
                  f"0x169 signals alone: {first}")
            name = "49,68,c3,a1,73,7a,20,75,2e,00"  # "Ihász u." in UTF-8, with its 0
            check(set(street) == {"943", "944", "945"} and street["945"] == name and street["943"] == "02" and
                  street["944"] == "01", f"the street name alone, in UTF-8: {street}")

            # the same values again: nothing new
            nav_send(sock, dict(turn, t=3))
            nav_send(sock, dict(dist, t=4))
            time.sleep(1.5)
            check(len(sink_calls(sink)) == 2, "no change: nothing sent")

            # a new distance: only the 0x169 signals
            nav_send(sock, dict(dist, t=5, meters=1100))
            check(wait_for(lambda: len(sink_calls(sink)) == 3, 4), "distance change sent")
            third = (sink_calls(sink) + [{}] * 3)[2]
            check(third.get("97") == "00,13" and "945" not in third, f"only 0x169 for a distance: {third}")

            # a new road: only the street name, with the default replacements (ő -> ö)
            nav_send(sock, dict(turn, t=6, road="Kőér u."))
            check(wait_for(lambda: len(sink_calls(sink)) == 4, 4), "road change sent")
            fourth = (sink_calls(sink) + [{}] * 4)[3]
            check("90" not in fourth and fourth.get("945") == "4b,c3,b6,c3,a9,72,20,75,2e,00",
                  f"only the name, 'Köér u.': {fourth}")

            # STREET_MAP=0: the name again, as it is
            with open(conf, "w") as f:
                f.write("ENABLED=1\nCLUSTER=1\nSTREET_MAP=0\n")
            check(wait_for(lambda: len(sink_calls(sink)) == 5, 4), "map switched off: name sent again")
            fifth = (sink_calls(sink) + [{}] * 5)[4]
            check(fifth.get("945") == "4b,c5,91,c3,a9,72,20,75,2e,00", f"'Kőér u.' as it is: {fifth}")

            # guidance ends (focus released): the inactive values and an empty name, once
            nav_send(sock, {"t": 7, "type": "focus", "mode": 1})
            check(wait_for(lambda: len(sink_calls(sink)) == 7, 4), "end sent")
            calls = sink_calls(sink) + [{}] * 7
            check(calls[5].get("90") == "00" and calls[5].get("92") == "00" and calls[5].get("97") == "1f,ff",
                  f"inactive: {calls[5]}")
            check(calls[6].get("945") == "00" and calls[6].get("944") == "00", f"name cleared: {calls[6]}")
            time.sleep(1.5)
            check(len(sink_calls(sink)) == 7, "after the end: nothing more")

            # guidance again, then switched off while guiding: ended once
            nav_send(sock, dict(turn, t=8))
            nav_send(sock, dict(dist, t=9))
            check(wait_for(lambda: len(sink_calls(sink)) == 9, 4), "guidance again")
            with open(conf, "w") as f:
                f.write("ENABLED=1\nCLUSTER=0  # off again\n")
            check(wait_for(lambda: len(sink_calls(sink)) == 11, 4), "switched off while guiding: ended")
            calls = sink_calls(sink) + [{}] * 11
            check(calls[9].get("90") == "00" and calls[10].get("945") == "00", f"switched off: {calls[9:11]}")
            time.sleep(1.5)
            check(len(sink_calls(sink)) == 11, "switched off: nothing more")

            # a roundabout, 2nd exit at 180 degrees: 0x169 with the roundabout pictogram,
            # then ID_EXPORT_NAV_ZOOM (946-974) with the arrow on segment 8, not NOMRUE
            with open(conf, "w") as f:
                f.write("ENABLED=1\nCLUSTER=1\n")
            nav_send(sock, dict(turn, t=10, road="Route 21", event=13, angle=180, number=2))
            nav_send(sock, dict(dist, t=11, meters=40))
            check(wait_for(lambda: len(sink_calls(sink)) == 13, 4), "roundabout sent")
            calls = sink_calls(sink) + [{}] * 13
            check(calls[11].get("92") == "05" and calls[11].get("90") == "01", f"0x169 roundabout: {calls[11]}")
            zoom = calls[12]
            segments = [zoom.get(str(957 + i)) for i in range(15)]
            check("945" not in zoom and zoom.get("946") == "01" and zoom.get("947") == "01" and
                  zoom.get("948") == "04" and segments == ["00"] * 7 + ["02"] + ["00"] * 7 and
                  zoom.get("972") == "01" and zoom.get("973") == "00" and
                  zoom.get("974") == "52,6f,75,74,65,20,32,31,00", f"the zoom, arrow on segment 8: {zoom}")

            # closer: the zoom again with the new distance
            nav_send(sock, dict(dist, t=12, meters=20))
            check(wait_for(lambda: len(sink_calls(sink)) == 15, 4), "closer: sent")
            calls = sink_calls(sink) + [{}] * 15
            check(calls[13].get("97") == "00,02" and calls[14].get("948") == "02", f"distance: {calls[13:15]}")

            # past it, a normal turn: 0x169, the zoom ended (FIN_CONSIGNE 0), then NOMRUE
            nav_send(sock, dict(turn, t=13, road="Ihász u."))
            nav_send(sock, dict(dist, t=14))
            check(wait_for(lambda: len(sink_calls(sink)) == 18, 4), "after the roundabout: sent")
            calls = sink_calls(sink) + [{}] * 18
            check(calls[15].get("92") == "07", f"0x169 turn right: {calls[15]}")
            check(calls[16].get("947") == "00" and calls[16].get("972") == "00" and calls[16].get("974") == "00" and
                  "945" not in calls[16], f"the zoom ended: {calls[16]}")
            check(calls[17].get("945") == name and "946" not in calls[17], f"NOMRUE again: {calls[17]}")
        finally:
            p.terminate()
            p.wait(5)


def test_cluster_popup_sender():
    with tempfile.TemporaryDirectory() as www:
        sock, conf, sink = (os.path.join(www, n) for n in ("aanav.sock", "aanav.conf", "sink"))
        with open(conf, "w") as f:
            f.write("CLUSTER=1\nQUIET_NAV=0\n")  # the NAC's own navigation writes too: ours is repeated
        p, _ = start(www, "-s", "", "-A", sock, "-K", conf, "-y", sink)
        try:
            check(wait_for(lambda: os.path.exists(sock)), "nav socket created")
            turn = {"type": "turn", "road": "Green Lane", "side": 2, "event": 4, "number": 0, "angle": 0}
            dist = {"type": "distance", "meters": 1001}

            def guidance(meters):
                nav_send(sock, turn)
                nav_send(sock, dict(dist, meters=meters))

            def zooms():
                return [call for call in sink_calls(sink) if call.get("946") == "01"]

            guidance(1001)
            check(wait_for(lambda: len(sink_calls(sink)) >= 2), "base guidance sent")
            check(zooms() == [], "above 1000 m: no preview")
            guidance(1000)
            check(wait_for(lambda: len(zooms()) == 1), "at 1000 m: preview")
            preview = (zooms() + [{}])[0]
            # drawn as a junction (the right exit an arrow, straight on plain), the bar full
            check(preview.get("947") == "01" and preview.get("948") == "13" and preview.get("973") == "00" and
                  preview.get("960") == "02" and preview.get("964") == "01" and preview.get("972") == "00" and
                  all(preview.get(str(949 + i)) == "01" for i in range(8)), f"right-turn preview: {preview}")
            guidance(1000)
            check(wait_for(lambda: len(zooms()) == 2, 6), "preview expires")
            check((zooms() + [{}, {}])[1].get("947") == "00", "preview dismissal sent")

            guidance(401)
            check(wait_for(lambda: any(call.get("97") == "00,10" for call in sink_calls(sink))),
                  "0x169 still tracks the distance between prompts")
            check(len(zooms()) == 2, "401 m: no approach yet")
            guidance(400)
            check(wait_for(lambda: len(zooms()) == 3), "at 400 m: approach")
            approach = (zooms() + [{}] * 3)[2]
            check(approach.get("947") == "01" and approach.get("948") == "10", f"approach zoom: {approach}")

            # standing still: the phone's values stay the same, but the NAC's own navigation may have
            # cleared the MATT, so 0x169 and the pop-up are sent again all the time, in that order
            before, start_at = len(sink_calls(sink, repeats=True)), time.time()
            while time.time() - start_at < 6.5:
                guidance(400)
                time.sleep(0.5)
            again = sink_calls(sink, repeats=True)[before:]
            if "946" in again[0]:
                again = again[1:]
            check(20 <= len(again) <= 28 and all(call.get("97") == "00,10" and call.get("90") == "01" for call in again[::2])
                  and all(call == approach for call in again[1::2]),
                  f"standing still: 0x169 and the same pop-up about twice a second: {len(again)}")

            guidance(20)
            check(wait_for(lambda: len(zooms()) == 4), "approach distance updated")
            bar = (zooms() + [{}] * 4)[3]
            check([bar.get(str(949 + i)) for i in range(8)] == ["00"] * 5 + ["01"] * 3,
                  f"20 m: 3 bar segments lit, the first ones out: {bar}")
            guidance(1500)
            check(wait_for(lambda: len(zooms()) == 5), "same-looking turn with a distance jump dismisses the zoom")
            check((zooms() + [{}] * 5)[4].get("947") == "00", "approach dismissal sent")
            before = len(sink_calls(sink, repeats=True))
            time.sleep(2.5)
            again = sink_calls(sink, repeats=True)[before:]
            check(not [c for c in again if "946" in c], "closed: not repeated")
            check(2 <= len([c for c in again if "90" in c]) <= 4 and len([c for c in again if "943" in c]) >= 2,
                  f"0x169 and the street repeated about once a second: {again}")
            nav_send(sock, {"type": "focus", "mode": 1})
            check(wait_for(lambda: sink_calls(sink)[-1].get("944") == "00"), "ended")
            before = len(sink_calls(sink, repeats=True))
            time.sleep(1.5)
            check(len(sink_calls(sink, repeats=True)) == before, "after the end nothing is repeated")
            mutes = lambda: [line.strip() for line in open(sink) if line.startswith("navmute")]
            check(mutes() == [], "QUIET_NAV=0: the NAC's own navigation is left alone")

            # by default it's kept off the displays while guiding: only changes are sent
            with open(conf, "w") as f:
                f.write("CLUSTER=1\n")
            start_at = time.time()
            while time.time() - start_at < 3:
                guidance(400)
                time.sleep(0.5)
            check(mutes() == ["navmute 1"], f"muted: {mutes()}")
            before, start_at = len(sink_calls(sink, repeats=True)), time.time()
            while time.time() - start_at < 3:
                guidance(400)
                time.sleep(0.5)
            check(len(sink_calls(sink, repeats=True)) == before, "muted: nothing is repeated")
            nav_send(sock, {"type": "focus", "mode": 1})
            check(wait_for(lambda: mutes() == ["navmute 1", "navmute 0"]), f"guidance over: unmuted: {mutes()}")
            with open(sink) as f:
                lines = f.read().splitlines()
            check(lines[-1] == "navmute 0" and " 944:00" in lines[-2], f"after our own end: {lines[-2:]}")
        finally:
            p.terminate()
            p.wait(5)


def test_cluster_lane_sender():
    """Android Auto 1.6 lanes on the MATT, as TomTom's motorway exit (car capture
    2026-12-11): the pop-up, then ID_EXPORT_NAV_LANE with the lanes, CARREFOUR 2
    and PICTO_BIFURCATION 1, and 0x169 without its arrow while they show"""
    with tempfile.TemporaryDirectory() as www:
        sock, conf, sink = (os.path.join(www, n) for n in ("aanav.sock", "aanav.conf", "sink"))
        with open(conf, "w") as f:
            f.write("CLUSTER=1\nQUIET_NAV=0\n")
        p, _ = start(www, "-s", "", "-A", sock, "-K", conf, "-y", sink)
        try:
            check(wait_for(lambda: os.path.exists(sock)), "nav socket created")
            # as the hook sends a 1.6 turn: an off-ramp on the right, the right lane of four
            turn = {"type": "turn", "road": "M0", "side": 2, "event": 8, "number": 0,
                    "angle": 0, "imageLen": 0, "imageSeq": 0, "maneuver": 7, "lanes": "1,1,5*,5"}
            dist = {"type": "distance", "meters": 1001, "seconds": 60, "display": 1000000, "unit": 2,
                    "destMeters": 184497, "destSeconds": 6592, "eta": "3:09"}

            nav_send(sock, turn)
            nav_send(sock, dict(dist, meters=300))
            check(wait_for(lambda: any(call.get("946") == "01" for call in sink_calls(sink))),
                  "a 1.6 turn with lanes: the pop-up")
            lanes = lambda: [call for call in sink_calls(sink) if call.get("919") == "03"]
            check(wait_for(lambda: lanes()), "the lane message")
            lane = lanes()[0]
            check([lane.get(str(920 + i)) for i in range(8)] == ["01", "01", "0b", "0b", "08", "0d", "01", "01"],
                  f"TomTom's four lanes: {lane}")
            check(lane.get("928") == "02" and lane.get("929") == "00" and lane.get("939") == "01" and
                  lane.get("940") == "01", f"CARREFOUR 2 (exit right), no junction view type, exit by right, ongoing: {lane}")
            check(wait_for(lambda: any(call.get("92") == "3f" for call in sink_calls(sink))),
                  "0x169 without its arrow while the lanes show")
            before = len(sink_calls(sink, repeats=True))
            time.sleep(3.2)
            again = sink_calls(sink, repeats=True)[before:]
            check(len(again) >= 8 and all(call == lane or call.get("92") == "3f" for call in again),
                  f"lanes: their frame and 0x169 are repeated, no zoom: {again}")
            zooms = len([c for c in sink_calls(sink, repeats=True) if "946" in c])
            nav_send(sock, turn)
            nav_send(sock, dict(dist, meters=100))
            check(wait_for(lambda: lanes()[-1].get("938") == "0a"), f"closer: the lanes' distance {lanes()[-1]}")
            check(len([c for c in sink_calls(sink, repeats=True) if "946" in c]) == zooms,
                  "and no zoom, which would take their place on the MATT")
            nav_send(sock, dict(turn, lanes=""))
            check(wait_for(lambda: sink_calls(sink)[-1].get("940") == "00" and
                           [c for c in sink_calls(sink) if "946" in c][-1].get("948") == "0a"),
                  "the lanes gone: the zoom again, at its distance")
            nav_send(sock, turn)
            text = lambda data: ",".join(f"{c:02x}" for c in data)

            def shown(exit_name, sign):
                """Guiding goes on (a turn expires after 5 s) until the lanes have these texts"""
                nav_send(sock, turn)
                nav_send(sock, dict(dist, meters=300))
                last = lanes()[-1]
                return last.get("941") == text(exit_name.ljust(16, b"\0")) and last.get("942") == text(sign + b"\0")

            check(lane.get("941") == text(bytes(16)) and lane.get("942") == "00", f"no texts by default: {lane}")
            with open(conf, "w") as f:
                f.write("CLUSTER=1\nLANE_TEXT=1\n")
            check(wait_for(lambda: shown(b"184 km 3:09", b"M0")), f"LANE_TEXT=1: both texts: {lanes()[-1]}")
            with open(conf, "w") as f:
                f.write("CLUSTER=1\nLANE_TEXT=0\n\n")
            check(wait_for(lambda: shown(b"", b"")), "and off again")

            # LANE_TEST: the MATT's pictures, once nothing guides
            nav_send(sock, {"type": "focus", "mode": 1})
            cleared = lambda: (([{}] + [c for c in sink_calls(sink) if "943" in c])[-1].get("944") == "00" and
                               lanes()[-1].get("940") == "00")
            check(wait_for(cleared), "guidance ended")
            with open(conf, "w") as f:
                f.write("CLUSTER=1\nLANE_TEST=1\n")
            check(wait_for(lambda: lanes()[-1].get("928") == "02" and
                           lanes()[-1].get("942") == text(b"Picture 2\0"), 12), f"picture 2: {lanes()[-1]}")
            with open(conf, "w") as f:
                f.write("CLUSTER=1\nLANE_TEST=0\n\n")
            check(wait_for(cleared), "switched off: cleared")
        finally:
            p.terminate()
            p.wait(5)


main()
test_keeping_the_copy()
test_car_data()
test_resume()
test_relay()
test_refresh_wait()
test_bridge_down_is_remembered()
test_large_relay()
test_navigation()
test_navturn()
test_media()
test_settings()
test_logcopy()
test_dltlog()
test_appservice_settings()
test_speedlimit_settings()
test_settings_restart()
test_nac_page()
test_phone_page()
test_cluster_sender()
test_cluster_popup_sender()
test_cluster_lane_sender()
if failures:
    print(f"{len(failures)} appserver test(s) failed")
    sys.exit(1)
print("appserver tests passed")
