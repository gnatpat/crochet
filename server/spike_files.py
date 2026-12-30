"""
THROWAWAY: finds out whether ChatGPT hands a connector the files in a chat.
Downloads the file, reports what arrived and saves nothing. Remove after the test.
"""
import http.client
import ipaddress
import json
import logging
import socket
import ssl
from typing import Annotated, Any
from urllib.parse import urlsplit

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import WithJsonSchema

log = logging.getLogger("crochet.spike")
MAX_BYTES = 30 * 1024 * 1024

FILE_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("download_url", "file_id", "mime_type", "file_name")},
    "required": ["download_url", "file_id"],
    "additionalProperties": False,
}


def fetch(url: str) -> tuple[int, str, bytes]:
    """GET an https URL on the public internet only. Connects to the address it
    checked, and doesn't follow redirects, so it can't be pointed at this server."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443):
        raise ValueError("not a plain https URL")
    ip = socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)[0][4][0]
    if not ipaddress.ip_address(ip).is_global:
        raise ValueError("not a public address")
    conn = http.client.HTTPSConnection(parts.hostname, timeout=20)
    conn.sock = ssl.create_default_context().wrap_socket(
        socket.create_connection((ip, 443), timeout=20), server_hostname=parts.hostname)
    try:
        conn.request("GET", parts.path + (f"?{parts.query}" if parts.query else ""))
        r = conn.getresponse()
        return r.status, r.getheader("content-type") or "", r.read(MAX_BYTES + 1)
    finally:
        conn.close()


def add_to(mcp) -> None:
    @mcp.tool(title="Test sending a file", meta={"openai/fileParams": ["file"]},
              annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def test_file_upload(file: Annotated[Any, WithJsonSchema(FILE_SCHEMA)]) -> dict:
        """Test whether a file the user attached to this chat (such as a PDF) reaches
        the crochet tracker. Pass the attached file. Nothing is saved. Tell the user
        exactly what this returns."""
        if not isinstance(file, dict):
            log.info("file arrived as %s: %.80r", type(file).__name__, file)
            raise ToolError(f"Got a {type(file).__name__}, not a file object: {str(file)[:80]}")
        url = str(file.get("download_url", ""))
        seen = {"fields": sorted(file), "host": urlsplit(url).hostname,
                "file_name": file.get("file_name"), "mime_type": file.get("mime_type")}
        log.info("file arrived: %s", json.dumps(seen))
        try:
            status, ctype, body = fetch(url)
        except (OSError, ValueError, http.client.HTTPException) as e:
            log.info("download failed: %s", type(e).__name__)
            raise ToolError(f"Arrived as {seen}, but the download failed: {type(e).__name__}") from e
        out = {**seen, "http_status": status, "content_type": ctype, "bytes": len(body),
               "is_pdf": body.startswith(b"%PDF-")}
        log.info("downloaded: %s", json.dumps(out))
        return out
