"""SQLite-backed journal storage."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from nac_manager.models import ActionStatus, JournalEntry, Reversibility

_SCHEMA = """
CREATE TABLE IF NOT EXISTS journal (
    id TEXT PRIMARY KEY,
    timestamp REAL NOT NULL,
    action_name TEXT NOT NULL,
    parameters TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'planned',
    device_fingerprint TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    commands TEXT NOT NULL DEFAULT '[]',
    before_state TEXT NOT NULL DEFAULT '{}',
    after_state TEXT NOT NULL DEFAULT '{}',
    substeps TEXT NOT NULL DEFAULT '[]',
    undo_plan TEXT NOT NULL DEFAULT '',
    reversibility TEXT NOT NULL DEFAULT 'unknown',
    error TEXT NOT NULL DEFAULT '',
    duration REAL NOT NULL DEFAULT 0.0,
    resources TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_journal_timestamp ON journal(timestamp);
CREATE INDEX IF NOT EXISTS idx_journal_status ON journal(status);
CREATE INDEX IF NOT EXISTS idx_journal_action ON journal(action_name);
"""


class JournalStorage:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._conn: sqlite3.Connection | None = None

    def open(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self._path), isolation_level="DEFERRED", check_same_thread=False,
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def _check(self) -> sqlite3.Connection:
        if not self._conn:
            raise RuntimeError("Journal not open")
        return self._conn

    def save(self, entry: JournalEntry) -> None:
        conn = self._check()
        conn.execute(
            """INSERT OR REPLACE INTO journal
            (id, timestamp, action_name, parameters, status, device_fingerprint,
             session_id, commands, before_state, after_state, substeps,
             undo_plan, reversibility, error, duration, resources)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                entry.id,
                entry.timestamp,
                entry.action_name,
                json.dumps(entry.parameters),
                entry.status.value,
                entry.device_fingerprint,
                entry.session_id,
                json.dumps(entry.commands),
                json.dumps(entry.before_state),
                json.dumps(entry.after_state),
                json.dumps(entry.substeps),
                entry.undo_plan,
                entry.reversibility.value,
                entry.error,
                entry.duration,
                json.dumps(entry.resources),
            ),
        )
        conn.commit()

    def get(self, entry_id: str) -> JournalEntry | None:
        conn = self._check()
        row = conn.execute("SELECT * FROM journal WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            return None
        return self._row_to_entry(row)

    def list_entries(
        self,
        limit: int = 100,
        status: str | None = None,
        action_name: str | None = None,
    ) -> list[JournalEntry]:
        conn = self._check()
        query = "SELECT * FROM journal WHERE 1=1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if action_name:
            query += " AND action_name = ?"
            params.append(action_name)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def get_unfinished(self) -> list[JournalEntry]:
        conn = self._check()
        rows = conn.execute(
            "SELECT * FROM journal WHERE status IN ('planned', 'running', 'partially_applied') ORDER BY timestamp",
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def delete(self, entry_id: str) -> bool:
        conn = self._check()
        cur = conn.execute("DELETE FROM journal WHERE id = ?", (entry_id,))
        conn.commit()
        return cur.rowcount > 0

    def export_json(self) -> list[dict[str, Any]]:
        entries = self.list_entries(limit=10000)
        return [self._entry_to_dict(e) for e in entries]

    def _row_to_entry(self, row: tuple) -> JournalEntry:
        return JournalEntry(
            id=row[0],
            timestamp=row[1],
            action_name=row[2],
            parameters=json.loads(row[3]),
            status=ActionStatus(row[4]),
            device_fingerprint=row[5],
            session_id=row[6],
            commands=json.loads(row[7]),
            before_state=json.loads(row[8]),
            after_state=json.loads(row[9]),
            substeps=json.loads(row[10]),
            undo_plan=row[11],
            reversibility=Reversibility(row[12]),
            error=row[13],
            duration=row[14],
            resources=json.loads(row[15]),
        )

    def _entry_to_dict(self, entry: JournalEntry) -> dict[str, Any]:
        return {
            "id": entry.id,
            "timestamp": entry.timestamp,
            "action_name": entry.action_name,
            "parameters": entry.parameters,
            "status": entry.status.value,
            "device_fingerprint": entry.device_fingerprint,
            "session_id": entry.session_id,
            "commands": entry.commands,
            "before_state": entry.before_state,
            "after_state": entry.after_state,
            "substeps": entry.substeps,
            "undo_plan": entry.undo_plan,
            "reversibility": entry.reversibility.value,
            "error": entry.error,
            "duration": entry.duration,
            "resources": entry.resources,
        }
