"""Permanent Dropbear SSH: files on the NAC's writable flash, started at boot.

Layout on the NAC (the scripts are in nac_files/, at these paths):

    /Data/mnt-wt/ssh/                 dropbearmulti, applet links, hostkey,
                                      session.sh, ssh.conf (PORT, IFACE)
    /tmp/ssh -> /Data/mnt-wt/ssh      the bundled dropbearmulti and the session
                                      wrapper use /tmp/ssh paths (compiled-in
                                      PATH, SFTP server, see actions/services.py),
                                      so the link keeps all of that, and the SCP
                                      fix-ups, working unchanged
    /Data/mnt-wt/custom/start.sh      boot runner: runs start.d/*.sh once
    /Data/mnt-wt/custom/start.d/50-ssh.sh   links, host key, firewall, dropbear

The only change on the read-only root filesystem is the boot hook,
/etc/systemd/system/nac-custom.service plus its link in lazy.target.wants,
which runs the runner after the NAC's own firewall is loaded
(iptables.service). Other custom services can add their own start.d
scripts.
"""

from __future__ import annotations

from dataclasses import dataclass

from nac_manager.shell.quoting import shell_quote

RUNNER_MARK = "# nac-custom runner"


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

    @property
    def conf(self) -> str:
        return f"{self.persist}/ssh.conf"

    @property
    def staged_unit(self) -> str:
        """The unit is copied here first (writable), then into the root fs."""
        return f"{self.custom}/.nac-custom.service.new"


NAC = Layout()


def ssh_conf(port: int, iface: str = "") -> bytes:
    """/Data/mnt-wt/ssh/ssh.conf, read by 50-ssh.sh."""
    return (f"# SSH settings, read by start.d/50-ssh.sh at boot (nac-uart-manager)\n"
            f"PORT={int(port)}\nIFACE={shell_quote(iface)}\n").encode()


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

def keep_old_runner_command(lay: Layout = NAC) -> str:
    """Before the runner is copied: an earlier start.sh that isn't the runner
    is kept as start.d/10-start.sh, so whatever it started still starts."""
    runner = shell_quote(lay.runner)
    return (f"mkdir -p {shell_quote(lay.start_d)} && "
            f"{{ [ ! -f {runner} ] || grep -q {shell_quote(RUNNER_MARK)} {runner} || "
            f"mv {runner} {shell_quote(lay.start_d + '/10-start.sh')}; }}")


def install_unit_command(lay: Layout = NAC) -> str:
    """Move the staged unit into the root fs, unless it's already there.
    Prints HOOK_UNIT=same, or ROOTFS_RC=.. and HOOK_UNIT=changed."""
    s, u, w = shell_quote(lay.staged_unit), shell_quote(lay.unit), shell_quote(lay.wants)
    t = shell_quote(lay.unit + ".tmp")
    return (f'if [ "$(sha256sum < {s})" = "$(sha256sum 2>/dev/null < {u})" ] && [ -L {w} ]; '
            f"then echo HOOK_UNIT=same; else "
            f"{on_root_rw(f'cp {s} {t} && chmod 644 {t} && mv {t} {u} && ln -sf {u} {w}')}; "
            f"systemctl daemon-reload; echo HOOK_UNIT=changed; fi; rm -f {s}")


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
    Same rules as 50-ssh.sh. Idempotent, both ways."""
    iface = '${IFACE:+-%s $IFACE}'
    rules = {
        "INPUT": f"{iface % 'i'} -p tcp --dport $PORT -j ACCEPT",
        "OUTPUT": f"{iface % 'o'} -p tcp --sport $PORT -j ACCEPT",
    }
    if add:
        return [f"iptables -C {c} {r} 2>/dev/null || iptables -I {c} 1 {r}" for c, r in rules.items()]
    return [f"while iptables -C {c} {r} 2>/dev/null; do iptables -D {c} {r}; done" for c, r in rules.items()]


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
    """Stop the server, close the port 50-ssh.sh opened, delete the files.
    Each command stands alone. Prints CLOSED=<port>, STOPPED=<pid>, REMOVED."""
    from nac_manager.actions.services import DROPBEAR_PID
    d, c = shell_quote(lay.dropin), shell_quote(lay.conf)
    link, p = shell_quote(lay.link), shell_quote(lay.persist)
    return [
        "; ".join([
            "PORT=; IFACE=",
            # ssh.conf; installs before it existed had PORT=/IFACE= in the script
            f"if [ -f {c} ]; then . {c}; elif [ -f {d} ]; then eval \"$(grep -E '^(PORT|IFACE)=' {d})\"; fi",
            f'if [ -n "$PORT" ]; then {"; ".join(firewall_commands(add=False))}; echo CLOSED=$PORT; fi',
        ]),
        "; ".join([
            f"pid=$(cat {DROPBEAR_PID} 2>/dev/null)",
            'if [ -n "$pid" ] && grep -q dropbear /proc/$pid/cmdline 2>/dev/null; then kill $pid; echo STOPPED=$pid; fi',
        ]),
        "; ".join([
            f"rm -f {d} {d}.bak",
            f"if [ -L {link} ]; then rm -f {link}; fi",
            "if [ -L /tmp/scp ]; then rm -f /tmp/scp; fi",
            f"rm -rf {p}",
            "echo REMOVED",
        ]),
    ]


# --- status ------------------------------------------------------------------------

@dataclass
class PermanentSshStatus:
    installed: bool = False  # the start-up script is there
    hook: bool = False  # nac-custom.service is installed and enabled
    port: int | None = None
    interface: str = ""

    def describe(self) -> str:
        if not self.installed:
            return "not installed" + (" (boot hook installed)" if self.hook else "")
        where = f"only on {self.interface}" if self.interface else "any address"
        text = f"enabled, port {self.port or '?'}, {where}"
        return text if self.hook else text + " - boot hook MISSING, won't start at boot"


def status_command(lay: Layout = NAC) -> str:
    d, c = shell_quote(lay.dropin), shell_quote(lay.conf)
    return (f"[ -f {d} ] && echo PSSH_DROPIN; "
            f"[ -f {shell_quote(lay.unit)} ] && [ -L {shell_quote(lay.wants)} ] && echo PSSH_HOOK; "
            f"PORT=; IFACE=; if [ -f {c} ]; then . {c}; elif [ -f {d} ]; then "
            f"eval \"$(grep -E '^(PORT|IFACE)=' {d})\"; fi; echo \"PSSH_PORT=$PORT\"; echo \"PSSH_IFACE=$IFACE\"")


def parse_status(output: str) -> PermanentSshStatus:
    lines = output.splitlines()
    values = dict(line.split("=", 1) for line in lines if line.startswith(("PSSH_PORT=", "PSSH_IFACE=")))
    port = values.get("PSSH_PORT", "").strip()
    return PermanentSshStatus(
        installed="PSSH_DROPIN" in lines,
        hook="PSSH_HOOK" in lines,
        port=int(port) if port.isdigit() else None,
        interface=values.get("PSSH_IFACE", "").strip(),
    )
