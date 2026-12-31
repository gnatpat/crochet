"""
Everything kept on disk: each person's patterns (one JSON blob each, merged
last-write-wins per pattern) and the files attached to them.

Attachments have their own table rather than living in the blob: a phone that
hasn't seen a new file yet would otherwise erase it by saving a stitch.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

DB_PATH = os.environ.get("CROCHET_DB", "crochet.db")
FILES_DIR = Path(os.environ.get("CROCHET_FILES") or Path(DB_PATH).resolve().parent / "files")

MAX_PROJECTS = 1000
MAX_BLOB_BYTES = 10 * 1024 * 1024
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_FILES_PER_PROJECT = 20
MAX_PERSON_BYTES = 1024 ** 3
# Of files, for everyone together.
MAX_TOTAL_BYTES = 5 * 1024 ** 3

FILE_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class StoreError(ValueError):
    """Refused, with a message for the user and the HTTP status that fits."""

    def __init__(self, message: str, status: int = 413):
        super().__init__(message)
        self.status = status


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS old_keys (key TEXT PRIMARY KEY, person TEXT NOT NULL)")
        if "sync_key" in {c["name"] for c in conn.execute("PRAGMA table_info(users)")}:
            _give_keys_to_people(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
              person     TEXT PRIMARY KEY,
              data       TEXT NOT NULL,
              updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS attachments (
              id         TEXT PRIMARY KEY,
              person     TEXT NOT NULL,
              project_id TEXT NOT NULL,
              name       TEXT NOT NULL,
              type       TEXT NOT NULL,
              size       INTEGER NOT NULL,
              sha256     TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              UNIQUE (person, project_id, sha256)
            )
            """
        )


def _give_keys_to_people(conn: sqlite3.Connection) -> None:
    """Once, for a file from before accounts, when a random sync key was all there
    was to a user. The one used last becomes the first person's. Any others keep
    their key, so they are nobody's but still there."""
    tables = [t for t in ("users", "attachments") if conn.execute(f"PRAGMA table_info({t})").fetchone()]
    for table in tables:
        conn.execute(f"ALTER TABLE {table} RENAME COLUMN sync_key TO person")
    last = conn.execute("SELECT person FROM users ORDER BY updated_at DESC LIMIT 1").fetchone()
    if last:
        conn.execute("INSERT INTO old_keys VALUES (?, '1')", (last["person"],))
        for table in tables:
            conn.execute(f"UPDATE {table} SET person = '1' WHERE person = ?", (last["person"],))


# --- patterns ---

def _read(conn: sqlite3.Connection, person: str) -> list[dict]:
    row = conn.execute("SELECT data FROM users WHERE person = ?", (person,)).fetchone()
    if not row:
        return []
    try:
        return json.loads(row["data"]).get("projects", [])
    except json.JSONDecodeError:
        return []


def load_projects(person: str) -> list[dict]:
    with db() as conn:
        return _read(conn, person)


def old_key_owner(key: str) -> Optional[str]:
    """Whose connector link this was, /mcp/<sync key>, before people signed in."""
    with db() as conn:
        row = conn.execute("SELECT person FROM old_keys WHERE key = ?", (key,)).fetchone()
    return row["person"] if row else None


def update_projects(person: str, change: Callable[[list[dict]], list[dict]]) -> list[dict]:
    """Replace someone's projects with change(projects), as one transaction: the
    write lock is taken before reading, so nothing saved in between is lost.
    The files of deleted projects go with them."""
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        projects = change(_read(conn, person))
        data = json.dumps({"projects": projects}, ensure_ascii=False)
        if len(data.encode("utf-8")) > MAX_BLOB_BYTES:
            raise StoreError("Sync payload too large")
        conn.execute(
            """
            INSERT INTO users (person, data, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(person) DO UPDATE SET
              data = excluded.data, updated_at = excluded.updated_at
            """,
            (person, data, int(time.time() * 1000)),
        )
        deleted = {p["id"] for p in projects if p.get("deletedAt")}
        orphans = [r["id"] for r in conn.execute(
            "SELECT id, project_id FROM attachments WHERE person = ?", (person,)) if r["project_id"] in deleted]
        conn.executemany("DELETE FROM attachments WHERE id = ?", [(id,) for id in orphans])
    for id in orphans:
        (FILES_DIR / id).unlink(missing_ok=True)
    return projects


def merge(server_projects: list[dict], client_projects: list[dict]) -> list[dict]:
    """Last-write-wins per project id, comparing updatedAt."""
    by_id: dict[str, dict] = {p["id"]: p for p in server_projects}
    for cp in client_projects:
        existing = by_id.get(cp["id"])
        if not existing or cp.get("updatedAt", 0) > existing.get("updatedAt", 0):
            by_id[cp["id"]] = cp
    return list(by_id.values())


def add_project(person: str, name: str, raw_text: str) -> dict:
    """Add a new project at its first stitch. Adding the same one again (a chat
    app retrying) returns the first. Raises StoreError if there is no room."""
    now = int(time.time() * 1000)
    project = {
        "id": secrets.token_hex(8), "name": name, "rawText": raw_text,
        # lib.js initialState()
        "cursor": {"blockIndex": 0, "stepIndex": 0, "markerPending": False, "history": []},
        "createdAt": now, "lastOpenedAt": now, "updatedAt": now, "deletedAt": None,
    }

    def add(projects: list[dict]) -> list[dict]:
        nonlocal project
        for p in projects:
            if not p.get("deletedAt") and (p["name"], p["rawText"]) == (name, raw_text):
                project = p
                return projects
        # One over the limit and every later sync from the phone would be rejected.
        if len(projects) >= MAX_PROJECTS:
            raise StoreError("The tracker is full.")
        return projects + [project]

    update_projects(person, add)
    return project


# --- attachments ---

def sniff(head: bytes) -> str:
    """The file's type from its first bytes: what it claims to be isn't trusted,
    since it is served from the app's own address."""
    if b"%PDF-" in head[:1024]:
        return "application/pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"hevc"):
        raise StoreError("HEIC photos can't be shown in most browsers. Save it as a JPEG first.", 415)
    raise StoreError("Only PDFs and photos (JPEG, PNG, WebP or GIF) can be attached.", 415)


def new_temp_file() -> Path:
    return FILES_DIR / f"tmp-{secrets.token_hex(16)}"


def _public(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "name", "type", "size")}


def attachments(person: str) -> dict[str, list[dict]]:
    """Someone's files by project id, oldest first."""
    out: dict[str, list[dict]] = {}
    with db() as conn:
        for r in conn.execute("SELECT * FROM attachments WHERE person = ? ORDER BY created_at, rowid", (person,)):
            out.setdefault(r["project_id"], []).append(_public(r))
    return out


def add_attachment(person: str, project_id: str, name: str, path: Path) -> dict:
    """Attach the file at `path` (from new_temp_file), which is moved or removed.
    The same content twice on one project is one attachment."""
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise StoreError(f"That file is over {MAX_FILE_BYTES // 1024 ** 2} MB.")
        with path.open("rb") as f:
            type = sniff(f.read(1024))
            f.seek(0)
            sha256 = hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") \
                else hashlib.sha256(f.read()).hexdigest()
        name = re.sub(r"[\x00-\x1f\x7f/\\]", "", name).strip()[-200:] or "attachment"
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not any(p["id"] == project_id and not p.get("deletedAt") for p in _read(conn, person)):
                raise StoreError("That pattern isn't on the server.", 404)
            mine = conn.execute("SELECT * FROM attachments WHERE person = ? AND project_id = ?",
                                (person, project_id)).fetchall()
            for r in mine:
                if r["sha256"] == sha256:
                    return _public(r)
            if len(mine) >= MAX_FILES_PER_PROJECT:
                raise StoreError(f"A pattern can have {MAX_FILES_PER_PROJECT} files.")
            used = conn.execute("SELECT COALESCE(SUM(size), 0), COALESCE(SUM(size) FILTER (WHERE person = ?), 0) "
                                "FROM attachments", (person,)).fetchone()
            if used[0] + size > MAX_TOTAL_BYTES or used[1] + size > MAX_PERSON_BYTES:
                raise StoreError("There's no room left for files.")
            id = secrets.token_hex(16)
            conn.execute("INSERT INTO attachments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (id, person, project_id, name, type, size, sha256, int(time.time() * 1000)))
            path.replace(FILES_DIR / id)
        return {"id": id, "name": name, "type": type, "size": size}
    finally:
        path.unlink(missing_ok=True)


def remove_attachment(person: str, id: str) -> bool:
    with db() as conn:
        removed = conn.execute("DELETE FROM attachments WHERE id = ? AND person = ?", (id, person)).rowcount > 0
    if removed:
        (FILES_DIR / id).unlink(missing_ok=True)
    return removed


def find_file(person: str, id: str) -> Optional[dict]:
    if not FILE_ID_RE.match(id):
        return None
    with db() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ? AND person = ?", (id, person)).fetchone()
    return {**_public(row), "path": FILES_DIR / id} if row else None


init()
