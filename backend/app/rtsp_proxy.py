"""Local RTSP proxy for cameras that never answer OPTIONS (HomeGuard HGWOB-256).

RTSP is a text protocol over TCP, close to HTTP: the client sends OPTIONS, DESCRIBE,
SETUP and PLAY; after PLAY the video arrives on the same connection as binary
"interleaved" packets ('$', channel, 2-byte length, data). FFmpeg, and so OpenCV, always
starts with OPTIONS and waits for the answer; this camera never sends one, so the
connection hangs before DESCRIBE.

The proxy listens on 127.0.0.1, answers OPTIONS itself and forwards every other byte to
the camera unchanged, in both directions. It reads whole messages (an RTSP request or
response, or one interleaved packet), so its own OPTIONS answers never land in the middle
of a video packet. The camera is contacted only when the first non-OPTIONS request
arrives. Standard library only.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)

DEFAULT_RTSP_PORT = 554
PUBLIC_METHODS = "OPTIONS, DESCRIBE, SETUP, TEARDOWN, PLAY, PAUSE, GET_PARAMETER, SET_PARAMETER"
MAX_HEADER_BYTES = 64 * 1024


@dataclass
class RtspMessage:
    raw: bytes
    interleaved: bool = False
    start_line: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def method(self) -> str:
        return self.start_line.split(" ", 1)[0].upper() if not self.interleaved else ""


async def read_message(reader: asyncio.StreamReader) -> RtspMessage | None:
    """One whole RTSP message or interleaved packet, or None at the end of the stream."""
    try:
        first = await reader.readexactly(1)
        if first == b"$":
            header = await reader.readexactly(3)
            payload = await reader.readexactly(int.from_bytes(header[1:3], "big"))
            return RtspMessage(raw=first + header + payload, interleaved=True)
        head = first + await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    except asyncio.LimitOverrunError as exc:
        raise ValueError("RTSP header too long") from exc

    lines = head.decode("latin-1").split("\r\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0") or 0)
    try:
        body = await reader.readexactly(length) if length > 0 else b""
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    return RtspMessage(raw=head + body, start_line=lines[0], headers=headers)


def options_response(request: RtspMessage) -> bytes:
    cseq = request.headers.get("cseq", "0")
    return f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nPublic: {PUBLIC_METHODS}\r\n\r\n".encode("latin-1")


def error_response(request: RtspMessage, status: str) -> bytes:
    cseq = request.headers.get("cseq", "0")
    return f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\n\r\n".encode("latin-1")


class RtspProxy:
    """asyncio server: one camera connection per client connection."""

    def __init__(
        self,
        upstream_host: str,
        upstream_port: int = DEFAULT_RTSP_PORT,
        *,
        listen_host: str = "127.0.0.1",
        listen_port: int = 0,
        connect_timeout: float = 5.0,
    ) -> None:
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self._listen = (listen_host, listen_port)
        self._connect_timeout = connect_timeout
        self._server: asyncio.AbstractServer | None = None
        self.port: int | None = None

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, *self._listen, limit=MAX_HEADER_BYTES)
        self.port = self._server.sockets[0].getsockname()[1]
        logger.info("RTSP proxy on 127.0.0.1:%s for the camera at %s:%s", self.port, self.upstream_host, self.upstream_port)
        return self.port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        write_lock = asyncio.Lock()
        upstream: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        pump: asyncio.Task[None] | None = None

        async def to_client(data: bytes) -> None:
            async with write_lock:  # whole messages only, never interleaved with each other
                client_writer.write(data)
                await client_writer.drain()

        async def camera_to_client(reader: asyncio.StreamReader) -> None:
            try:
                while (message := await read_message(reader)) is not None:
                    await to_client(message.raw)
            except (ConnectionError, ValueError) as exc:
                logger.warning("RTSP proxy: camera stream ended: %s", type(exc).__name__)
            finally:
                client_writer.close()  # the camera hung up: let the client see it at once

        try:
            while (message := await read_message(client_reader)) is not None:
                if message.method == "OPTIONS":
                    await to_client(options_response(message))
                    continue
                if upstream is None:
                    try:
                        upstream = await asyncio.wait_for(
                            asyncio.open_connection(self.upstream_host, self.upstream_port, limit=MAX_HEADER_BYTES),
                            self._connect_timeout,
                        )
                    except (OSError, asyncio.TimeoutError) as exc:
                        logger.warning(
                            "RTSP proxy: camera %s:%s unreachable (%s)",
                            self.upstream_host,
                            self.upstream_port,
                            type(exc).__name__,
                        )
                        if not message.interleaved:
                            await to_client(error_response(message, "503 Service Unavailable"))
                        break
                    pump = asyncio.create_task(camera_to_client(upstream[0]))
                upstream[1].write(message.raw)
                await upstream[1].drain()
        except (ConnectionError, ValueError) as exc:
            logger.warning("RTSP proxy: client stream ended: %s", type(exc).__name__)
        finally:
            if pump is not None:
                pump.cancel()
                with contextlib.suppress(asyncio.CancelledError, ConnectionError):
                    await pump
            if upstream is not None:
                upstream[1].close()
            client_writer.close()


class ThreadedRtspProxy:
    """RtspProxy on its own event loop in a daemon thread, for the synchronous video pipeline."""

    def __init__(self, upstream_host: str, upstream_port: int = DEFAULT_RTSP_PORT, **kwargs: object) -> None:
        self._proxy = RtspProxy(upstream_host, upstream_port, **kwargs)  # type: ignore[arg-type]
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="rtsp-proxy", daemon=True)

    def start(self) -> int:
        self._thread.start()
        return asyncio.run_coroutine_threadsafe(self._proxy.start(), self._loop).result(timeout=5.0)

    def stop(self) -> None:
        if not self._thread.is_alive():
            return
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._proxy.close(), self._loop).result(timeout=5.0)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)


def camera_address(uri: str) -> tuple[str, int]:
    parts = urlsplit(uri)
    if not parts.hostname:
        raise ValueError("RTSP address without a host")
    return parts.hostname, parts.port or DEFAULT_RTSP_PORT


def via_proxy(uri: str, proxy_port: int) -> str:
    """Same URI (credentials, path, query) with the host replaced by the local proxy."""
    parts = urlsplit(uri)
    userinfo = parts.netloc.rpartition("@")[0]
    netloc = f"{userinfo}@127.0.0.1:{proxy_port}" if userinfo else f"127.0.0.1:{proxy_port}"
    return urlunsplit(parts._replace(netloc=netloc))
