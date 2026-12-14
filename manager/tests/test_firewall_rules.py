"""Firewall port-rule handling against a fake iptables that, like the real
one, prints rules in canonical form (`-s ip/32`, `-m tcp`, reordered)."""

from __future__ import annotations

import nac_manager.app  # noqa: F401  (registers actions)
from nac_manager.actions.firewall import (
    TemporaryPortRule,
    port_rule_matches,
    present_port_rules,
)
from nac_manager.actions.registry import get_action
from nac_manager.models import ActionStatus, CommandResult, JournalEntry

IFACE, PC, PORT = "unifi0", "192.168.100.3", 2222


def _canonical(chain: str, spec: str) -> str:
    t = spec.split()
    f = {t[i]: t[i + 1] for i in range(0, len(t) - 1) if t[i].startswith("-") and not t[i + 1].startswith("-")}
    if chain == "INPUT":
        return f"-A INPUT -s {f['-s']}/32 -i {f['-i']} -p tcp -m tcp --dport {f['--dport']} -j {f['-j']}"
    return f"-A OUTPUT -d {f['-d']}/32 -o {f['-o']} -p tcp -m tcp --sport {f['--sport']} -j {f['-j']}"


class FakeIptables:
    """Stands in for CommandRunner; keeps rules per chain in canonical form."""

    def __init__(self, fail_on: str = "") -> None:
        self.rules: dict[str, list[str]] = {
            "INPUT": ["-A INPUT -p udp -m udp --sport 67:68 --dport 67:68 -j ACCEPT"],
            "OUTPUT": [],
        }
        self.log: list[str] = []
        self.fail_on = fail_on

    def run(self, cmd: str, timeout: float = 10.0) -> CommandResult:
        self.log.append(cmd)
        parts = cmd.split(maxsplit=3)
        ok, out = True, ""
        if self.fail_on and self.fail_on in cmd:
            ok, out = False, "iptables: simulated failure"
        elif parts[1] == "-S":
            chains = [parts[2]] if len(parts) > 2 else ["INPUT", "OUTPUT"]
            out = "\n".join([f"-P {c} DROP" for c in chains] + [r for c in chains for r in self.rules[c]])
        elif parts[1] == "-I":
            chain, spec = parts[2], cmd.split(" 1 ", 1)[1]
            self.rules[chain].insert(0, _canonical(chain, spec))
        elif parts[1] == "-D":
            chain, spec = parts[2], parts[3]
            rule = _canonical(chain, spec)
            if rule in self.rules[chain]:
                self.rules[chain].remove(rule)
            else:
                ok, out = False, "iptables: Bad rule (does a matching rule exist in that chain?)."
        return CommandResult(command=cmd, exit_code=0 if ok else 1, stdout=out)

    def count(self, chain: str) -> int:
        return sum(port_rule_matches(r, chain, IFACE, PC, PORT) for r in self.rules[chain])


def _add(fake: FakeIptables) -> JournalEntry:
    action = get_action("fw_add_port", fake)  # type: ignore[arg-type]
    entry = action.apply(JournalEntry(), port=PORT, source_ip=PC, interface=IFACE)
    if entry.status == ActionStatus.VERIFIED:
        entry = action.verify(entry)
    return entry


def test_matches_canonical_form_only_for_same_rule():
    line = "-A INPUT -s 192.168.100.3/32 -i unifi0 -p tcp -m tcp --dport 2222 -j ACCEPT"
    assert port_rule_matches(line, "INPUT", IFACE, PC, PORT)
    assert not port_rule_matches(line, "INPUT", IFACE, PC, 2223)
    assert not port_rule_matches(line, "INPUT", IFACE, "192.168.100.4", PORT)
    assert not port_rule_matches(line, "OUTPUT", IFACE, PC, PORT)
    assert not port_rule_matches(line.replace("ACCEPT", "DROP"), "INPUT", IFACE, PC, PORT)


def test_add_verifies_and_undo_removes():
    fake = FakeIptables()
    entry = _add(fake)
    assert entry.status == ActionStatus.VERIFIED, entry.error
    assert fake.count("INPUT") == fake.count("OUTPUT") == 1

    undone = get_action("fw_add_port", fake).undo(entry)  # type: ignore[arg-type]
    assert undone.status == ActionStatus.UNDONE, undone.error
    assert fake.count("INPUT") == fake.count("OUTPUT") == 0
    assert len(fake.rules["INPUT"]) == 1  # unrelated rule untouched


def test_add_twice_does_not_duplicate_and_second_undo_keeps_rule():
    fake = FakeIptables()
    first = _add(fake)
    second = _add(fake)
    assert second.status == ActionStatus.VERIFIED
    assert second.resources["added_chains"] == []
    assert fake.count("INPUT") == 1
    get_action("fw_add_port", fake).undo(second)  # type: ignore[arg-type]
    assert fake.count("INPUT") == 1  # the first entry's rule is still there
    get_action("fw_add_port", fake).undo(first)  # type: ignore[arg-type]
    assert fake.count("INPUT") == 0


def test_add_rolls_back_half_added_pair():
    fake = FakeIptables(fail_on="-I OUTPUT")
    entry = _add(fake)
    assert entry.status == ActionStatus.FAILED
    assert fake.count("INPUT") == fake.count("OUTPUT") == 0


def test_remove_only_present_chains_and_undo_restores():
    fake = FakeIptables()
    _add(fake)
    action = get_action("fw_remove_port", fake)  # type: ignore[arg-type]
    entry = action.apply(JournalEntry(), port=PORT, source_ip=PC, interface=IFACE)
    assert entry.status == ActionStatus.VERIFIED
    assert present_port_rules(fake, IFACE, PC, PORT) == set()  # type: ignore[arg-type]
    assert action.undo(entry).status == ActionStatus.UNDONE
    assert present_port_rules(fake, IFACE, PC, PORT) == {"INPUT", "OUTPUT"}  # type: ignore[arg-type]


def test_temporary_rule_is_closed_again():
    fake = FakeIptables()
    with TemporaryPortRule(fake, IFACE, PC, PORT) as fw:  # type: ignore[arg-type]
        assert fw.added == ["INPUT", "OUTPUT"]
        assert fake.count("INPUT") == fake.count("OUTPUT") == 1
    assert fake.count("INPUT") == fake.count("OUTPUT") == 0


def test_temporary_rule_never_removes_a_preexisting_rule():
    fake = FakeIptables()
    _add(fake)  # user opened the port beforehand
    with TemporaryPortRule(fake, IFACE, PC, PORT) as fw:  # type: ignore[arg-type]
        assert fw.added == []
    assert fake.count("INPUT") == fake.count("OUTPUT") == 1
    assert not any(c.startswith("iptables -D") for c in fake.log)
