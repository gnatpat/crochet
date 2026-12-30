# Add patterns over MCP Implementation Plan

> **For agentic workers:** use superpowers:executing-plans. One session, inline.

**Goal:** ChatGPT can add a converted pattern to a user's synced projects.

**Architecture:** An MCP endpoint mounted in the FastAPI app at `/mcp/<sync key>`.
Patterns are checked by the real `lib.js` in QuickJS, then saved through the
same per-key JSON blob the phone syncs with.

**Tech Stack:** `mcp==2.3.0`, `quickjs-ng` (prebuilt wheels; the server's service has no Node).

**Spec:** `docs/superpowers/specs/2026-12-30-mcp-add-pattern-design.md`

## Global Constraints

- The sync key never reaches a log: masked in uvicorn's, nginx's turned off.
- Add only: no tool reads, edits or deletes existing projects.
- `convert-prompt.js` stays the only copy of the syntax rules.

## Review Focus

- `1-999999999: 6 sc` is refused quickly, not left to exhaust memory.
- A retried `add_pattern` returns the first project instead of a duplicate.
- An add at 1000 projects is refused, or every later phone sync would get a 422.
- Two users' connectors calling at once each write only to their own key.
- A row tapped, or a project made, while a sync is in flight survives it.

### Task 1: Pattern checking — `server/patterns.py`, `server/test_mcp.py`

- `check(text: str) -> Checked` with `errors: list[str]`, `warnings: list[str]`, `rows: int`;
  fresh QuickJS context per call, 64 MB and 2 s limits; hitting one is an error.
- `syntax_guide() -> str`: `CONVERT_PROMPT` without its closing "Now convert…" part.
- [ ] Tests: good pattern; unknown token names its line; count mismatch is a warning;
  huge range refused; guide has the grammar and not "Pattern to convert". Then implement, commit.

### Task 2: Atomic saves — `server/server.py`

- `update_projects(key, change: Callable[[list[dict]], list[dict]]) -> list[dict]` under `BEGIN IMMEDIATE`; `/api/sync` uses it.
- `add_project(key, name, raw_text) -> dict`; `known_key(key) -> bool`.
- [ ] Tests: parallel adds and syncs on one key lose nothing; duplicate returns the same id;
  full list refused. Then implement, commit.

### Task 3: Endpoint — `server/mcp_server.py`, `server/server.py`, `npd.toml`

- `build(add_project) -> MCPServer` with `get_pattern_syntax()` and
  `add_pattern(name, pattern, accept_count_mismatches=False)`.
- ASGI `McpRoute` on the app; 401 for a malformed or never-synced key; `HideSyncKey` log filter.
- `[nginx] access_log = false`.
- [ ] Tests: tool list; add then visible through `/api/sync`; errors save nothing; mismatch
  refused, then accepted; bad keys 401; two keys concurrently; log masked. Then implement, commit.

### Task 4: App — `lib.js`, `index.html`, `tests.js`, `README`

- `Crochet.mergeProjects(base, incoming)`: newest `updatedAt` wins per id, ties keep base.
  `applyMerged` merges the server's reply with what is stored now.
- Sync on `visibilitychange` to visible, unless `autoSync === false`.
- Sync settings: "Connect ChatGPT" copies the link, after a successful sync.
- [ ] `tests.js` for the merge; headless Chromium for the copy button, and for a pattern
  added over MCP appearing on return to the app. README section. Commit.
