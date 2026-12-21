"""RtspSource with its background reader, tested with fake captures (no camera, no FFmpeg)."""

import logging
import os
import threading
import time
from collections.abc import Callable

import numpy as np
import pytest

from app.video import FFMPEG_OPTIONS_ENV, RTSP_FFMPEG_OPTIONS, RtspSource, ThrottledWarning

URI = "rtsp://shopuser:s3cret-pass@192.0.2.10:554/live/ch1"


def frame(value: int) -> np.ndarray:
    return np.full((4, 4, 3), value, dtype=np.uint8)


def wait_until(condition: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.005)


class StreamCapture:
    """Hands out its frames, then blocks like a live stream waiting for the next one."""

    def __init__(self, frames: list[np.ndarray], gate: threading.Event | None = None) -> None:
        self.frames = list(frames)
        self.gate = gate or threading.Event()
        self.released = threading.Event()
        self.reads = 0
        self.reader_threads: set[str] = set()

    def isOpened(self) -> bool:
        return not self.released.is_set()

    def read(self) -> tuple[bool, np.ndarray | None]:
        self.reader_threads.add(threading.current_thread().name)
        if not self.frames:
            self.gate.wait(5.0)
        if self.frames and self.isOpened():
            self.reads += 1
            return True, self.frames.pop(0)
        return False, None

    def release(self) -> None:
        self.reader_threads.add(threading.current_thread().name)
        self.released.set()


class FailingCapture:
    def isOpened(self) -> bool:
        return False

    def read(self) -> tuple[bool, None]:
        return False, None

    def release(self) -> None:
        pass


def test_the_pipeline_gets_the_newest_frame_and_older_ones_are_dropped() -> None:
    capture = StreamCapture([frame(v) for v in (1, 2, 3, 4, 5)])
    source = RtspSource(URI, capture_factory=lambda _: capture, read_timeout=0.05)
    try:
        wait_until(lambda: capture.reads == 5)
        newest = source.read()
        assert newest is not None and int(newest[0, 0, 0]) == 5
        assert source.dropped == 4
        # The same frame is never handed out twice; with nothing new, read() gives up after read_timeout.
        assert source.read() is None
    finally:
        capture.gate.set()
        source.close()


def test_read_waits_for_the_next_frame() -> None:
    capture = StreamCapture([])
    source = RtspSource(URI, capture_factory=lambda _: capture, read_timeout=2.0)
    try:
        # A frame that arrives while read() is waiting is returned at once.
        threading.Timer(0.05, lambda: (capture.frames.append(frame(9)), capture.gate.set())).start()
        started = time.monotonic()
        got = source.read()
        assert got is not None and int(got[0, 0, 0]) == 9
        assert time.monotonic() - started < 1.5
    finally:
        capture.gate.set()
        source.close()


def test_close_stops_the_reader_and_releases_the_capture_from_its_own_thread() -> None:
    capture = StreamCapture([frame(1)])
    source = RtspSource(URI, capture_factory=lambda _: capture, read_timeout=0.05)
    wait_until(lambda: capture.reads == 1)
    assert source.running

    capture.gate.set()  # the camera answers, so the blocked read returns
    source.close()

    assert not source.running
    assert capture.released.is_set()
    assert capture.reader_threads == {"vigilo-rtsp-reader"}
    assert source.read() is None


def test_close_does_not_wait_for_the_reconnect_delay() -> None:
    source = RtspSource(URI, capture_factory=lambda _: FailingCapture(), reconnect_delay=30.0)
    time.sleep(0.05)  # the reader is now waiting before its next attempt
    started = time.monotonic()
    source.close()
    assert time.monotonic() - started < 1.0
    assert not source.running


def test_a_reader_stuck_in_the_camera_does_not_block_close_forever(caplog: pytest.LogCaptureFixture) -> None:
    capture = StreamCapture([])  # read() blocks until the gate opens
    source = RtspSource(URI, capture_factory=lambda _: capture, join_timeout=0.1)
    wait_until(lambda: "vigilo-rtsp-reader" in capture.reader_threads)
    with caplog.at_level(logging.WARNING, logger="app.video"):
        source.close()
    assert "did not stop" in caplog.text
    assert "s3cret-pass" not in caplog.text

    capture.gate.set()  # the camera finally answers: the reader exits and releases the capture
    wait_until(lambda: not source.running)
    assert capture.released.is_set()


def test_switching_sources_stops_the_old_reader() -> None:
    first, second = StreamCapture([frame(1)]), StreamCapture([frame(2)])
    old = RtspSource(URI, capture_factory=lambda _: first)
    first.gate.set()
    old.close()
    new = RtspSource(URI.replace("ch1", "ch0"), capture_factory=lambda _: second, read_timeout=2.0)
    try:
        got = new.read()
        assert got is not None and int(got[0, 0, 0]) == 2
        assert not old.running and new.running
    finally:
        second.gate.set()
        new.close()


def test_tcp_options_are_set_before_the_capture_is_created() -> None:
    seen: list[str | None] = []

    def factory(_: str) -> FailingCapture:
        seen.append(os.environ.get(FFMPEG_OPTIONS_ENV))
        return FailingCapture()

    source = RtspSource(URI, capture_factory=factory, reconnect_delay=0.01)
    wait_until(lambda: len(seen) >= 1)
    source.close()
    assert RTSP_FFMPEG_OPTIONS == "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
    assert seen[0] == RTSP_FFMPEG_OPTIONS


def test_options_set_by_the_user_are_not_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FFMPEG_OPTIONS_ENV, "rtsp_transport;udp")
    source = RtspSource(URI, capture_factory=lambda _: FailingCapture(), reconnect_delay=0.01)
    source.close()
    assert os.environ[FFMPEG_OPTIONS_ENV] == "rtsp_transport;udp"


def test_reconnect_warnings_are_rate_limited_and_masked(caplog: pytest.LogCaptureFixture) -> None:
    attempts = 0

    def factory(_: str) -> FailingCapture:
        nonlocal attempts
        attempts += 1
        return FailingCapture()

    with caplog.at_level(logging.WARNING, logger="app.video"):
        source = RtspSource(URI, capture_factory=factory, reconnect_delay=0.001)
        wait_until(lambda: attempts >= 20)
        source.close()

    warnings = [r.getMessage() for r in caplog.records if "attempting reconnect" in r.getMessage()]
    assert len(warnings) == 1, warnings
    assert "rtsp://***@192.0.2.10:554/live/ch1" in warnings[0]
    assert "s3cret-pass" not in caplog.text and "shopuser" not in caplog.text


def test_an_opencv_error_is_logged_by_type_only_and_the_reader_keeps_going(caplog: pytest.LogCaptureFixture) -> None:
    calls = 0
    capture = StreamCapture([frame(7)])

    def factory(uri: str) -> StreamCapture:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(f"could not open {uri}")
        return capture

    with caplog.at_level(logging.WARNING, logger="app.video"):
        source = RtspSource(URI, capture_factory=factory, reconnect_delay=0.01, read_timeout=2.0)
        try:
            got = source.read()
        finally:
            capture.gate.set()
            source.close()
    assert got is not None and int(got[0, 0, 0]) == 7
    assert "RuntimeError" in caplog.text
    assert "s3cret-pass" not in caplog.text


def test_a_zero_reconnect_delay_does_not_busy_loop() -> None:
    attempts = 0

    def factory(_: str) -> FailingCapture:
        nonlocal attempts
        attempts += 1
        return FailingCapture()

    source = RtspSource(URI, capture_factory=factory, reconnect_delay=0.0)
    time.sleep(0.2)
    source.close()
    # MIN_RECONNECT_DELAY is 10 ms: about 20 attempts in 0.2 s, not hundreds of thousands.
    assert 1 <= attempts <= 30, attempts


def test_throttled_warning_counts_what_it_suppressed() -> None:
    now = [100.0]
    throttle = ThrottledWarning(10.0, now=lambda: now[0])
    assert throttle.check() == 0
    for step in (1.0, 4.0, 9.9):
        now[0] = 100.0 + step
        assert throttle.check() is None
    now[0] = 110.0
    assert throttle.check() == 3
    now[0] = 115.0
    assert throttle.check() is None
