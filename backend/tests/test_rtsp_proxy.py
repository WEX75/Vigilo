"""RtspProxy against a fake camera that, like the HomeGuard HGWOB-256, never answers OPTIONS."""

from __future__ import annotations

import asyncio
import os
import random
import shutil
import socket
import time
from collections.abc import Awaitable, Callable

import pytest

from app.rtsp_proxy import RtspProxy, camera_address, read_message, via_proxy
from app.video import RTSP_FFMPEG_OPTIONS, RtspSource

SDP = (
    "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Fake camera\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
    "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=fmtp:96 packetization-mode=1\r\n"
    "a=control:trackID=0\r\n"
)


def packet(channel: int, payload: bytes) -> bytes:
    return b"$" + bytes([channel]) + len(payload).to_bytes(2, "big") + payload


class FakeCamera:
    """Answers DESCRIBE (401 without Authorization), SETUP, PLAY, GET_PARAMETER; ignores OPTIONS."""

    def __init__(self, packets: list[bytes] | None = None, hang_up_after_play: bool = False) -> None:
        self.received: list[bytes] = []
        self.connections = 0
        self.packets = packets or []
        self.hang_up_after_play = hang_up_after_play
        self.port = 0
        self._server: asyncio.AbstractServer | None = None

    @property
    def methods(self) -> list[str]:
        return [raw.split(b" ", 1)[0].decode() for raw in self.received if not raw.startswith(b"$")]

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _reply(self, writer: asyncio.StreamWriter, data: bytes) -> None:
        # Sent in random small pieces, as TCP may deliver them.
        rng = random.Random(len(data))
        i = 0
        while i < len(data):
            step = rng.randint(1, 700)
            writer.write(data[i : i + step])
            await writer.drain()
            i += step

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while (message := await read_message(reader)) is not None:
                self.received.append(message.raw)
                if message.interleaved or message.method == "OPTIONS":
                    continue  # the bug: no answer at all
                cseq = message.headers.get("cseq", "0")
                if message.method == "DESCRIBE" and "authorization" not in message.headers:
                    await self._reply(
                        writer,
                        f'RTSP/1.0 401 Unauthorized\r\nCSeq: {cseq}\r\nWWW-Authenticate: Digest realm="cam", '
                        f'nonce="abc"\r\n\r\n'.encode(),
                    )
                elif message.method == "DESCRIBE":
                    body = SDP.encode()
                    await self._reply(
                        writer,
                        f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nContent-Type: application/sdp\r\n"
                        f"Content-Base: rtsp://127.0.0.1:{self.port}/live/ch0/\r\n"
                        f"Content-Length: {len(body)}\r\n\r\n".encode() + body,
                    )
                elif message.method == "SETUP":
                    await self._reply(
                        writer,
                        f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nTransport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n"
                        f"Session: 1234;timeout=60\r\n\r\n".encode(),
                    )
                elif message.method == "PLAY":
                    await self._reply(writer, f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nSession: 1234\r\n\r\n".encode())
                    for p in self.packets:
                        await self._reply(writer, p)
                    if self.hang_up_after_play:
                        break
                else:
                    await self._reply(writer, f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n\r\n".encode())
        finally:
            writer.close()


def request(method: str, cseq: int, *extra: str, url: str = "rtsp://127.0.0.1/live/ch0") -> bytes:
    lines = [f"{method} {url} RTSP/1.0", f"CSeq: {cseq}", "User-Agent: Lavf62.3.100", *extra]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


Scenario = Callable[[FakeCamera, RtspProxy], Awaitable[None]]


def run(scenario: Scenario, camera: FakeCamera | None = None, upstream_port: int | None = None) -> FakeCamera:
    camera = camera or FakeCamera()

    async def main() -> None:
        port = await camera.start()
        proxy = RtspProxy("127.0.0.1", upstream_port or port, connect_timeout=1.0)
        await proxy.start()
        try:
            await asyncio.wait_for(scenario(camera, proxy), timeout=10)
        finally:
            await proxy.close()
            await camera.close()

    asyncio.run(main())
    return camera


async def connect(proxy: RtspProxy) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    assert proxy.port is not None
    return await asyncio.open_connection("127.0.0.1", proxy.port)


def test_options_is_answered_by_the_proxy_without_touching_the_camera() -> None:
    async def scenario(camera: FakeCamera, proxy: RtspProxy) -> None:
        reader, writer = await connect(proxy)
        writer.write(request("OPTIONS", 1))
        reply = await read_message(reader)
        assert reply is not None
        assert reply.start_line == "RTSP/1.0 200 OK"
        assert reply.headers["cseq"] == "1"
        assert "DESCRIBE" in reply.headers["public"]
        writer.close()

    camera = run(scenario)
    assert camera.connections == 0, "the camera is contacted only for real requests"


def test_other_requests_and_answers_pass_byte_for_byte() -> None:
    describe = request("DESCRIBE", 2, "Accept: application/sdp", "x-Odd-Header:  kept as is")
    authorized = request("DESCRIBE", 3, 'Authorization: Digest username="u", response="r"')
    replies = []

    async def scenario(camera: FakeCamera, proxy: RtspProxy) -> None:
        reader, writer = await connect(proxy)
        for raw in (request("OPTIONS", 1), describe, authorized):
            writer.write(raw)
            replies.append(await read_message(reader))
        writer.close()

    camera = run(scenario)
    assert camera.received == [describe, authorized]
    assert replies[1].start_line == "RTSP/1.0 401 Unauthorized"
    assert replies[1].headers["www-authenticate"].startswith("Digest")
    assert replies[2].start_line == "RTSP/1.0 200 OK"
    assert replies[2].raw.endswith(SDP.encode())


def test_video_packets_stay_whole_when_options_keepalives_come_mid_stream() -> None:
    rng = random.Random(4)
    packets = [packet(0, bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 1500)))) for _ in range(60)]
    rtcp = packet(1, b"receiver report")
    received: list = []

    async def scenario(camera: FakeCamera, proxy: RtspProxy) -> None:
        reader, writer = await connect(proxy)
        writer.write(request("SETUP", 2, "Transport: RTP/AVP/TCP;unicast;interleaved=0-1"))
        writer.write(request("PLAY", 3, "Session: 1234"))
        for cseq in range(4, 10):  # keepalives while the video is flowing
            writer.write(request("OPTIONS", cseq, "Session: 1234"))
        writer.write(rtcp)
        while len(received) < 2 + 6 + len(packets):
            message = await read_message(reader)
            assert message is not None
            received.append(message)
        writer.close()

    camera = run(scenario, FakeCamera(packets=packets))
    video = [m.raw for m in received if m.interleaved]
    assert video == packets, "every packet arrives whole and in order"
    options = [m for m in received if not m.interleaved and m.headers.get("public")]
    assert [m.headers["cseq"] for m in options] == ["4", "5", "6", "7", "8", "9"]
    assert camera.methods == ["SETUP", "PLAY"]
    assert camera.received[-1] == rtcp, "client packets (RTCP) reach the camera unchanged"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_unreachable_camera_gets_a_quick_503() -> None:
    async def scenario(camera: FakeCamera, proxy: RtspProxy) -> None:
        reader, writer = await connect(proxy)
        writer.write(request("DESCRIBE", 2))
        reply = await read_message(reader)
        assert reply is not None and reply.start_line == "RTSP/1.0 503 Service Unavailable"
        assert reply.headers["cseq"] == "2"
        assert await read_message(reader) is None, "then the connection is closed"

    run(scenario, upstream_port=free_port())


def test_camera_hanging_up_closes_the_client_connection() -> None:
    async def scenario(camera: FakeCamera, proxy: RtspProxy) -> None:
        reader, writer = await connect(proxy)
        writer.write(request("PLAY", 2))
        assert (await read_message(reader)).start_line == "RTSP/1.0 200 OK"
        assert (await read_message(reader)).interleaved
        assert await read_message(reader) is None

    run(scenario, FakeCamera(packets=[packet(0, b"x" * 10)], hang_up_after_play=True))


def test_the_address_keeps_credentials_path_and_query() -> None:
    uri = "rtsp://user:p%40ss@172.20.10.9:554/live/ch1?channel=1"
    assert via_proxy(uri, 9000) == "rtsp://user:p%40ss@127.0.0.1:9000/live/ch1?channel=1"
    assert via_proxy("rtsp://172.20.10.9/live/ch0", 9000) == "rtsp://127.0.0.1:9000/live/ch0"
    assert camera_address("rtsp://user:x@172.20.10.9/live/ch0") == ("172.20.10.9", 554)
    assert camera_address("rtsp://cam.local:8554/s") == ("cam.local", 8554)


class RecordingCapture:
    def __init__(self, target: str) -> None:
        self.target = target

    def isOpened(self) -> bool:
        return False

    def read(self):
        return False, None

    def release(self) -> None:
        pass


def options_through(port: int) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(request("OPTIONS", 7))
        return s.recv(1024).decode()


def test_rtsp_source_opens_the_camera_through_the_proxy_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIGILO_RTSP_PROXY", "1")
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", raising=False)
    captures: list[RecordingCapture] = []

    def factory(target: str) -> RecordingCapture:
        captures.append(RecordingCapture(target))
        return captures[-1]

    source = RtspSource("rtsp://user:secret@172.20.10.9:554/live/ch1", capture_factory=factory, reconnect_delay=0.05)
    try:
        wait_for_capture(captures)  # the background reader opens the capture
        target = captures[0].target
        assert target.startswith("rtsp://user:secret@127.0.0.1:") and target.endswith("/live/ch1")
        assert source.uri == "rtsp://user:secret@172.20.10.9:554/live/ch1", "the API still shows the camera"
        port = int(target.rsplit(":", 1)[1].split("/")[0])
        assert "RTSP/1.0 200 OK" in options_through(port)
        assert os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] == RTSP_FFMPEG_OPTIONS
    finally:
        source.close()
    assert not source.running
    with pytest.raises(OSError):
        options_through(port)


def test_rtsp_source_without_the_proxy_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIGILO_RTSP_PROXY", raising=False)
    captures: list[RecordingCapture] = []
    source = RtspSource(
        "rtsp://cam/live", capture_factory=lambda t: captures.append(RecordingCapture(t)) or captures[-1]
    )
    try:
        wait_for_capture(captures)
        assert captures[0].target == "rtsp://cam/live"
        # TCP and the newest-frame reader are on with or without the proxy.
        assert os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] == RTSP_FFMPEG_OPTIONS
        assert source.running
    finally:
        source.close()


def wait_for_capture(captures: list[RecordingCapture]) -> None:
    deadline = time.monotonic() + 2.0
    while not captures:
        assert time.monotonic() < deadline, "the reader never opened the capture"
        time.sleep(0.005)


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="ffprobe not installed")
@pytest.mark.parametrize("through_proxy", [False, True])
def test_ffmpeg_gets_past_options_only_through_the_proxy(through_proxy: bool) -> None:
    """FFmpeg (what OpenCV uses) against the fake camera: stuck at OPTIONS without the proxy."""

    async def scenario(camera: FakeCamera, proxy: RtspProxy) -> None:
        port = proxy.port if through_proxy else camera.port
        # No -timeout: its meaning changed between FFmpeg versions. Stopped after 3 s instead;
        # the requests themselves take milliseconds.
        process = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
            f"rtsp://user:secret@127.0.0.1:{port}/live/ch0",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    camera = run(scenario)
    print(f"through_proxy={through_proxy}: the camera received {camera.methods}")
    if through_proxy:
        assert camera.methods[:1] == ["DESCRIBE"] and "OPTIONS" not in camera.methods
        assert {"SETUP", "PLAY"} <= set(camera.methods), camera.methods
    else:
        assert camera.methods == ["OPTIONS"], "without the proxy FFmpeg never gets further"
