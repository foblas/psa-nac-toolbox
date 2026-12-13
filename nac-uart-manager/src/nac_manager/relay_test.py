"""`nac-manager relay-test`: try a WebSocket relay step by step and log it all.

For when the relay accepts the connection but the shell doesn't work: shows
whether the relay is alive, whether a shell on the NAC answers (to binary or to
text messages), whether bytes get lost, and whether a second connection works
too. Nothing is changed on the NAC.
"""

from __future__ import annotations

import time
from typing import Callable

from nac_manager.relay_log import RelayLog
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.ws_shell import WsShellTransport

# $((6*7)): only a shell prints relay42, an echo shows the line as it was sent
COMMAND = b"echo relay$((6*7))\n"
COMMANDS = ["id", "uname -a", "echo \"shell $$, parent $PPID\"", "ls -l /proc/$$/fd",
            "ps | grep -E 'sh|nc' | head -n 30", "nac_no_such_command", "netstat -tn"]
LINES = 2000


def run_relay_test(url: str, log_dir: str, out: Callable[[str], None] = print, wait: float = 3.0,
                   sync_timeout: float = 20.0) -> bool:
    """True if the manager can work over this relay."""
    log = RelayLog(log_dir)

    def say(text: str) -> None:
        log.note(text)
        out(text)

    t = WsShellTransport(url, log=log)

    def listen(seconds: float) -> bytes:
        """What arrives in *seconds*, or until it has been quiet for 1 s."""
        data = b""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            chunk = t.read(65536, timeout=min(left, 1.0) if data else left)
            if not chunk:
                break
            data += chunk
        return data

    def attempt(title: str, step: Callable[[], bytes]) -> bytes:
        """Run *step*, on a new connection if the relay closed the last one."""
        log.note(f"=== {title}")
        data = b""
        try:
            if not t.is_open():
                t.open()
            data = step()
            result = repr(data[:200]) if data else "nothing came back"
        except OSError as e:
            result = f"FAILED: {e}"
        say(f"{title}: {result}")
        return data

    ok = False
    say(f"Testing {t.url}")
    try:
        try:
            t.open()
        except OSError as e:
            say(f"Could not connect: {e}")
            return False
        say("Connected")
        attempt("Listening, nothing sent", lambda: listen(wait))

        def ping() -> bytes:
            t.ping(b"nac")
            return listen(1.0)

        attempt("WebSocket ping (the pong is only in the log)", ping)

        def send(text: bool) -> bytes:
            t.flush_input()
            t.write(COMMAND, text=text)
            return listen(wait)

        attempt("A command as a binary message", lambda: send(False))
        attempt("A command as a text message", lambda: send(True))

        def manager_connects() -> CommandRunner | None:
            try:
                if not t.is_open():
                    t.open()
                runner = CommandRunner(t)
                synced = runner.sync_prompt(timeout=sync_timeout)
            except OSError as e:
                say(f"FAILED: {e}")
                return None
            say(f"The manager's own check: {'the shell answers' if synced else 'no answer from a shell'}")
            return runner if synced else None

        runner = manager_connects()
        if runner:
            try:
                for command in COMMANDS:
                    r = runner.run(command, timeout=5.0)
                    say(f"$ {command}  -> exit code {r.exit_code}{', timed out' if r.timed_out else ''}\n{r.stdout}")
                got: list[str] = []
                r = runner.run_streaming(f"i=0; while [ $i -lt {LINES} ]; do echo line$i; i=$((i+1)); done",
                                         got.extend)
                complete = r.exit_code == 0 and got == [f"line{i}" for i in range(LINES)]
                say(f"Long output: {len(got)} of {LINES} lines, {'complete' if complete else 'DAMAGED'}")
                payload = "x" * 900
                sent = sum(runner.run(f"echo {payload}").stdout == payload for _ in range(20))
                say(f"Long commands: {sent} of 20 arrived")
                say("Connecting again:")
                t.close()
                ok = manager_connects() is not None and complete and sent == 20
            except OSError as e:
                say(f"FAILED: {e}")
        say("Result: " + ("the manager can use this relay" if ok else "the manager can NOT use this relay"))
        return ok
    finally:
        t.close()
        log.close()
        out(f"Log: {log.path.resolve()}")
