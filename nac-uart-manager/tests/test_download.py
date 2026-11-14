"""NetcatTransfer.receive_file against a local socket standing in for the
NAC's `busybox nc -l -p PORT < file`."""

from __future__ import annotations

import hashlib
import socket
import threading

import pytest

from nac_manager.models import CommandResult
from nac_manager.transfers.netcat import NetcatTransfer, TransferError

DATA = bytes(range(256)) * 4000  # ~1 MB


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeNac:
    """Answers the UART commands receive_file sends; `nc -l` starts a real
    listener on 127.0.0.1 that sends `payload` and closes, like BusyBox nc."""

    def __init__(self, data: bytes, payload: bytes | None = None, sha: str | None = None) -> None:
        self.data = data
        self.payload = data if payload is None else payload
        self.sha = hashlib.sha256(data).hexdigest() if sha is None else sha
        self.killed: list[str] = []

    def _serve(self, srv: socket.socket) -> None:
        conn, _ = srv.accept()
        with conn:
            conn.sendall(self.payload)
            conn.shutdown(socket.SHUT_WR)
        srv.close()

    def run(self, cmd: str, timeout: float = 10.0) -> CommandResult:
        if cmd.startswith("wc -c"):
            return CommandResult(cmd, 0, str(len(self.data)))
        if "sha256sum" in cmd:
            return CommandResult(cmd, 0, f"{self.sha}  /x")
        if cmd.startswith("kill"):
            self.killed.append(cmd)
        return CommandResult(cmd, 0, "")

    def run_background(self, cmd: str, timeout: float = 5.0) -> CommandResult:
        port = int(cmd.split("-p ")[1].split()[0])
        srv = socket.socket()
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        threading.Thread(target=self._serve, args=(srv,), daemon=True).start()
        return CommandResult(cmd, 0, "4242")


def test_receive_file_verifies_and_writes(tmp_path):
    nac = FakeNac(DATA)
    dest = tmp_path / "out.bin"
    seen = []
    p = NetcatTransfer(nac).receive_file("/usr/lib/x", dest, "127.0.0.1", _free_port(),  # type: ignore[arg-type]
                                         progress_cb=lambda pr: seen.append(pr.sent_bytes))
    assert dest.read_bytes() == DATA
    assert p.verified and p.local_hash == p.remote_hash
    assert seen and seen[-1] == len(DATA)
    assert nac.killed  # listener cleaned up
    assert not (tmp_path / "out.bin.part").exists()


def test_receive_file_rejects_corrupt_data(tmp_path):
    nac = FakeNac(DATA, payload=DATA[:-1] + b"\x00")
    dest = tmp_path / "out.bin"
    with pytest.raises(TransferError, match="SHA-256 mismatch"):
        NetcatTransfer(nac).receive_file("/x", dest, "127.0.0.1", _free_port())  # type: ignore[arg-type]
    assert not dest.exists() and not (tmp_path / "out.bin.part").exists()


def test_receive_file_rejects_short_data(tmp_path):
    nac = FakeNac(DATA, payload=DATA[:1000])
    with pytest.raises(TransferError, match="Size mismatch"):
        NetcatTransfer(nac).receive_file("/x", tmp_path / "o", "127.0.0.1", _free_port())  # type: ignore[arg-type]


def test_dropbear_copy_skipped_when_same_binary_on_nac(tmp_path):
    import nac_manager.app  # noqa: F401  (registers actions)
    from nac_manager.actions.registry import get_action
    from nac_manager.models import ActionStatus, JournalEntry

    binary = tmp_path / "dropbearmulti"
    binary.write_bytes(b"dropbear!")
    sha = hashlib.sha256(b"dropbear!").hexdigest()

    class Nac:
        log: list[str] = []

        def run(self, cmd: str, timeout: float = 10.0) -> CommandResult:
            self.log.append(cmd)
            if "sha256sum" in cmd:
                return CommandResult(cmd, 0, f"{sha}  /tmp/ssh/dropbearmulti")
            return CommandResult(cmd, 0, "dropbear dropbearkey scp dbclient")

    nac = Nac()
    entry = get_action("transfer_dropbear", nac).apply(  # type: ignore[arg-type]
        JournalEntry(), local_path=str(binary), nac_ip="127.0.0.1", source_ip="127.0.0.2")
    assert entry.status == ActionStatus.VERIFIED, entry.error
    assert "skipped" in entry.after_state["copy"]
    assert not any("iptables" in c or " nc " in c for c in nac.log)  # no port opened, no transfer
    assert any("ln -sf dropbearmulti dropbear" in c for c in nac.log)
