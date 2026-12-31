"""
Crochet tracker sync server.

People sign in with a name and password (natpat-kit), and each has their own
patterns. What is stored, and how uploads are merged, is in store.py.

Quick start (with uv):
    cd server
    uv sync                              # install runtime deps
    uv run server.py                     # start on 127.0.0.1:8000
    # or:
    uv run uvicorn server:app --port 8000

Run the tests:
    uv run --group dev test_server.py
    uv run --group dev test_mcp.py
    uv run --group dev test_files.py
    uv run --group dev test_browser.py

Chat apps connect to /mcp to add patterns (see mcp_server.py), and sign in there.

Env vars it needs (natpat-kit's README says more):
    ACCOUNTS_DB=/path/to/accounts.db  Who can sign in
    PUBLIC_URL=http://localhost:8000  Where the app is
    DEV_MODE=1                        On a laptop: open, as person 1, while there are no accounts

Optional env vars:
    CROCHET_DB=/path/to/crochet.db    SQLite file (default: ./crochet.db)
    CROCHET_FILES=/path/to/files      Attachments (default: files/ next to the database)
    CROCHET_STATIC=/path/to/frontend  Serve frontend files from here
                                      (default: parent dir; the index.html lives there)
    CROCHET_NO_STATIC=1               API only, no static file serving
    CROCHET_HOST=0.0.0.0              uvicorn host when run via `python server.py`
    CROCHET_PORT=8000                 uvicorn port

Nginx example (proxying both API and static through one location):
    location /crochet/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_set_header Host $host;
    }
"""
import logging
import os
import re
from pathlib import Path
from typing import Annotated, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from natpat_kit import AccountGate, Accounts, McpRoute, person
from pydantic import BaseModel, Field

import mcp_server
import store

STATIC_DIR = os.environ.get("CROCHET_STATIC", str(Path(__file__).resolve().parent.parent))
NO_STATIC = os.environ.get("CROCHET_NO_STATIC") == "1"


class Project(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(max_length=256)
    rawText: str = Field(max_length=200_000)
    cursor: dict
    createdAt: Optional[int] = None
    lastOpenedAt: Optional[int] = None
    updatedAt: int
    deletedAt: Optional[int] = None


class SyncRequest(BaseModel):
    # Whose patterns the phone holds, once it has synced.
    person: Optional[str] = None
    projects: list[Project] = Field(max_length=store.MAX_PROJECTS)


class SyncResponse(BaseModel):
    person: str
    projects: list[Project]
    attachments: dict[str, list[dict]]


accounts = Accounts(cookie_prefix="crochet")
app = FastAPI(title="Crochet sync")
# The last one added sees a request first.
app.add_middleware(AccountGate, accounts=accounts, title="Crochet tracker", accent="#0070c9",
                   open={"/api/health"})
app.add_middleware(McpRoute, server=mcp_server.build(), tokens=accounts, old_links=mcp_server.OldLinks())
logging.getLogger("uvicorn.access").addFilter(mcp_server.HideSecrets())


def signed_in(request: Request) -> str:
    return person(request)


Me = Annotated[str, Depends(signed_in)]


@app.exception_handler(store.StoreError)
def refused(request: Request, e: store.StoreError):
    return JSONResponse({"detail": str(e)}, status_code=e.status)


@app.post("/api/sync", response_model=SyncResponse)
def sync(payload: SyncRequest, me: Me):
    if payload.person not in (None, me):
        raise HTTPException(409, "Someone else is signed in now.")
    incoming = [p.model_dump() for p in payload.projects]
    projects = store.update_projects(me, lambda current: store.merge(current, incoming))
    return {"person": me, "projects": projects, "attachments": store.attachments(me)}


@app.post("/api/projects/{project_id}/files")
async def upload_file(project_id: str, name: str, request: Request, me: Me):
    """The request body is the file itself."""
    path = store.new_temp_file()
    try:
        size = 0
        with path.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > store.MAX_FILE_BYTES:
                    raise store.StoreError(f"That file is over {store.MAX_FILE_BYTES // 1024 ** 2} MB.")
                f.write(chunk)
        added = await run_in_threadpool(store.add_attachment, me, project_id, name, path)
    finally:
        path.unlink(missing_ok=True)
    return {"added": added, "attachments": (await run_in_threadpool(store.attachments, me)).get(project_id, [])}


@app.delete("/api/files/{file_id}")
def delete_file(file_id: str, me: Me):
    if not store.remove_attachment(me, file_id):
        raise HTTPException(404)
    return {"ok": True}


# The name is only there so the browser has something to call the file.
@app.get("/api/files/{file_id}")
@app.get("/api/files/{file_id}/{name}")
def get_file(file_id: str, me: Me, name: str = ""):
    found = store.find_file(me, file_id)
    if not found or not found["path"].is_file():
        raise HTTPException(404)
    return FileResponse(found["path"], media_type=found["type"], headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(found['name'], safe='')}",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, max-age=31536000, immutable",
    })


@app.get("/api/health")
def health():
    return {"ok": True}


if not NO_STATIC:
    # Revalidated each time, so a deploy can't leave an old script with a new page.
    REVALIDATE = {"Cache-Control": "no-cache"}

    vendor = Path(STATIC_DIR) / "vendor"
    if vendor.is_dir():
        app.mount("/vendor", StaticFiles(directory=vendor))

    SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")

    @app.get("/")
    def index():
        path = Path(STATIC_DIR) / "index.html"
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers=REVALIDATE)

    @app.get("/{filename}")
    def static_file(filename: str):
        if not SAFE_NAME.match(filename):
            raise HTTPException(404)
        path = Path(STATIC_DIR) / filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers=REVALIDATE)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("CROCHET_HOST", "127.0.0.1"),
        port=int(os.environ.get("CROCHET_PORT", "8000")),
    )
