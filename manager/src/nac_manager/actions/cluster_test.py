"""Send a test track to the instrument cluster (MATT). See nac_manager.cluster_test."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import cluster_test
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.nac_ssh import DEFAULT_PORT, NacSsh, SshError
from nac_manager.shell.quoting import validate_ip


def _offset(kwargs: dict[str, Any]) -> int | None:
    value = kwargs.get("offset")
    return None if value in (None, "") else int(value)


@register
class ClusterTest(Action):
    id = "cluster_test"
    name = "Send a test track to the cluster"
    description = ("Show a custom title on the instrument cluster (MATT) by injecting one 0x328 "
                   "media frame - to test the cluster export on a firmware, or find the signal-ID "
                   "offset of one the app server doesn't know by trial (needs SSH)")
    category = "diagnostics"
    danger = DangerLevel.LOW  # one media frame on the car's bus; shows text, nothing persistent
    reversibility = Reversibility.READ_ONLY
    needs_console = False  # SSH only
    params = [
        ActionParam("nac_ip", "NAC IP address", type="ip"),
        ActionParam("ssh_port", "SSH port", type="int", required=False, default=DEFAULT_PORT),
        ActionParam("text", "Title to show on the cluster", type="str", required=False,
                    default="Claude test"),
        ActionParam("artist", "Artist (empty: none)", type="str", required=False, default="Claude"),
        ActionParam("offset", "Signal-ID offset (empty: the one for the NAC's firmware)", type="int",
                    required=False, default=None),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues: list[str] = []
        try:
            validate_ip(kwargs.get("nac_ip", ""))
        except ValueError:
            issues.append("NAC IP missing or invalid")
        if not str(kwargs.get("text", "")).strip():
            issues.append("Text is empty")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        offset = _offset(kwargs)
        text = str(kwargs.get("text", ""))
        artist = str(kwargs.get("artist", ""))
        return ActionPlan(
            nac_commands=[
                f"nac-clustertest {'' if offset is None else f'--offset {offset} '}--text {text!r} --artist {artist!r} "
                f"(copied to {cluster_test.BIN} if missing or changed)",
                f"-> one setSignals of the 0x328 media frame "
                + ("with the numbers for the NAC's firmware" if offset is None else
                   f"(base {1069 + offset}, text ID {1078 + offset})"),
            ],
            host_commands=[
                f"ssh -p {int(kwargs.get('ssh_port', DEFAULT_PORT))} root@{kwargs.get('nac_ip', '?')}",
            ],
            warnings=["Play something through Android Auto first: the MATT shows this frame only "
                      "while Android Auto is the NAC's audio source. With the radio playing it ignores "
                      "it, even though the frame goes out on the bus and the MATT acknowledges it "
                      "(bench, 42.01, 2026-12-09). nac-appserver sends the track only then too.",
                      "Puts a media frame on the car's instrument-cluster bus; the cluster shows "
                      "the text until the next media update."],
            description="Send a test track to the cluster",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        text = str(kwargs.get("text", ""))
        try:
            offset = _offset(kwargs)
            ssh = NacSsh(validate_ip(kwargs["nac_ip"]), int(kwargs.get("ssh_port", DEFAULT_PORT)))
            out = cluster_test.inject(ssh, offset, text, str(kwargs.get("artist", "")))
            journal.after_state = {"result": out}
            if "ACCEPTED" in out:
                journal.status = ActionStatus.VERIFIED
            else:
                journal.status = ActionStatus.FAILED
                journal.error = out or "no output from nac-clustertest"
        except (cluster_test.ClusterTestError, SshError, OSError, ValueError) as e:
            journal.status = ActionStatus.FAILED
            hint = " Is SSH enabled? (Tasks > Enable SSH access)" if "ssh" in str(e).lower() else ""
            journal.error = f"{str(e).rstrip('.')}.{hint}"
        journal.duration = time.time() - start
        return journal
