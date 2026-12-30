"""Fetches a file ChatGPT points at, without letting the link reach inside."""
import http.client
import ipaddress
import socket
import ssl
import time
from pathlib import Path
from urllib.parse import urlsplit

import store

TIMEOUT_SECONDS = 20
DEADLINE_SECONDS = 90


def public_address(host: str) -> str:
    ip = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)[0][4][0]
    if not ipaddress.ip_address(ip).is_global:
        raise store.StoreError("The file's link isn't on the public internet.", 400)
    return ip


def download(url: str, dest: Path) -> None:
    """Save an https URL to dest. Connects to the very address it checked and
    follows no redirects, so a link can't be pointed at this server's network."""
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443):
            raise store.StoreError("The file's link isn't a plain https one.", 400)
        ip = public_address(parts.hostname)
        conn = http.client.HTTPSConnection(parts.hostname, timeout=TIMEOUT_SECONDS)
        conn.sock = ssl.create_default_context().wrap_socket(
            socket.create_connection((ip, 443), timeout=TIMEOUT_SECONDS), server_hostname=parts.hostname)
        try:
            conn.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
            r = conn.getresponse()
            if r.status != 200:
                raise store.StoreError(f"Downloading the file failed (HTTP {r.status}).", 400)
            deadline, size = time.monotonic() + DEADLINE_SECONDS, 0
            with dest.open("wb") as f:
                while chunk := r.read(256 * 1024):
                    size += len(chunk)
                    if size > store.MAX_FILE_BYTES:
                        raise store.StoreError(f"That file is over {store.MAX_FILE_BYTES // 1024 ** 2} MB.")
                    if time.monotonic() > deadline:
                        raise store.StoreError("Downloading the file took too long.", 400)
                    f.write(chunk)
        finally:
            conn.close()
    except store.StoreError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as e:
        # Not the exception's text: it can hold the link, which opens the file.
        raise store.StoreError(f"Downloading the file failed ({type(e).__name__}).", 400) from None
