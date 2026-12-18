"""The ELM327 websocket setting of the app service (nac_manager.appserver)."""

from __future__ import annotations

import pytest

from nac_manager import appserver as asv


def test_parse_websocket():
    assert asv.parse_websocket("") == (None, "")
    assert asv.parse_websocket("ELM_WS=18302\nELM_ADDRESS=00:1D:A5:06:58:A8\n") == (18302, "00:1D:A5:06:58:A8")
    assert asv.parse_websocket("ELM_ADDRESS=00:1D:A5:06:58:A8\n") == (None, "00:1D:A5:06:58:A8")


def test_ports():
    assert asv.valid_websocket_port(18302)
    for port in (80, 1023, 18300, 18301, 18303, 18304, 70000):
        assert not asv.valid_websocket_port(port)
    with pytest.raises(ValueError):
        asv.websocket_set_command(18300)


def test_set_command_closes_the_old_port_and_keeps_other_lines():
    on = asv.websocket_set_command(18302)
    assert "iptables -D INPUT -p tcp --dport \"$old\"" in on and "iptables -D OUTPUT -p tcp --sport \"$old\"" in on
    assert "grep -v '^websocket='" in on and "echo websocket=18302" in on and "address=" not in on
    off = asv.websocket_set_command(None)
    assert "echo websocket" not in off and "ELM_WS_SET" in off
    with_adapter = asv.websocket_set_command(18302, "00:1D:A5:06:58:A8")
    assert "^websocket=\\|^address=" in with_adapter and "echo address=00:1D:A5:06:58:A8" in with_adapter


def test_start_script_reads_the_setting():
    from nac_manager import remote_files
    script = remote_files.read(asv.START).decode()
    assert "\r" not in script
    assert 'exec "$B" -w "$W" -p "$PIDFILE" -W "$PHONE_PORT" -E auto -D "$PORT"' in script
    assert "iptables -w -I INPUT 1 -p tcp --dport \"$PORT\" -j ACCEPT" in script
