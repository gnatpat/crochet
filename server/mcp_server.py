"""
The MCP server ChatGPT (or another chat app) connects to, at /mcp/<sync key>.
It can add patterns, name the ones there are and attach files to them. It can't
change or delete anything, so it can't damage a project in progress.
"""
import logging
import re
from typing import Annotated, Any, Callable

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field, WithJsonSchema
from starlette.responses import JSONResponse

import patterns
import remote_file
import store

MCP_PATH = "/mcp"


# What ChatGPT needs to see to hand over a file from the chat, together with the
# openai/fileParams metadata: https://developers.openai.com/apps-sdk/reference
FILE_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("download_url", "file_id", "mime_type", "file_name")},
    "required": ["download_url", "file_id"],
    "additionalProperties": False,
}
FILE_META = {"openai/fileParams": ["file"]}


def attach(key: str, project_id: str, file: Any) -> dict:
    """Fetch a file ChatGPT passed and attach it; StoreError if it can't be."""
    if not isinstance(file, dict) or not isinstance(file.get("download_url"), str):
        raise store.StoreError("The file itself didn't arrive, only a mention of it.", 400)
    path = store.new_temp_file()
    try:
        remote_file.download(file["download_url"], path)
        return store.add_attachment(key, project_id, str(file.get("file_name") or "Pattern"), path)
    finally:
        path.unlink(missing_ok=True)


def sync_key(ctx: Context) -> str:
    return ctx.request_context.request.scope["sync_key"]


def build() -> MCPServer:
    mcp = MCPServer("Crochet tracker")

    @mcp.tool(title="Get the pattern syntax",
              annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def get_pattern_syntax() -> str:
        """The syntax the user's crochet tracker needs patterns in, with conversion
        rules and examples. Read this before converting a pattern for add_pattern."""
        return patterns.syntax_guide()

    @mcp.tool(title="Add a crochet pattern", meta=FILE_META,
              annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                          idempotent_hint=True, open_world_hint=False))
    def add_pattern(
        ctx: Context,
        name: Annotated[str, Field(max_length=256, description="What the pattern makes, e.g. Otto the Octopus.")],
        pattern: Annotated[str, Field(max_length=200_000, description=(
            "The whole pattern, converted to the syntax from get_pattern_syntax."))],
        accept_count_mismatches: Annotated[bool, Field(description=(
            "Save even though some rows' stitch counts don't add up. Only when you have checked "
            "those rows against the source and the source itself is inconsistent."))] = False,
        file: Annotated[Any, WithJsonSchema(FILE_SCHEMA), Field(
            description="The PDF or photo the pattern came from, if the user attached one to this chat.",
            # "default": null would contradict the schema's "type": "object"
            json_schema_extra=lambda schema: schema.pop("default", None))] = None,
    ) -> dict:
        """Add a crochet pattern the user gave you (a PDF, photo, link or text) to their
        tracker as a new project.

        Call get_pattern_syntax first, then convert the whole pattern: every piece,
        round and note. If it came from a PDF or photo in this chat, pass that as file,
        so the user can look things up in the original. The syntax uses US stitch names, so translate a pattern
        written in UK terms. If this reports problems, nothing was saved: fix those
        lines against the source and call it again. Tell the user about any warnings
        in the result, and anything you were unsure how to convert. The pattern shows
        up the next time they open the tracker.
        """
        name = name.strip()
        if not name:
            raise ToolError("Give the project a name.")
        checked = patterns.check(pattern)
        if checked.errors:
            raise ToolError("Not saved. Fix these and try again:\n" + "\n".join(checked.errors))
        if checked.warnings and not accept_count_mismatches:
            raise ToolError(
                "Not saved. These rows' stitch counts don't add up. Check each against the source: "
                "fix it if the conversion is wrong, or if the source itself is inconsistent, call "
                "again with accept_count_mismatches=true.\n" + "\n".join(checked.warnings))
        key = sync_key(ctx)
        try:
            project = store.add_project(key, name, pattern)
        except store.StoreError as e:
            raise ToolError(f"Not saved. {e}") from e
        out = {"saved": name, "pattern_id": project["id"], "rows": checked.rows, "warnings": checked.warnings}
        if file is not None:
            try:
                out["attached"] = attach(key, project["id"], file)["name"]
            except store.StoreError as e:
                out["file_problem"] = (f"The pattern is saved, but its file isn't attached. {e} "
                                       "Try attach_file once, then tell the user if it still fails.")
        return out

    @mcp.tool(title="List crochet patterns",
              annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def list_patterns(ctx: Context) -> dict:
        """The names and ids of the patterns in the user's tracker, most recently used
        first, with the files attached to each. Use it to find the pattern_id for
        attach_file."""
        key = sync_key(ctx)
        files = store.attachments(key)
        projects = [p for p in store.load_projects(key) if not p.get("deletedAt")]
        projects.sort(key=lambda p: p.get("lastOpenedAt") or 0, reverse=True)
        return {"patterns": [{"pattern_id": p["id"], "name": p["name"],
                              "files": [f["name"] for f in files.get(p["id"], [])]} for p in projects]}

    @mcp.tool(title="Attach a file to a pattern", meta=FILE_META,
              annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                          idempotent_hint=True, open_world_hint=False))
    def attach_file(
        ctx: Context,
        pattern_id: Annotated[str, Field(max_length=128, description="From list_patterns or add_pattern.")],
        file: Annotated[Any, WithJsonSchema(FILE_SCHEMA), Field(description="The PDF or photo from this chat.")],
    ) -> dict:
        """Attach a PDF or photo the user gave you in this chat to a pattern already in
        their tracker, so they can look things up in it while they work. One file per
        call. If it isn't clear which pattern they mean, ask."""
        try:
            return {"attached": attach(sync_key(ctx), pattern_id, file)["name"]}
        except store.StoreError as e:
            raise ToolError(f"Not attached. {e}") from e

    return mcp


class McpRoute:
    """Pure ASGI: sends /mcp/<sync key> to the MCP app, ahead of the app's own
    routes. The key is in the path because ChatGPT can't send it in a header."""

    def __init__(self, app, mcp: MCPServer, known_key: Callable[[str], bool]):
        self.app = app
        self.mcp = mcp
        self.known_key = known_key
        self.mcp_app = None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            # Built per lifespan: its session manager runs once per instance.
            # Stateless + plain JSON: nothing to lose on restart, no SSE for nginx
            # to buffer. Host checking off: nginx forwards the public Host header.
            self.mcp_app = self.mcp.streamable_http_app(
                streamable_http_path=MCP_PATH, stateless_http=True, json_response=True,
                transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
            await self.mcp_app(scope, receive, send)
            return
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == MCP_PATH or path.startswith(MCP_PATH + "/")):
            await self.app(scope, receive, send)
            return
        key = path[len(MCP_PATH):].strip("/")
        if not self.known_key(key):
            # No WWW-Authenticate: it would send clients looking for an OAuth server.
            await JSONResponse({"detail": "Unknown sync key. Copy the link from the app's Sync settings."},
                               status_code=401)(scope, receive, send)
            return
        await self.mcp_app({**scope, "path": MCP_PATH, "raw_path": MCP_PATH.encode(), "sync_key": key},
                           receive, send)


class HideSecrets(logging.Filter):
    """uvicorn's access log writes every URL to the journal; mask sync keys and
    file ids, either of which opens something."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            url = re.sub(r"^/mcp/[^?]+", MCP_PATH + "/***", str(args[2]))
            url = re.sub(r"^/api/files/[^?]+", "/api/files/***", url)
            url = re.sub(r"(syncKey=)[^&]*", r"\1***", url)
            record.args = (*args[:2], url, *args[3:])
        return True
