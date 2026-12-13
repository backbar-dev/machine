#!/usr/bin/env python3
"""egress_proxy: a CONNECT-only proxy that lets the reviewer reach the Anthropic API and nothing else.

The reviewer's container sits on a Docker network with no route out. This proxy
sits on that network and on one that does reach out, and it tunnels a CONNECT
request only to a host on the allowlist, and only to port 443. Every other
request is refused and logged as `REFUSED host:port`, so the first real run
shows which host `claude` needed that is not listed. It never sees the traffic
inside the tunnel and holds no credential.

Environment: PROXY_ALLOW, a comma list of hosts (default api.anthropic.com);
PROXY_PORT (default 3128). Only the standard library is used.
"""

from __future__ import annotations

import asyncio
import os
import sys

DEFAULT_ALLOW = ("api.anthropic.com",)
IDLE_SECONDS = 600
MAX_CONNECTIONS = 64


def log(msg: str) -> None:
    print(msg, flush=True)


async def pipe(reader, writer) -> None:
    try:
        while True:
            data = await asyncio.wait_for(reader.read(65536), IDLE_SECONDS)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


async def handle(reader, writer, allow: set, connect, limit: asyncio.Semaphore) -> None:
    async with limit:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            while True:  # discard the request headers
                header = await asyncio.wait_for(reader.readline(), 10)
                if header in (b"\r\n", b"\n", b""):
                    break
            parts = line.decode("latin-1").split()
            if len(parts) != 3 or parts[0] != "CONNECT":
                log(f"REFUSED method {parts[0] if parts else '?'}")
                writer.write(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            host, _, port = parts[1].rpartition(":")
            if host.lower() not in allow or port != "443":
                log(f"REFUSED {host}:{port}")
                writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            try:
                up_reader, up_writer = await asyncio.wait_for(connect(host, 443), 15)
            except (asyncio.TimeoutError, OSError):
                log(f"UNREACHABLE {host}:443")
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            log(f"ALLOWED {host}:443")
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
            except OSError:
                pass


async def serve(host: str, port: int, allow, connect=asyncio.open_connection, ready=None):
    allowed = {h.strip().lower() for h in allow if h.strip()}
    limit = asyncio.Semaphore(MAX_CONNECTIONS)
    server = await asyncio.start_server(lambda r, w: handle(r, w, allowed, connect, limit), host, port)
    if ready is not None:
        ready(server.sockets[0].getsockname()[1])
    async with server:
        await server.serve_forever()


def main() -> int:
    allow = os.environ.get("PROXY_ALLOW", "") or ",".join(DEFAULT_ALLOW)
    port = int(os.environ.get("PROXY_PORT", "3128"))
    log(f"egress proxy allows {allow} on port {port}")
    asyncio.run(serve("0.0.0.0", port, allow.split(",")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
