"""
Run with: .venv/bin/python test_server.py
Uses a temp SQLite file so it doesn't touch your real data.
"""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

os.environ["CROCHET_NO_STATIC"] = "1"

from testing import join  # noqa: E402, before server

from fastapi.testclient import TestClient  # noqa: E402

import server as srv  # noqa: E402
import store  # noqa: E402

client = TestClient(srv.app)

results = []
def check(cond, msg):
    results.append((cond, msg))
    print(("PASS" if cond else "FAIL"), msg)


# --- merge() unit tests ---
def t_merge():
    a = [{"id": "1", "updatedAt": 100, "name": "old"}]
    b = [{"id": "1", "updatedAt": 200, "name": "new"}]
    check(store.merge(a, b)[0]["name"] == "new", "merge: newer client wins")
    check(store.merge(b, a)[0]["name"] == "new", "merge: newer server wins (client older)")
    out = store.merge(a, [{"id": "2", "updatedAt": 1, "name": "fresh"}])
    ids = sorted(p["id"] for p in out)
    check(ids == ["1", "2"], "merge: union of ids")

t_merge()


# --- /api/sync round-trip ---
SAM, ALEX = join(srv.accounts, "sam"), join(srv.accounts, "alex")

def t_first_sync():
    r = client.post("/api/sync",
                    json={"projects": [{"id": "p1", "name": "Otto", "rawText": "1: 6 sc",
                                        "cursor": {"rowIndex": 0, "stepIndex": 0, "history": []},
                                        "updatedAt": 1000}]},
                    headers=SAM)
    check(r.status_code == 200, f"first push: 200 ({r.status_code})")
    data = r.json()
    check(len(data["projects"]) == 1, "first push: one project echoed back")
    check(data["projects"][0]["id"] == "p1", "first push: id preserved")

t_first_sync()

def t_second_device_pull():
    r = client.post("/api/sync", json={"projects": []}, headers=SAM)
    data = r.json()
    check(len(data["projects"]) == 1, "second device empty push: gets server's projects")
    check(data["projects"][0]["name"] == "Otto", "second device sees Otto")

t_second_device_pull()

def t_lww():
    # Device B updates with later timestamp
    r = client.post("/api/sync",
                    json={"projects": [{"id": "p1", "name": "Otto v2", "rawText": "1: 8 sc",
                                        "cursor": {"rowIndex": 1, "stepIndex": 0, "history": []},
                                        "updatedAt": 2000}]},
                    headers=SAM)
    check(r.json()["projects"][0]["name"] == "Otto v2", "LWW: newer client overwrites")
    # Device A tries to push an OLDER version
    r = client.post("/api/sync",
                    json={"projects": [{"id": "p1", "name": "Otto stale", "rawText": "1: 1 sc",
                                        "cursor": {"rowIndex": 0, "stepIndex": 0, "history": []},
                                        "updatedAt": 500}]},
                    headers=SAM)
    check(r.json()["projects"][0]["name"] == "Otto v2", "LWW: older client is rejected; server keeps newer")

t_lww()

def t_tombstone():
    r = client.post("/api/sync",
                    json={"projects": [{"id": "p1", "name": "Otto v2", "rawText": "1: 8 sc",
                                        "cursor": {"rowIndex": 0, "stepIndex": 0, "history": []},
                                        "updatedAt": 3000, "deletedAt": 3000}]},
                    headers=SAM)
    p = r.json()["projects"][0]
    check(p.get("deletedAt") == 3000, "tombstone: deletedAt preserved")

t_tombstone()

def t_isolation():
    r = client.post("/api/sync", json={"projects": []}, headers=ALEX)
    check(r.json()["projects"] == [], "isolation: someone else sees none of it")

t_isolation()

def t_signed_out():
    for headers in ({}, {"X-Sync-Key": "a" * 32}, {"cookie": "crochet_session=" + "a" * 32}):
        r = client.post("/api/sync", json={"projects": []}, headers=headers)
        check(r.status_code == 401, f"signed out: 401 ({r.status_code})")

t_signed_out()

def t_whose():
    """A phone says whose patterns it holds, so they can't end up in someone else's account."""
    theirs = [{"id": "p9", "name": "Sam's", "rawText": "1: 6 sc", "cursor": {}, "updatedAt": 1}]
    r = client.post("/api/sync", json={"projects": theirs, "person": "1"}, headers=ALEX)
    check(r.status_code == 409, f"one person's patterns, another signed in: 409 ({r.status_code})")
    r = client.post("/api/sync", json={"projects": [], "person": "2"}, headers=ALEX)
    check((r.status_code, r.json()["person"], r.json()["projects"]) == (200, "2", []), "nothing was saved; sync says who it is for")

t_whose()

def t_old_file():
    """A file from when a sync key was all there was to a user."""
    old = os.path.join(tempfile.mkdtemp(), "old.db")
    main, other = "k" * 32, "z" * 32
    conn = sqlite3.connect(old)
    conn.executescript("""
        CREATE TABLE users (sync_key TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE attachments (id TEXT PRIMARY KEY, sync_key TEXT NOT NULL, project_id TEXT NOT NULL,
          name TEXT NOT NULL, type TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
          created_at INTEGER NOT NULL, UNIQUE (sync_key, project_id, sha256));""")
    conn.execute("INSERT INTO users VALUES (?, '{\"projects\": [{\"id\": \"x\"}]}', 5)", (other,))
    conn.execute("INSERT INTO users VALUES (?, '{\"projects\": [{\"id\": \"mine\"}]}', 9)", (main,))
    conn.execute("INSERT INTO attachments VALUES ('f', ?, 'mine', 'a.pdf', 'application/pdf', 1, 's', 1)", (main,))
    conn.commit()
    conn.close()
    real, store.DB_PATH = store.DB_PATH, old
    for start in ("first", "next"):
        store.init()
        check([p["id"] for p in store.load_projects("1")] == ["mine"], f"old file, {start} start: the key last used is person 1")
        check(store.attachments("1")["mine"][0]["name"] == "a.pdf", f"old file, {start} start: with its files")
        check(not sqlite3.connect(old).execute("SELECT 1 FROM sqlite_master WHERE name = 'old_keys'").fetchall(), f"old file, {start} start: the old keys are gone")
        with store.db() as conn:                # as the version before this left it
            conn.execute("CREATE TABLE old_keys (key TEXT PRIMARY KEY, person TEXT NOT NULL)")
    check([p["id"] for p in store.load_projects(other)] == ["x"], "old file: another key's patterns are kept, for nobody")
    check(store.load_projects("2") == [], "old file: the second person starts with nothing")
    store.DB_PATH = real

t_old_file()

def t_health():
    r = client.get("/api/health")
    check(r.status_code == 200 and r.json() == {"ok": True}, "health: 200 OK")

t_health()

passed = sum(1 for ok, _ in results if ok)
print(f"\n{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
