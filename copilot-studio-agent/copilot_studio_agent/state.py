from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from .config import Target
from .microsoft import TraceSummary, parse_time

SENT_RETENTION = timedelta(days=1)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sent (
    trace_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (trace_id, span_id)
);
CREATE TABLE IF NOT EXISTS pending (
    trace_id TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL,
    started TEXT NOT NULL,
    newest TEXT NOT NULL,
    span_ids TEXT NOT NULL,
    has_root INTEGER NOT NULL,
    environment_id TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS agents (
    bot_id TEXT PRIMARY KEY,
    details TEXT NOT NULL,
    project TEXT NOT NULL,
    system TEXT NOT NULL
);
"""

ADDED_COLUMNS = ("channel", "conversation_id")


@dataclass(frozen=True)
class PendingTrace:
    first_seen: datetime
    summary: TraceSummary


@dataclass(frozen=True)
class KnownAgent:
    details: str
    target: Target


def _text(value: datetime) -> str:
    return value.isoformat()


class State:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(SCHEMA)
        present = {row[1] for row in self._db.execute("PRAGMA table_info(pending)")}
        with self._db:
            for column in ADDED_COLUMNS:
                if column not in present:
                    self._db.execute(
                        f"ALTER TABLE pending ADD COLUMN {column}"
                        " TEXT NOT NULL DEFAULT ''"
                    )

    def close(self) -> None:
        self._db.close()

    def cursor(self) -> datetime | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = 'cursor'").fetchone()
        return parse_time(row[0]) if row else None

    def record_changes(
        self, traces: Iterable[TraceSummary], cursor: datetime, now: datetime
    ) -> int:
        """Save the traces that hold unsent spans, and move the cursor, in one step."""
        added = 0
        with self._db:
            for trace in traces:
                if not trace.span_ids - self.sent_spans(trace.trace_id):
                    continue
                added += 1
                self._db.execute(
                    """
                    INSERT INTO pending VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (trace_id) DO UPDATE SET
                        started = excluded.started, newest = excluded.newest,
                        span_ids = excluded.span_ids, has_root = excluded.has_root,
                        environment_id = excluded.environment_id,
                        bot_id = excluded.bot_id, agent_name = excluded.agent_name,
                        channel = excluded.channel,
                        conversation_id = excluded.conversation_id
                    """,
                    (
                        trace.trace_id,
                        _text(now),
                        _text(trace.started),
                        _text(trace.newest),
                        json.dumps(sorted(trace.span_ids)),
                        int(trace.has_root),
                        trace.environment_id,
                        trace.bot_id,
                        trace.agent_name,
                        trace.channel,
                        trace.conversation_id,
                    ),
                )
            self._write_cursor(cursor)
            self._db.execute(
                "DELETE FROM sent WHERE sent_at < ?", (_text(cursor - SENT_RETENTION),)
            )
        return added

    def set_cursor(self, cursor: datetime) -> None:
        with self._db:
            self._write_cursor(cursor)

    def _write_cursor(self, cursor: datetime) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO meta VALUES ('cursor', ?)", (_text(cursor),)
        )

    def pending(self) -> list[PendingTrace]:
        rows = self._db.execute(
            "SELECT trace_id, first_seen, started, newest, span_ids, has_root,"
            " environment_id, bot_id, agent_name, channel, conversation_id"
            " FROM pending ORDER BY started"
        )
        return [
            PendingTrace(
                first_seen=parse_time(row[1]),
                summary=TraceSummary(
                    trace_id=row[0],
                    started=parse_time(row[2]),
                    newest=parse_time(row[3]),
                    span_ids=frozenset(json.loads(row[4])),
                    has_root=bool(row[5]),
                    environment_id=row[6],
                    bot_id=row[7],
                    agent_name=row[8],
                    channel=row[9],
                    conversation_id=row[10],
                ),
            )
            for row in rows
        ]

    def sent_spans(self, trace_id: str) -> set[str]:
        rows = self._db.execute(
            "SELECT span_id FROM sent WHERE trace_id = ?", (trace_id,)
        )
        return {row[0] for row in rows}

    def finish(self, trace_id: str, span_ids: Iterable[str], now: datetime) -> None:
        """Mark the spans as done and stop waiting for the trace."""
        with self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO sent VALUES (?, ?, ?)",
                [(trace_id, span_id, _text(now)) for span_id in span_ids],
            )
            self._db.execute("DELETE FROM pending WHERE trace_id = ?", (trace_id,))

    def agent(self, bot_id: str) -> KnownAgent | None:
        row = self._db.execute(
            "SELECT details, project, system FROM agents WHERE bot_id = ?", (bot_id,)
        ).fetchone()
        return KnownAgent(row[0], Target(row[1], row[2])) if row else None

    def save_agent(self, bot_id: str, details: str, target: Target) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO agents VALUES (?, ?, ?, ?)",
                (bot_id, details, target.project, target.system),
            )
