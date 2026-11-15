"""Permanent Dropbear SSH: files on the NAC's writable flash, started at boot.

Layout on the NAC:

    /Data/mnt-wt/ssh/                 dropbearmulti, applet links, hostkey,
                                      session.sh (writable ubifs, survives reboots)
    /tmp/ssh -> /Data/mnt-wt/ssh      the bundled dropbearmulti and the session
                                      wrapper use /tmp/ssh paths (compiled-in
                                      PATH, SFTP server, see actions/services.py),
                                      so the link keeps all of that, and the SCP
                                      fix-ups, working unchanged
    /Data/mnt-wt/custom/start.sh      boot runner: runs start.d/*.sh once
    /Data/mnt-wt/custom/start.d/50-ssh.sh   links, host key, firewall, dropbear

The only change on the read-only root filesystem is the boot hook,
nac-custom.service plus its link in lazy.target.wants, which runs the
runner after the NAC's own firewall is loaded (iptables.service). Other
custom services can add their own start.d scripts.
"""

from __future__ import annotations

from dataclasses import dataclass

from nac_manager.shell.quoting import shell_quote

RUNNER_MARK = "# nac-custom runner"
DROPIN_MARK = "# Permanent SSH, installed by nac-uart-manager"


@dataclass(frozen=True)
class Layout:
    persist: str = "/Data/mnt-wt/ssh"
    link: str = "/tmp/ssh"
    custom: str = "/Data/mnt-wt/custom"
    unit: str = "/etc/systemd/system/nac-custom.service"
    wants: str = "/etc/systemd/system/lazy.target.wants/nac-custom.service"
    logs: str = "/tmp/nac-custom"

    @property
    def start_d(self) -> str:
        return f"{self.custom}/start.d"

    @property
    def runner(self) -> str:
        return f"{self.custom}/start.sh"

    @property
    def dropin(self) -> str:
        return f"{self.start_d}/50-ssh.sh"

    @property
    def disabled(self) -> str:
        return f"{self.custom}/disabled"


NAC = Layout()


# BusyBox's line editor on the serial console takes at most 1024 bytes per
# line; a longer command is cut off and the shell waits for the rest of it.
# Keep every command (plus the runner's framing) well below that.
CHUNK = 500


def write_file_commands(path: str, lines: list[str], mode: str = "644") -> list[str]:
    """Commands writing *lines* to *path*: appended to path.tmp in chunks of
    at most ~CHUNK bytes, then chmod and mv into place (atomic)."""
    tmp = shell_quote(path + ".tmp")
    chunks: list[list[str]] = [[]]
    for line in (shell_quote(line) for line in lines):
        if chunks[-1] and sum(len(q) + 1 for q in chunks[-1]) + len(line) > CHUNK:
            chunks.append([])
        chunks[-1].append(line)
    cmds = [f"printf '%s\\n' {' '.join(c)} {'>' if i == 0 else '>>'} {tmp}" for i, c in enumerate(chunks)]
    cmds.append(f"chmod {mode} {tmp} && mv {tmp} {shell_quote(path)}")
    return cmds


ROOT_RC = "ROOTFS_RC="
ROOT_STILL_RW = "ROOTFS_STILL_RW"


def on_root_rw(body: str) -> str:
    """Run *body* with / remounted read-write, then read-only again.

    Prints ROOTFS_RC=<rc of body> (never exits: on the UART this is the
    console's own shell), and ROOTFS_STILL_RW if / couldn't go back to
    read-only (it is mounted read-only again at the next boot anyway).
    """
    return (f"if mount -o remount,rw /; then {{ {body}; }}; rc=$?; sync; "
            f"mount -o remount,ro / || echo {ROOT_STILL_RW}; else rc=98; fi; echo {ROOT_RC}$rc")


def root_rc(output: str) -> int | None:
    for line in output.splitlines():
        if line.startswith(ROOT_RC):
            try:
                return int(line[len(ROOT_RC):])
            except ValueError:
                return None
    return None


# --- the boot hook ---------------------------------------------------------------

def unit_lines(lay: Layout = NAC) -> list[str]:
    return [
        "[Unit]",
        f"Description=Custom start-up scripts {lay.start_d} (nac-uart-manager)",
        f"ConditionPathExists={lay.runner}",
        f"ConditionPathExists=!{lay.disabled}",
        "After=unfocussed.target iptables.service",
        "",
        "[Service]",
        "Type=oneshot",
        "RemainAfterExit=yes",
        "TimeoutStartSec=30",
        f"ExecStart=/bin/sh {lay.runner}",
        "",
        "[Install]",
        "WantedBy=lazy.target",
    ]


def runner_lines(lay: Layout = NAC) -> list[str]:
    return [
        "#!/bin/sh",
        f"{RUNNER_MARK}: runs {lay.start_d}/*.sh once at boot (nac-custom.service),",
        f"# in name order, in the background, each logged to {lay.logs}/<name>.log.",
        f"# Delete a script to stop it; create {lay.disabled} to skip them all.",
        f"mkdir -p {lay.logs}",
        f"for f in {lay.start_d}/*.sh; do",
        '  [ -f "$f" ] || continue',
        '  n=$(basename "$f" .sh)',
        f'  echo "$(date) $n" >> {lay.logs}/boot.log',
        f'  sh "$f" > "{lay.logs}/$n.log" 2>&1 < /dev/null &',
        "done",
    ]


def unit_sha256(lay: Layout = NAC) -> str:
    import hashlib
    return hashlib.sha256(("\n".join(unit_lines(lay)) + "\n").encode()).hexdigest()


def hook_commands(lay: Layout = NAC) -> list[str]:
    """Install the runner and the systemd unit, touching the root filesystem
    only when the unit isn't already this one. Separate commands, each well
    under the console's line limit.

    An earlier start.sh that isn't the runner is kept as start.d/10-start.sh.
    The last command prints HOOK_UNIT=same, or ROOTFS_RC=.. and HOOK_UNIT=changed.
    """
    runner = shell_quote(lay.runner)
    unit, wants = shell_quote(lay.unit), shell_quote(lay.wants)
    # The unit is written on the writable volume first; the root filesystem
    # is only open for one short cp/mv/ln, and only if the unit differs.
    staged = lay.custom + "/.nac-custom.service.new"
    script = lay.custom + "/.install-hook.sh"
    q_staged = shell_quote(staged)
    unit_tmp = shell_quote(lay.unit + ".tmp")
    want = unit_sha256(lay)
    install_lines = [
        f"S={q_staged}",
        f'[ "$(sha256sum "$S" | cut -c1-64)" = {want} ] || {{ echo HOOK_STAGED_BAD; exit 1; }}',
        f'if [ "$(sha256sum {unit} 2>/dev/null | cut -c1-64)" = {want} ] && [ -L {wants} ]; then',
        "  echo HOOK_UNIT=same; exit 0",
        "fi",
        on_root_rw(f'cp "$S" {unit_tmp} && chmod 644 {unit_tmp} && mv {unit_tmp} {unit} && ln -sf {unit} {wants}'),
        "systemctl daemon-reload",
        "echo HOOK_UNIT=changed",
    ]
    return [
        f"mkdir -p {shell_quote(lay.start_d)} && "
        f"{{ [ ! -f {runner} ] || grep -q {shell_quote(RUNNER_MARK)} {runner} || "
        f"mv {runner} {shell_quote(lay.start_d + '/10-start.sh')}; }}",
        *write_file_commands(lay.runner, runner_lines(lay), "755"),
        *write_file_commands(staged, unit_lines(lay)),
        *write_file_commands(script, install_lines, "755"),
        f"sh {shell_quote(script)}; rm -f {shell_quote(script)} {q_staged}",
    ]


def remove_hook_command(lay: Layout = NAC) -> str:
    """Remove the unit (and the runner, if no start.d scripts are left)."""
    return "; ".join([
        on_root_rw(f"rm -f {shell_quote(lay.wants)} {shell_quote(lay.unit)}"),
        "systemctl daemon-reload",
        (f"if ls {shell_quote(lay.start_d)}/*.sh >/dev/null 2>&1; then echo HOOK_SCRIPTS_LEFT; "
         f"else rm -rf {shell_quote(lay.custom)}; fi"),
    ])


# --- SSH ---------------------------------------------------------------------------

def firewall_commands(add: bool = True) -> list[str]:
    """Allow $PORT from any address ($IFACE, if set: only on that interface).
    INPUT and OUTPUT both default to DROP on the NAC. Idempotent, both ways."""
    iface = '${IFACE:+-%s $IFACE}'
    rules = {
        "INPUT": f"{iface % 'i'} -p tcp --dport $PORT -j ACCEPT",
        "OUTPUT": f"{iface % 'o'} -p tcp --sport $PORT -j ACCEPT",
    }
    if add:
        return [f"iptables -C {c} {r} 2>/dev/null || iptables -I {c} 1 {r}" for c, r in rules.items()]
    return [f"while iptables -C {c} {r} 2>/dev/null; do iptables -D {c} {r}; done" for c, r in rules.items()]


def dropin_lines(port: int, iface: str = "", lay: Layout = NAC) -> list[str]:
    from nac_manager.actions.services import (
        DROPBEAR_PID,
        SESSION_SCRIPT,
        StartDropbear,
    )
    link = lay.link
    return [
        "#!/bin/sh",
        f"{DROPIN_MARK} (Tasks > Enable SSH access,",
        "# 'Keep after reboot'). Remove it with Tasks > Remove permanent SSH.",
        "# Root with a blank password, from any address (IFACE empty) or only on IFACE.",
        f"PORT={int(port)}",
        f"IFACE={shell_quote(iface)}",
        f"P={lay.persist}",
        '[ -x "$P/dropbearmulti" ] || { echo "$P/dropbearmulti missing"; exit 1; }',
        f"# dropbearmulti and the session wrapper use {link} paths",
        f'[ -L {link} ] || {{ rm -rf {link}; ln -s "$P" {link}; }}',
        f"ln -sf {link}/scp /tmp/scp",
        'for a in dropbear dropbearkey scp dbclient; do [ -e "$P/$a" ] || ln -s dropbearmulti "$P/$a"; done',
        '[ -f "$P/hostkey" ] || "$P/dropbearkey" -t ed25519 -f "$P/hostkey"',
        f"[ -f {SESSION_SCRIPT} ] || {{ {StartDropbear._session_script_command()}; }}",
        *firewall_commands(add=True),
        f"p=$(cat {DROPBEAR_PID} 2>/dev/null)",
        'if [ -n "$p" ] && grep -q dropbear /proc/$p/cmdline 2>/dev/null; then echo "already running ($p)"; exit 0; fi',
        StartDropbear._start_command(port).replace(f"-p {port} ", "-p $PORT "),
        'echo "dropbear started (rc=$?)"',
    ]


def storage_command(permanent: bool, lay: Layout = NAC) -> str:
    """Make /tmp/ssh the permanent folder (moving what's there into it), or
    check that it isn't one when SSH is set up for this boot only.

    Prints STORAGE=permanent|tmp, or STORAGE=installed when permanent SSH is
    installed but *permanent* is False.
    """
    link, p = shell_quote(lay.link), shell_quote(lay.persist)
    if permanent:
        return (f"mkdir -p {p} && "
                f"if [ -L {link} ]; then [ \"$(readlink {link})\" = {p} ] || {{ rm {link} && ln -s {p} {link}; }}; "
                f"elif [ -d {link} ]; then cp -a {link}/. {p}/ && rm -rf {link} && ln -s {p} {link}; "
                f"else ln -s {p} {link}; fi && echo STORAGE=permanent")
    return (f"if [ -L {link} ] && [ -f {shell_quote(lay.dropin)} ]; then echo STORAGE=installed; "
            f"elif [ -L {link} ]; then rm {link} && mkdir -p {link} && echo STORAGE=tmp; "
            f"else mkdir -p {link} && echo STORAGE=tmp; fi")


def remove_ssh_commands(lay: Layout = NAC) -> list[str]:
    """Stop the server, close the port the drop-in opened, delete the files.
    Each command stands alone. Prints STOPPED=<pid>, CLOSED=<port>, REMOVED."""
    from nac_manager.actions.services import DROPBEAR_PID
    d, link, p = shell_quote(lay.dropin), shell_quote(lay.link), shell_quote(lay.persist)
    return [
        "; ".join([
            "PORT=; IFACE=",
            f"[ -f {d} ] && eval \"$(grep -E '^(PORT|IFACE)=' {d})\"",
            f'if [ -n "$PORT" ]; then {"; ".join(firewall_commands(add=False))}; echo CLOSED=$PORT; fi',
        ]),
        "; ".join([
            f"pid=$(cat {DROPBEAR_PID} 2>/dev/null)",
            'if [ -n "$pid" ] && grep -q dropbear /proc/$pid/cmdline 2>/dev/null; then kill $pid; echo STOPPED=$pid; fi',
        ]),
        "; ".join([
            f"rm -f {d}",
            f"if [ -L {link} ]; then rm -f {link}; fi",
            "if [ -L /tmp/scp ]; then rm -f /tmp/scp; fi",
            f"rm -rf {p}",
            "echo REMOVED",
        ]),
    ]
