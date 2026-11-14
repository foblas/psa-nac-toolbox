"""Shared data models."""

from __future__ import annotations

import enum
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


class ActionStatus(enum.Enum):
    PLANNED = "planned"
    RUNNING = "running"
    VERIFIED = "verified"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIALLY_APPLIED = "partially_applied"
    UNDONE = "undone"
    UNDO_FAILED = "undo_failed"
    MANUAL_RECOVERY = "manual_recovery_needed"


class DangerLevel(enum.Enum):
    SAFE = "safe"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Reversibility(enum.Enum):
    FULLY = "fully_reversible"
    PARTIAL = "partially_reversible"
    IRREVERSIBLE = "irreversible"
    READ_ONLY = "read_only"  # changes nothing, so nothing to undo
    UNKNOWN = "unknown"


@dataclass
class CommandResult:
    command: str
    exit_code: int | None
    stdout: str
    duration: float = 0.0
    timed_out: bool = False

    @property
    def success(self) -> bool:
        return self.exit_code == 0


@dataclass
class DeviceInfo:
    # /etc/os-release, e.g. NAME, VERSION_ID, BUILD_ID (multi-line values joined)
    os_release: dict[str, str] = field(default_factory=dict)
    kernel: str = ""
    hostname: str = ""
    arch: str = ""
    busybox_version: str = ""
    busybox_applets: list[str] = field(default_factory=list)
    ip_addresses: dict[str, str] = field(default_factory=dict)
    interfaces: list[str] = field(default_factory=list)
    tmp_free_bytes: int = 0
    tmp_total_bytes: int = 0
    root_user: bool = False
    pty_support: bool = False
    hash_commands: list[str] = field(default_factory=list)
    fw_input_policy: str = ""
    fw_output_policy: str = ""


@dataclass
class ManagedProcess:
    pid: int
    name: str
    port: int | None = None
    command: str = ""
    started_at: float = field(default_factory=time.time)
    journal_id: str = ""


@dataclass
class ManagedFirewallRule:
    chain: str
    spec: str
    journal_id: str = ""
    created_at: float = field(default_factory=time.time)


@dataclass
class TransferProgress:
    file_name: str
    total_bytes: int
    sent_bytes: int = 0
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    verified: bool = False
    local_hash: str = ""
    remote_hash: str = ""

    @property
    def percent(self) -> float:
        if self.total_bytes == 0:
            return 100.0
        return (self.sent_bytes / self.total_bytes) * 100.0

    @property
    def elapsed(self) -> float:
        end = self.finished_at or time.time()
        return end - self.started_at

    @property
    def rate_bps(self) -> float:
        if self.elapsed <= 0:
            return 0.0
        return self.sent_bytes / self.elapsed


@dataclass
class JournalEntry:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    timestamp: float = field(default_factory=time.time)
    action_name: str = ""
    parameters: dict[str, Any] = field(default_factory=dict)
    status: ActionStatus = ActionStatus.PLANNED
    device_fingerprint: str = ""
    session_id: str = ""
    commands: list[dict[str, Any]] = field(default_factory=list)
    before_state: dict[str, Any] = field(default_factory=dict)
    after_state: dict[str, Any] = field(default_factory=dict)
    substeps: list[dict[str, Any]] = field(default_factory=list)
    undo_plan: str = ""
    reversibility: Reversibility = Reversibility.UNKNOWN
    error: str = ""
    duration: float = 0.0
    resources: dict[str, Any] = field(default_factory=dict)
