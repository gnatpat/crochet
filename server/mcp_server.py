"""
The MCP server ChatGPT (or another chat app) connects to, at /mcp/<sync key>.
It can add patterns and nothing else, so it can't damage a project in progress.
"""
import logging
import re
from typing import Annotated, Callable

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse

import patterns
import spike_files

MCP_PATH = "/mcp"


def build(add_project: Callable[[str, str, str], dict]) -> MCPServer:
    """add_project(sync_key, name, raw_text) saves a project, or raises ValueError."""
    mcp = MCPServer("Crochet tracker")

    @mcp.tool(title="Get the pattern syntax",
              annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def get_pattern_syntax() -> str:
        """The syntax the user's crochet tracker needs patterns in, with conversion
        rules and examples. Read this before converting a pattern for add_pattern."""
        return patterns.syntax_guide()

    @mcp.tool(title="Add a crochet pattern",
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
    ) -> dict:
        """Add a crochet pattern the user gave you (a PDF, photo, link or text) to their
        tracker as a new project.

        Call get_pattern_syntax first, then convert the whole pattern: every piece,
        round and note. The syntax uses US stitch names, so translate a pattern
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
        try:
            add_project(ctx.request_context.request.scope["sync_key"], name, pattern)
        except ValueError as e:
            raise ToolError(f"Not saved. {e}") from e
        return {"saved": name, "rows": checked.rows, "warnings": checked.warnings}

    spike_files.add_to(mcp)  # THROWAWAY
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


class HideSyncKey(logging.Filter):
    """uvicorn's access log writes every URL to the journal; mask the sync key."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            url = re.sub(r"^/mcp/[^?]+", MCP_PATH + "/***", str(args[2]))
            url = re.sub(r"(syncKey=)[^&]*", r"\1***", url)
            record.args = (*args[:2], url, *args[3:])
        return True
