"""Local synthetic-image sharing with revocable bearer grants."""

import hashlib
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

MAX_IMAGE_BYTES = 10 * 1024 * 1024
GRANT_SECONDS = 24 * 60 * 60


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def image_type(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


@contextmanager
def storage():
    directory = Path(os.environ.get("CUSTODY_DATA_DIR", ".custody-data"))
    directory.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(directory / "shares.sqlite3")
    try:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS shares (
                    id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    content BLOB NOT NULL,
                    token_hash BLOB NOT NULL,
                    expires_at INTEGER NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    event_id TEXT PRIMARY KEY,
                    study_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
            """)
            yield connection
    finally:
        connection.close()


def create_share(label: str, media_type: str, content: bytes) -> dict:
    share_id = secrets.token_hex(16)
    token = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + GRANT_SECONDS
    with storage() as connection:
        connection.execute(
            """INSERT INTO shares (id, label, media_type, content, token_hash, expires_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (share_id, label, media_type, content, token_digest(token), expires_at),
        )
    return {"id": share_id, "label": label, "token": token, "expires_at": expires_at}


def open_share(share_id: str, token: str) -> tuple[str, bytes] | None:
    with storage() as connection:
        grant = connection.execute(
            "SELECT token_hash, expires_at, revoked FROM shares WHERE id = ?", (share_id,)
        ).fetchone()
        if grant is None:
            return None
        token_hash, expires_at, revoked = grant
        if revoked or expires_at <= time.time() or not secrets.compare_digest(
            token_digest(token), token_hash
        ):
            return None
        return connection.execute(
            "SELECT media_type, content FROM shares WHERE id = ?", (share_id,)
        ).fetchone()


def revoke_share(share_id: str) -> bool:
    with storage() as connection:
        result = connection.execute(
            "UPDATE shares SET revoked = 1 WHERE id = ? AND revoked = 0", (share_id,)
        )
        return result.rowcount == 1


def route_provider_event(event_id: str, study_id: str) -> dict:
    """Reconcile a normalized provider event against the current local grant."""
    with storage() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT study_id FROM workflow_runs WHERE event_id = ?", (event_id,)
        ).fetchone()
        if previous and previous[0] != study_id:
            raise ValueError("Event ID already belongs to a different share")
        grant = connection.execute(
            "SELECT revoked, expires_at FROM shares WHERE id = ?", (study_id,)
        ).fetchone()
        now = int(time.time())
        if grant is None:
            state, reason = "needs-review", "Share not found. Check the source mapping and retry."
        elif grant[0] or grant[1] <= now:
            state, reason = "blocked", "The patient grant is revoked or expired."
        else:
            state, reason = "ready", "Image intake confirmed and patient grant is active."
        connection.execute(
            """INSERT INTO workflow_runs VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(event_id) DO UPDATE SET
                   state = excluded.state, reason = excluded.reason,
                   updated_at = excluded.updated_at""",
            (event_id, study_id, state, reason, now),
        )
        return {"event_id": event_id, "study_id": study_id, "state": state,
                "reason": reason, "updated_at": now}


def workflow_runs() -> list[dict]:
    with storage() as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT * FROM workflow_runs ORDER BY updated_at DESC, rowid DESC LIMIT 50"
        )
        return [dict(row) for row in rows]


