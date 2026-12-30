# Add patterns from ChatGPT over MCP

**Why:** hand ChatGPT a pattern PDF, say "add this", and have it appear in the
tracker, without a paid model key.

**Goals:** an MCP server inside this app that can add a pattern to a user's
synced projects. The OpenRouter converter and typing patterns by hand stay as
they are.

**Non-goals:** editing, deleting or listing existing patterns over MCP. It can
only add, so it cannot damage a project in progress.

## Approaches

- **Inside this app (picked):** reuses the sync data and the parser; same
  token-in-URL setup as instapaper-mcp.
- A separate MCP app: a second deployment sharing this database, for no gain.
- Uploading the PDF to our server to convert: still needs a paid model key.

## Design

- **Connecting:** `<server>/mcp/<sync key>`, copied from the Sync settings page.
  The sync key is already the credential, so there is no new secret. The key is
  masked in uvicorn's access log and nginx's access log is off for this app.
- **Tools:** `get_pattern_syntax` returns the rules from `convert-prompt.js`
  (one source for both converters). `add_pattern` saves a new project.
- **Checking:** the server runs the real `parsePattern` from `lib.js` in an
  embedded JS engine (the server has no Node on the service's PATH). Syntax errors always
  refuse the save. Stitch-count mismatches refuse it unless the caller says the
  source itself is wrong; the result then carries the warnings to tell the user.
- **Seeing it:** the app syncs on open, and now also when it becomes visible.
- **Atomic saves:** load, merge and save happen in one write transaction, so a
  sync and an add cannot overwrite each other.
- **Unknown keys:** a well-formed key that has never synced is refused, so a
  mistyped link does not save patterns nobody will see.
