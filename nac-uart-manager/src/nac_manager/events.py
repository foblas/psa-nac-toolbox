"""Application-wide event definitions for the Textual message bus."""

from __future__ import annotations

from textual.message import Message

from nac_manager.models import (
    CommandResult,
    DeviceInfo,
    JournalEntry,
    ManagedProcess,
    TransferProgress,
)


class SerialConnected(Message):
    def __init__(self, port: str) -> None:
        super().__init__()
        self.port = port


class SerialDisconnected(Message):
    pass


class DeviceDiscovered(Message):
    def __init__(self, info: DeviceInfo) -> None:
        super().__init__()
        self.info = info


class CommandCompleted(Message):
    def __init__(self, result: CommandResult, journal_id: str = "") -> None:
        super().__init__()
        self.result = result
        self.journal_id = journal_id


class ActionStarted(Message):
    def __init__(self, entry: JournalEntry) -> None:
        super().__init__()
        self.entry = entry


class ActionCompleted(Message):
    def __init__(self, entry: JournalEntry) -> None:
        super().__init__()
        self.entry = entry


class TransferProgressUpdate(Message):
    def __init__(self, progress: TransferProgress) -> None:
        super().__init__()
        self.progress = progress


class ServiceStateChanged(Message):
    def __init__(self, process: ManagedProcess, running: bool) -> None:
        super().__init__()
        self.process = process
        self.running = running


class LogMessage(Message):
    def __init__(self, text: str, level: str = "info") -> None:
        super().__init__()
        self.text = text
        self.level = level
