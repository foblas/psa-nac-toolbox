"""Remote file system actions."""

from __future__ import annotations

import time
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import (
    ActionStatus,
    DangerLevel,
    JournalEntry,
    Reversibility,
)
from nac_manager.shell.quoting import shell_quote, validate_path


@register
class ListFiles(Action):
    id = "file_ls"
    name = "List files"
    description = "List files in a directory on the NAC"
    category = "files"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.IRREVERSIBLE
    params = [
        ActionParam("path", "Directory path to list", required=False, default="/tmp"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        path = kwargs.get("path", "/tmp")
        return ActionPlan(
            nac_commands=[f"ls -la {path}"],
            description=f"List directory: {path}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        path = validate_path(kwargs.get("path", "/tmp"))
        journal.status = ActionStatus.RUNNING
        start = time.time()
        r = self._runner.run(f"ls -la {shell_quote(path)}", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.after_state = {"output": r.stdout}
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        return journal


@register
class MakeDirectory(Action):
    id = "file_mkdir"
    name = "Create directory"
    description = "Create a directory on the NAC"
    category = "files"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("path", "Directory path to create"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        path = kwargs["path"]
        return ActionPlan(
            nac_commands=[f"mkdir -p {path}"],
            undo_commands=[f"rmdir {path}"],
            description=f"Create directory: {path}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        path = validate_path(kwargs["path"])
        journal.status = ActionStatus.RUNNING
        start = time.time()
        r = self._runner.run(f"mkdir -p {shell_quote(path)}", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.resources = {"path": path}
        journal.undo_plan = f"rmdir {path}"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        path = journal.resources.get("path", "")
        if not path:
            journal.status = ActionStatus.UNDO_FAILED
            return journal
        r = self._runner.run(f"rmdir {shell_quote(path)} 2>/dev/null", timeout=5.0)
        journal.status = ActionStatus.UNDONE if r.success else ActionStatus.UNDO_FAILED
        if not r.success:
            journal.error = "Directory not empty or does not exist"
        return journal


@register
class RemoveFile(Action):
    id = "file_rm"
    name = "Remove file"
    description = "Remove a single file from the NAC (confirmation required)"
    category = "files"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.IRREVERSIBLE
    params = [
        ActionParam("path", "File path to remove"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        path = kwargs.get("path", "")
        if not path:
            return ["No path specified"]
        if path in ("/", "/bin", "/etc", "/lib", "/sbin", "/usr", "/var", "/dev", "/proc", "/sys"):
            return [f"Refusing to remove critical path: {path}"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        path = kwargs["path"]
        return ActionPlan(
            nac_commands=[f"rm {path}"],
            description=f"Remove file: {path}",
            warnings=["This action is irreversible unless a backup exists"],
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        path = validate_path(kwargs["path"])
        journal.status = ActionStatus.RUNNING
        start = time.time()

        # Capture before-state
        r = self._runner.run(f"ls -la {shell_quote(path)} 2>/dev/null", timeout=3.0)
        journal.before_state = {"ls": r.stdout}

        r = self._runner.run(f"rm {shell_quote(path)}", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.resources = {"path": path}
        journal.reversibility = Reversibility.IRREVERSIBLE
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        return journal


@register
class ChmodFile(Action):
    id = "file_chmod"
    name = "Change file permissions"
    description = "Change permissions of a file on the NAC"
    category = "files"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("path", "File path"),
        ActionParam("mode", "Permission mode (e.g. 755, 644)"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        path = kwargs["path"]
        mode = kwargs["mode"]
        return ActionPlan(
            nac_commands=[f"chmod {mode} {path}"],
            description=f"chmod {mode} {path}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        path = validate_path(kwargs["path"])
        mode = kwargs["mode"]
        journal.status = ActionStatus.RUNNING
        start = time.time()

        # Capture original mode
        r = self._runner.run(f"stat -c '%a' {shell_quote(path)} 2>/dev/null || ls -la {shell_quote(path)}", timeout=3.0)
        journal.before_state = {"mode": r.stdout.strip()}

        r = self._runner.run(f"chmod {mode} {shell_quote(path)}", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.resources = {"path": path, "original_mode": journal.before_state.get("mode", "")}
        journal.undo_plan = f"chmod {journal.before_state.get('mode', '')} {path}"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        path = journal.resources.get("path", "")
        original = journal.resources.get("original_mode", "")
        if not path or not original:
            journal.status = ActionStatus.UNDO_FAILED
            return journal
        r = self._runner.run(f"chmod {original} {shell_quote(path)}", timeout=5.0)
        journal.status = ActionStatus.UNDONE if r.success else ActionStatus.UNDO_FAILED
        return journal


@register
class CatFile(Action):
    id = "file_cat"
    name = "Read file content"
    description = "Display the content of a text file (bounded)"
    category = "files"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.IRREVERSIBLE
    params = [
        ActionParam("path", "File path to read"),
        ActionParam("max_lines", "Maximum lines to display", type="int", required=False, default=100),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        path = kwargs["path"]
        max_lines = int(kwargs.get("max_lines", 100))
        return ActionPlan(
            nac_commands=[f"head -n {max_lines} {path}"],
            description=f"Read up to {max_lines} lines from {path}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        path = validate_path(kwargs["path"])
        max_lines = int(kwargs.get("max_lines", 100))
        journal.status = ActionStatus.RUNNING
        start = time.time()
        r = self._runner.run(f"head -n {max_lines} {shell_quote(path)}", timeout=10.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.after_state = {"content": r.stdout}
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        return journal
