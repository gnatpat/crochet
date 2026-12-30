# Attachments Implementation Plan

> **For agentic workers:** use superpowers:executing-plans. One session, inline.

**Goal:** PDFs and photos on patterns, from the app or ChatGPT, in a built-in viewer.

**Architecture:** Storage moves out of `server.py` into `store.py`, which gains an
attachments table and a files folder. The page gets `attachments.js` (list, cache,
viewer) over vendored PDF.js, and `sw.js` for offline.

**Tech Stack:** pdfjs-dist 6.5.438 legacy build (vendored), Playwright for the browser test.

**Spec:** `docs/superpowers/specs/2026-12-30-attachments-design.md`

## Global Constraints

- Limits: 30 MB a file, 20 a pattern, 1 GB a key, 5 GB in all.
- Every URL in the page is relative or built from the configured sync server.
- Neither the sync key nor a file id appears in a log.

## Review Focus

- A phone that hasn't seen a file yet saves a stitch: the file stays.
- Space or arrow keys with the viewer open: no stitch counted.
- A retried upload or attach: one copy.
- An HTML page named pattern.pdf: refused.
- ChatGPT's download link fails: the pattern is saved and the reply says the file isn't.

### Task 1: `server/store.py`, `server/server.py`, `server/test_files.py`
- `add_attachment(key, project_id, name, path: Path) -> dict`, `attachments(key) -> dict[str, list[dict]]`,
  `remove_attachment(key, id) -> bool`, `find_file(id) -> dict | None`, `StoreError(ValueError)`.
- `POST /api/projects/{id}/files?name=` (raw body), `DELETE` and `GET /api/files/{id}[/name]`;
  `SyncResponse.attachments`. `client_max_body_size = "31m"`.
### Task 2: `server/remote_file.py`, `server/mcp_server.py`, `server/test_mcp.py`
- `download(url, dest: Path)`; tools `list_patterns()`, `attach_file(pattern_id, file)`,
  `add_pattern(..., file=None)`.
### Task 3: `vendor/pdfjs-6.5.438/`, `attachments.js`, `sw.js`, `index.html`
### Task 4: `server/test_browser.py`, `npd.toml [check]`, `README`
- Phone-sized run: attach, 📎, page remembered, back button, keys, search, offline reload, delete.
