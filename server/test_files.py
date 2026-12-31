"""
Run with: uv run --group dev test_files.py
Attachments over the HTTP API. Uses a temp folder.
"""
import logging
import sys
from concurrent.futures import ThreadPoolExecutor

from testing import join  # noqa: E402, before server

from fastapi.testclient import TestClient  # noqa: E402

import server as srv  # noqa: E402
import store  # noqa: E402

client = TestClient(srv.app)
results = []
def check(cond, msg):
    results.append((cond, msg))
    print(("PASS" if cond else "FAIL"), msg)

SAM, ALEX = join(srv.accounts, "sam"), join(srv.accounts, "alex")
PDF = b"%PDF-1.4\nhello"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20

def sync(who=SAM, *projects):
    return client.post("/api/sync", json={"projects": list(projects)}, headers=who).json()

def project(id, updated=1, **kw):
    return {"id": id, "name": id, "rawText": "1: 6 sc", "cursor": {}, "updatedAt": updated, **kw}

def upload(pid, body, name="a.pdf", who=SAM):
    return client.post(f"/api/projects/{pid}/files", params={"name": name}, content=body, headers=who)

def get(path, who=SAM):
    return client.get(path, headers=who)

def on_disk():
    return sorted(p.name for p in store.FILES_DIR.iterdir())

def t_round_trip():
    check(sync(SAM, project("p1"), project("p2"))["attachments"] == {}, "sync: no attachments to begin with")
    sync(ALEX, project("p1"))
    r = upload("p1", PDF, "Otto é.pdf")
    check(r.status_code == 200, f"upload: 200 ({r.status_code})")
    f = r.json()["attachments"][0]
    check((f["name"], f["type"], f["size"]) == ("Otto é.pdf", "application/pdf", len(PDF)), "upload: name, type and size")
    check(sync()["attachments"] == {"p1": [f]}, "sync: lists it under its pattern")
    check(sync(ALEX)["attachments"] == {}, "sync: someone else's same-named pattern doesn't get it")
    g = get(f"/api/files/{f['id']}/anything.pdf")
    check(g.content == PDF and g.headers["content-type"] == "application/pdf", "download: same bytes and type")
    check(g.headers["x-content-type-options"] == "nosniff" and g.headers["content-disposition"].startswith("inline"),
          "download: opens in the browser, type not guessed")
    check(get(f"/api/files/{f['id']}").status_code == 200, "download: name is optional")
    check(get(f"/api/files/{f['id']}", ALEX).status_code == 404 and get(f"/api/files/{f['id']}", {}).status_code == 401,
          "download: only by whoever it belongs to")

    # The case that rules out keeping the list inside the pattern
    sync(SAM, project("p1", updated=99))
    check(len(sync()["attachments"]["p1"]) == 1, "a phone that hasn't seen the file saves a stitch: file stays")

    check(len(upload("p1", PDF, "again.pdf").json()["attachments"]) == 1, "same content twice: one copy")
    check(upload("p1", PNG, "photo.png").json()["attachments"][1]["type"] == "image/png", "a photo works too")

def t_refusals():
    before = on_disk()
    check(upload("p1", b"<html><script>", "evil.pdf").status_code == 415, "HTML named .pdf: refused")
    r = upload("p1", b"\0\0\0\x18ftypheic" + b"0" * 9, "a.heic")
    check(r.status_code == 415 and "HEIC" in r.json()["detail"], "HEIC: refused, says why")
    check(upload("p1", b"").status_code == 415, "empty: refused")
    check(upload("nope", PDF).status_code == 404, "unknown pattern: 404")
    check(upload("p1", PDF, who={}).status_code == 401, "signed out: 401")
    big = store.MAX_FILE_BYTES
    store.MAX_FILE_BYTES = 100
    check(upload("p1", PDF + b"0" * 200).status_code == 413, "too big: 413")
    store.MAX_FILE_BYTES = big
    cap = store.MAX_TOTAL_BYTES
    store.MAX_TOTAL_BYTES = 40
    check(upload("p1", PDF + b"x" * 30).status_code == 413, "server full: 413")
    store.MAX_TOTAL_BYTES = cap
    check(on_disk() == before, "refused files leave nothing behind")
    for i in range(25):
        last = upload("p2", PDF + str(i).encode())
    check(last.status_code == 413 and len(sync()["attachments"]["p2"]) == store.MAX_FILES_PER_PROJECT, "20 files a pattern")
    for bad in ("../crochet.db", "x" * 32, "%2e%2e%2fcrochet.db"):
        check(get(f"/api/files/{bad}").status_code == 404, f"download {bad}: 404")

def t_delete():
    f = sync()["attachments"]["p1"][0]
    check(client.delete(f"/api/files/{f['id']}", headers=ALEX).status_code == 404, "delete: not by someone else")
    r = client.delete(f"/api/files/{f['id']}", headers=SAM)
    check(r.status_code == 200 and f["id"] not in on_disk(), "delete: gone from disk")
    check(get(f"/api/files/{f['id']}").status_code == 404, "delete: link stops working")
    out = sync(SAM, project("p2", updated=500, deletedAt=500))
    check("p2" not in out["attachments"] and len(on_disk()) == 1, "deleting a pattern deletes its files")
    check(upload("p2", PDF).status_code == 404, "deleted pattern: can't attach")

def t_parallel():
    sync(SAM, project("p3"))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: upload("p3", PDF + bytes([65 + i])), range(12)))
    check(len(sync()["attachments"]["p3"]) == 12, "parallel uploads all land")

def t_static():
    r = get("/lib.js")
    check(r.headers["cache-control"] == "no-cache", "page and scripts are always revalidated")
    r = get("/vendor/pdfjs-6.5.438/pdf.min.mjs")
    check(r.status_code == 200 and "javascript" in r.headers["content-type"], "PDF.js is served as a script")
    check(get("/vendor/../server/server.py").status_code == 404, "vendor can't be escaped")
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("1", "GET", "/api/files/abc123/Otto.pdf", "1.1", 200), None)
    for f in logging.getLogger("uvicorn.access").filters:
        f.filter(rec)
    check("abc123" not in rec.getMessage() and "/api/files/***" in rec.getMessage(), "file ids are masked in the log")

for t in (t_round_trip, t_refusals, t_delete, t_parallel, t_static):
    t()
passed = sum(1 for ok, _ in results if ok)
print(f"\n{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
