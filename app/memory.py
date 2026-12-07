from __future__ import annotations

import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Iterable


def build_fts_query(text: str, max_terms: int = 16) -> str:
    """Build a safe trigram query for Chinese and alphanumeric text."""
    terms: list[str] = []
    seen: set[str] = set()
    for chunk in re.findall(r"[\u3400-\u9fffA-Za-z0-9_+#.-]+", text or ""):
        if re.fullmatch(r"[\u3400-\u9fff]+", chunk):
            candidates = [chunk[i:i + 3] for i in range(max(0, len(chunk) - 2))]
        else:
            candidates = [chunk]
        for candidate in candidates:
            candidate = candidate.strip()
            if len(candidate) < 3 or candidate in seen:
                continue
            seen.add(candidate)
            terms.append(candidate)
    if len(terms) > max_terms:
        indexes = {
            round(i * (len(terms) - 1) / (max_terms - 1))
            for i in range(max_terms)
        }
        terms = [terms[index] for index in sorted(indexes)]
    return " OR ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)


def build_like_terms(text: str, max_terms: int = 12) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for chunk in re.findall(r"[\u3400-\u9fffA-Za-z0-9_+#.-]+", text or ""):
        if re.fullmatch(r"[\u3400-\u9fff]+", chunk):
            candidates = [chunk[i:i + 2] for i in range(max(0, len(chunk) - 1))]
        else:
            candidates = [chunk]
        for candidate in candidates:
            if len(candidate) < 2 or candidate in seen:
                continue
            seen.add(candidate)
            terms.append(candidate)
            if len(terms) >= max_terms:
                return terms
    return terms


class BridgeDB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init(self) -> None:
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    contact TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK(direction IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'recorded',
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_events_contact_time
                    ON events(contact, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_events_status_time
                    ON events(status, created_at DESC);
                CREATE TABLE IF NOT EXISTS contact_memories (
                    contact TEXT PRIMARY KEY,
                    summary TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sticker_sends (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    contact TEXT NOT NULL,
                    sticker_id TEXT NOT NULL,
                    sent_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sticker_sends_contact_time
                    ON sticker_sends(contact, sent_at DESC);
                """
            )
            columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(events)").fetchall()
            }
            if "speaker" not in columns:
                conn.execute("ALTER TABLE events ADD COLUMN speaker TEXT NOT NULL DEFAULT ''")
            conn.executescript(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS event_fts USING fts5(
                    event_id UNINDEXED,
                    contact UNINDEXED,
                    direction UNINDEXED,
                    created_at UNINDEXED,
                    speaker UNINDEXED,
                    content,
                    tokenize='trigram'
                );
                CREATE TRIGGER IF NOT EXISTS events_fts_ai
                AFTER INSERT ON events
                BEGIN
                    INSERT INTO event_fts
                        (event_id, contact, direction, created_at, speaker, content)
                    VALUES
                        (new.event_id, new.contact, new.direction,
                         new.created_at, new.speaker, new.content);
                END;
                """
            )
            conn.execute(
                """
                INSERT INTO event_fts
                    (event_id, contact, direction, created_at, speaker, content)
                SELECT e.event_id, e.contact, e.direction, e.created_at,
                       e.speaker, e.content
                FROM events e
                WHERE NOT EXISTS (
                    SELECT 1 FROM event_fts f WHERE f.event_id=e.event_id
                )
                """
            )

    def claim_event(
        self,
        event_id: str,
        contact: str,
        content: str,
        created_at: float,
        speaker: str = "",
    ) -> bool:
        """Return False when the same source event was already handled."""
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO events
                    (event_id, contact, direction, content, created_at, status, speaker)
                VALUES (?, ?, 'user', ?, ?, 'processing', ?)
                """,
                (event_id, contact, content, created_at, speaker),
            )
            return cursor.rowcount == 1

    def finish_event(
        self,
        event_id: str,
        status: str,
        reply_text: str = "",
        error: str | None = None,
    ) -> None:
        now = time.time()
        with self._connection() as conn:
            conn.execute(
                "UPDATE events SET status=?, error=? WHERE event_id=?",
                (status, error, event_id),
            )
            if reply_text:
                out_id = f"{event_id}:assistant"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO events
                        (event_id, contact, direction, content, created_at, status, error, speaker)
                    SELECT ?, contact, 'assistant', ?, ?, ?, NULL, '小助手'
                    FROM events WHERE event_id=?
                    """,
                    (out_id, reply_text, now, status, event_id),
                )

    def history(
        self,
        contact: str,
        limit: int = 12,
        exclude_event_id: str | None = None,
        include_speaker: bool = False,
    ) -> list[dict[str, str]]:
        exclude = exclude_event_id or ""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT direction, content, speaker
                FROM events
                WHERE contact=?
                  AND (direction='user' OR status='sent')
                  AND event_id<>?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (contact, exclude, max(1, limit)),
            ).fetchall()
        result = []
        for row in reversed(rows):
            item = {
                "role": "assistant" if row["direction"] == "assistant" else "user",
                "content": row["content"],
            }
            if include_speaker:
                item["speaker"] = str(row["speaker"] or "")
            result.append(item)
        return result

    def recent_event_ids(self, contact: str, limit: int = 12) -> set[str]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT event_id
                FROM events
                WHERE contact=?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (contact, max(1, limit)),
            ).fetchall()
        return {str(row["event_id"]) for row in rows}

    def search_memory(
        self,
        contact: str,
        query: str,
        limit: int = 8,
        exclude_event_ids: set[str] | None = None,
    ) -> list[dict[str, object]]:
        limit = max(1, int(limit))
        excluded = tuple(exclude_event_ids or ())
        exclusion = ""
        if excluded:
            exclusion = f" AND e.event_id NOT IN ({','.join('?' for _ in excluded)})"
        fts_query = build_fts_query(query)
        with self._connection() as conn:
            rows: list[sqlite3.Row] = []
            if fts_query:
                params = [contact, fts_query, *excluded, limit]
                rows = list(conn.execute(
                    f"""
                    SELECT e.event_id, e.direction, e.content, e.created_at, e.speaker
                    FROM event_fts f
                    JOIN events e ON e.event_id=f.event_id
                    WHERE f.contact=? AND event_fts MATCH ?{exclusion}
                    ORDER BY bm25(event_fts), e.created_at DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ))
            if len(rows) < limit:
                like_terms = build_like_terms(query)
                if like_terms:
                    like_clause = " OR ".join("e.content LIKE ?" for _ in like_terms)
                    existing = tuple(str(row["event_id"]) for row in rows)
                    extra_excluded = (*excluded, *existing)
                    extra_exclusion = ""
                    if extra_excluded:
                        extra_exclusion = (
                            f" AND e.event_id NOT IN "
                            f"({','.join('?' for _ in extra_excluded)})"
                        )
                    params = [
                        contact,
                        *(f"%{term}%" for term in like_terms),
                        *extra_excluded,
                        limit - len(rows),
                    ]
                    rows.extend(conn.execute(
                        f"""
                        SELECT e.event_id, e.direction, e.content, e.created_at, e.speaker
                        FROM events e
                        WHERE e.contact=? AND ({like_clause}){extra_exclusion}
                        ORDER BY e.created_at DESC
                        LIMIT ?
                        """,
                        tuple(params),
                    ).fetchall())
        return [dict(row) for row in rows]

    def last_assistant_reply_at(self, contact: str) -> float | None:
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT MAX(created_at) AS last_at
                FROM events
                WHERE contact=? AND direction='assistant' AND status='sent'
                """,
                (contact,),
            ).fetchone()
        return float(row["last_at"]) if row and row["last_at"] is not None else None

    def assistant_reply_count_since(self, contact: str, since: float) -> int:
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM events
                WHERE contact=? AND direction='assistant'
                  AND status='sent' AND created_at>=?
                """,
                (contact, since),
            ).fetchone()
        return int(row["count"]) if row else 0

    def get_contact_memory(self, contact: str) -> str:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT summary FROM contact_memories WHERE contact=?",
                (contact,),
            ).fetchone()
        return str(row["summary"]) if row else ""

    def set_contact_memory(self, contact: str, summary: str) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO contact_memories(contact, summary, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(contact) DO UPDATE SET
                    summary=excluded.summary,
                    updated_at=excluded.updated_at
                """,
                (contact, summary, time.time()),
            )

    def last_sticker_at(self, contact: str) -> float | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT MAX(sent_at) AS sent_at FROM sticker_sends WHERE contact=?",
                (contact,),
            ).fetchone()
        return float(row["sent_at"]) if row and row["sent_at"] is not None else None

    def recent_sticker_ids(self, contact: str, limit: int = 5) -> set[str]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT sticker_id
                FROM sticker_sends
                WHERE contact=?
                ORDER BY sent_at DESC
                LIMIT ?
                """,
                (contact, max(1, limit)),
            ).fetchall()
        return {str(row["sticker_id"]) for row in rows}

    def record_sticker_send(self, contact: str, sticker_id: str) -> None:
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO sticker_sends(contact, sticker_id, sent_at) VALUES (?, ?, ?)",
                (contact, sticker_id, time.time()),
            )

    def recent_outbox(self, since: float) -> list[dict[str, object]]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT contact, content, created_at, status, error
                FROM events
                WHERE direction='assistant' AND created_at>=?
                ORDER BY created_at DESC
                """,
                (since,),
            ).fetchall()
        return [dict(row) for row in rows]

    def events_for(self, contact: str) -> Iterable[dict[str, object]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE contact=? ORDER BY created_at ASC",
                (contact,),
            ).fetchall()
        return (dict(row) for row in rows)

