"""Base action class that all actions inherit from."""

from __future__ import annotations

import abc
import time
from dataclasses import dataclass, field
from typing import Any

from nac_manager.models import (
    ActionStatus,
    DangerLevel,
    JournalEntry,
    Reversibility,
)
from nac_manager.shell.command_runner import CommandRunner


@dataclass
class ActionParam:
    name: str
    description: str
    type: str = "str"
    required: bool = True
    default: Any = None
    choices: list[str] | None = None
    # Suggested values, (value, label): offered in a list next to the field, which
    # still takes any other value (unlike choices).
    presets: list[tuple[str, str]] | None = None


@dataclass
class ActionPlan:
    """What an action will do, shown to the user before execution."""
    nac_commands: list[str] = field(default_factory=list)
    host_commands: list[str] = field(default_factory=list)
    undo_commands: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    description: str = ""


class Action(abc.ABC):
    """Base class for all NAC manager actions."""

    id: str
    name: str
    description: str
    category: str = "general"
    danger: DangerLevel = DangerLevel.SAFE
    reversibility: Reversibility = Reversibility.UNKNOWN
    params: list[ActionParam] = []
    # False for actions that talk to the NAC some other way (e.g. SSH) and
    # can run without the UART console.
    needs_console: bool = True
    # True for long-running actions: the Tasks tab then passes log(str),
    # status(str) and cancel (threading.Event) keyword arguments.
    interactive: bool = False
    # True for actions that change how SSH reaches the NAC (firewall, the
    # SSH server itself): they run on the UART console even while other
    # commands go over SSH, so they can't cut off their own connection.
    prefer_uart: bool = False
    # Set by the manager: has upload(path, data) -> bool when files can go
    # over SSH (HybridRunner); None otherwise.
    uploader: Any = None

    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    @abc.abstractmethod
    def check(self, **kwargs: Any) -> list[str]:
        """Check preconditions; return list of issues (empty = OK)."""
        ...

    @abc.abstractmethod
    def plan(self, **kwargs: Any) -> ActionPlan:
        """Return the planned commands without executing."""
        ...

    @abc.abstractmethod
    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        """Execute the action, updating the journal entry."""
        ...

    def verify(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        """Optional post-execution verification."""
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        """Undo the action if reversible."""
        journal.status = ActionStatus.MANUAL_RECOVERY
        journal.error = "Undo not implemented for this action"
        return journal

    def _add_substep(self, journal: JournalEntry, name: str, status: str = "running", **extra: Any) -> dict[str, Any]:
        step = {"name": name, "status": status, "timestamp": time.time(), **extra}
        journal.substeps.append(step)
        return step

    def _complete_substep(self, step: dict[str, Any], status: str = "done", **extra: Any) -> None:
        step["status"] = status
        step["completed"] = time.time()
        step.update(extra)
