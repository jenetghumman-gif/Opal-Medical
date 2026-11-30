"""Local SQLite storage and small helpers shared by the Opal modules."""
import hashlib
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

MAX_IMAGE_BYTES = 10 * 1024 * 1024


def token_digest(token: str) -> bytes:
    """Store only a hash of bearer secrets (sessions, invitations, links)."""
    return hashlib.sha256(token.encode()).digest()


def image_type(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


@contextmanager
def storage():
    """A transaction on the data directory's database, committed on success."""
    directory = Path(os.environ.get("CUSTODY_DATA_DIR", ".custody-data"))
    directory.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(directory / "shares.sqlite3")
    try:
        with connection:
            yield connection
    finally:
        connection.close()
