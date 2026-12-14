"""Tests for the journal storage."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from nac_manager.journal.storage import JournalStorage
from nac_manager.models import ActionStatus, JournalEntry, Reversibility


@pytest.fixture
def journal_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "test_journal.db"
        storage = JournalStorage(path)
        storage.open()
        yield storage
        storage.close()


class TestJournalStorage:
    def test_save_and_get(self, journal_db):
        entry = JournalEntry(
            action_name="test_action",
            parameters={"key": "value"},
            status=ActionStatus.VERIFIED,
        )
        journal_db.save(entry)
        retrieved = journal_db.get(entry.id)
        assert retrieved is not None
        assert retrieved.action_name == "test_action"
        assert retrieved.parameters == {"key": "value"}
        assert retrieved.status == ActionStatus.VERIFIED

    def test_list_entries(self, journal_db):
        for i in range(5):
            entry = JournalEntry(action_name=f"action_{i}")
            journal_db.save(entry)
        entries = journal_db.list_entries()
        assert len(entries) == 5

    def test_list_with_filter(self, journal_db):
        journal_db.save(JournalEntry(action_name="fw_add"))
        journal_db.save(JournalEntry(action_name="fw_add"))
        journal_db.save(JournalEntry(action_name="diagnostics"))
        entries = journal_db.list_entries(action_name="fw_add")
        assert len(entries) == 2

    def test_update_entry(self, journal_db):
        entry = JournalEntry(action_name="test", status=ActionStatus.RUNNING)
        journal_db.save(entry)
        entry.status = ActionStatus.VERIFIED
        entry.error = ""
        journal_db.save(entry)
        retrieved = journal_db.get(entry.id)
        assert retrieved.status == ActionStatus.VERIFIED

    def test_delete(self, journal_db):
        entry = JournalEntry(action_name="to_delete")
        journal_db.save(entry)
        assert journal_db.delete(entry.id) is True
        assert journal_db.get(entry.id) is None

    def test_get_unfinished(self, journal_db):
        journal_db.save(JournalEntry(action_name="done", status=ActionStatus.VERIFIED))
        journal_db.save(JournalEntry(action_name="running", status=ActionStatus.RUNNING))
        journal_db.save(JournalEntry(action_name="planned", status=ActionStatus.PLANNED))
        unfinished = journal_db.get_unfinished()
        assert len(unfinished) == 2
        names = [e.action_name for e in unfinished]
        assert "running" in names
        assert "planned" in names

    def test_export_json(self, journal_db):
        journal_db.save(JournalEntry(action_name="test1"))
        journal_db.save(JournalEntry(action_name="test2"))
        data = journal_db.export_json()
        assert len(data) == 2
        assert all("id" in d for d in data)

    def test_reversibility_stored(self, journal_db):
        entry = JournalEntry(
            action_name="test",
            reversibility=Reversibility.FULLY,
        )
        journal_db.save(entry)
        retrieved = journal_db.get(entry.id)
        assert retrieved.reversibility == Reversibility.FULLY

    def test_complex_data(self, journal_db):
        entry = JournalEntry(
            action_name="complex",
            parameters={"nested": {"key": [1, 2, 3]}},
            commands=[{"command": "ls", "exit_code": 0}],
            substeps=[{"name": "step1", "status": "done"}],
            resources={"pid": 1234, "port": 9001},
        )
        journal_db.save(entry)
        retrieved = journal_db.get(entry.id)
        assert retrieved.parameters["nested"]["key"] == [1, 2, 3]
        assert retrieved.commands[0]["command"] == "ls"
        assert retrieved.resources["pid"] == 1234
