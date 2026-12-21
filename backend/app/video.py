"""Video sources (Strategy): RtspSource, FileSource, DeviceSource, and FakeSource."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any, Protocol, get_args

import cv2
import numpy as np

from .rtsp_proxy import ThreadedRtspProxy, camera_address, via_proxy
from .schemas import SourceConfig, SourceKind

logger = logging.getLogger(__name__)

CaptureFactory = Callable[[Any], Any]


def mask_credentials(uri: str) -> str:
 """Hide `user:password@` in a URL, so it can be logged or returned by the API."""
 return re.sub(r"^([a-zA-Z][\w+.-]*://).*@", r"\1***@", uri)


class VideoSource(Protocol):
 kind: str
 uri: str

 def read(self) -> np.ndarray | None:
     """Read the next BGR frame, or None if temporarily unavailable / exhausted."""
     ...

 def close(self) -> None: ...


class _OpenCvSource:
 """Base wrapper around `cv2.VideoCapture` with injectable factory for testing."""

 def __init__(
     self,
     kind: str,
     uri: str,
     target: Any,
     capture_factory: CaptureFactory = cv2.VideoCapture,
 ) -> None:
     self.kind = kind
     self.uri = uri
     self._target = target
     self._factory = capture_factory
     self._cap = self._factory(self._target)

 def _reopen(self) -> None:
     if self._cap is not None:
         try:
             self._cap.release()
         except Exception:
             pass
     self._cap = self._factory(self._target)

 def close(self) -> None:
     if self._cap is not None:
         try:
             self._cap.release()
         except Exception:
             pass
         self._cap = None


def rtsp_proxy_enabled() -> bool:
 """VIGILO_RTSP_PROXY=1: reach RTSP cameras through the local proxy (cameras that ignore OPTIONS)."""
 return os.environ.get("VIGILO_RTSP_PROXY", "").strip().lower() in ("1", "true", "yes", "on")


FFMPEG_OPTIONS_ENV = "OPENCV_FFMPEG_CAPTURE_OPTIONS"
# TCP: no lost UDP packets, so no smeared H.264/H.265 frames. nobuffer and low_delay: FFmpeg does not
# hold frames back in its own buffer, so what we decode is what the camera sent last.
RTSP_FFMPEG_OPTIONS = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
# Even with reconnect_delay=0 the reader pauses this long between attempts, so a camera that refuses
# at once cannot keep a CPU core (and the GIL) busy.
MIN_RECONNECT_DELAY = 0.01


class ThrottledWarning:
 """Lets a repeated warning through at most once per `interval` seconds and counts the rest."""

 def __init__(self, interval: float, now: Callable[[], float] = time.monotonic) -> None:
     self._interval = interval
     self._now = now
     self._last: float | None = None
     self._suppressed = 0

 def check(self) -> int | None:
     """Number of warnings suppressed since the last one if this one may be logged, else None."""
     now = self._now()
     if self._last is not None and now - self._last < self._interval:
         self._suppressed += 1
         return None
     suppressed, self._suppressed, self._last = self._suppressed, 0, now
     return suppressed


class RtspSource:
 """RTSP stream reader. A background thread reads continuously and keeps only the newest frame.

 OpenCV buffers decoded frames; if the pipeline reads slower than the camera sends, it falls further
 and further behind real time. Reading in a separate thread and dropping all but the newest frame keeps
 the delay at one frame. The reader also reconnects when the stream drops.

 With `proxy` (default: VIGILO_RTSP_PROXY, off) OpenCV opens the same address on a local
 RtspProxy, which answers OPTIONS for cameras that never do. `uri` keeps the camera's
 address, so the API and the logs still show the real camera (masked).
 """

 kind = "rtsp"

 def __init__(
     self,
     uri: str,
     capture_factory: CaptureFactory = cv2.VideoCapture,
     reconnect_delay: float = 0.5,
     proxy: bool | None = None,
     *,
     read_timeout: float = 0.5,
     warn_interval: float = 10.0,
     now: Callable[[], float] = time.time,
     join_timeout: float = 2.0,
 ) -> None:
     self.uri = uri
     self._target = uri  # what OpenCV opens: the camera, or the same address on the local proxy
     self._proxy: ThreadedRtspProxy | None = None
     if rtsp_proxy_enabled() if proxy is None else proxy:
         self._proxy = ThreadedRtspProxy(*camera_address(uri))
         self._target = via_proxy(uri, self._proxy.start())
     self._factory = capture_factory
     self._reconnect_delay = max(reconnect_delay, MIN_RECONNECT_DELAY)
     self._read_timeout = read_timeout
     self._now = now
     self._join_timeout = join_timeout
     self._warning = ThrottledWarning(warn_interval)

     # Must be in the environment before the capture is created; a value the user set wins.
     # TCP also keeps the video on the same connection, so it passes through the proxy.
     os.environ.setdefault(FFMPEG_OPTIONS_ENV, RTSP_FFMPEG_OPTIONS)

     self._cap: Any = None  # touched only by the reader thread
     self._changed = threading.Condition()
     self._frame: np.ndarray | None = None
     self._captured = 0  # frames read from the camera
     self._delivered = 0  # value of _captured when read() last returned a frame
     self.dropped = 0  # frames replaced by a newer one before read() took them
     self.last_frame_at: float | None = None  # self._now() when the newest frame arrived

     self._stop = threading.Event()
     self._thread = threading.Thread(target=self._reader_loop, name="vigilo-rtsp-reader", daemon=True)
     try:
         self._thread.start()
     except Exception:
         self._stop_proxy()
         raise

 def _read_from_camera(self) -> np.ndarray | None:
     if self._cap is None:
         self._cap = self._factory(self._target)
     if not self._cap.isOpened():
         return None
     ok, frame = self._cap.read()
     return frame if ok and frame is not None else None

 def _reader_loop(self) -> None:
     try:
         while not self._stop.is_set():
             error: Exception | None = None
             try:
                 frame = self._read_from_camera()
             except Exception as exc:  # an OpenCV error must not end the reader for good
                 frame, error = None, exc
             if frame is None:
                 if not self._stop.is_set():
                     self._reconnect(error)
                 continue
             with self._changed:
                 if self._captured != self._delivered:
                     self.dropped += 1
                 self._frame = frame
                 self._captured += 1
                 self.last_frame_at = self._now()
                 self._changed.notify_all()
     finally:
         self._release()
         with self._changed:
             self._changed.notify_all()

 def _reconnect(self, error: Exception | None) -> None:
     suppressed = self._warning.check()
     if suppressed is not None:
         # Only the error type: OpenCV messages can repeat the URL, password included.
         reason = f" ({type(error).__name__})" if error is not None else ""
         extra = f"; {suppressed} more failed attempts since the last warning" if suppressed else ""
         logger.warning(
             "RTSP stream %s disconnected%s; attempting reconnect%s", mask_credentials(self.uri), reason, extra
         )
     self._release()
     # wait() instead of sleep(), so close() does not have to sit through the delay.
     self._stop.wait(self._reconnect_delay)

 def _release(self) -> None:
     if self._cap is not None:
         try:
             self._cap.release()
         except Exception:
             pass
         self._cap = None

 def read(self) -> np.ndarray | None:
     """The newest frame not returned yet; waits up to read_timeout for one, else None."""
     with self._changed:
         self._changed.wait_for(
             lambda: self._captured != self._delivered or self._stop.is_set() or not self._thread.is_alive(),
             timeout=self._read_timeout,
         )
         if self._captured == self._delivered or self._stop.is_set():
             return None
         self._delivered = self._captured
         return self._frame

 def close(self) -> None:
     """Stop the reader and wait for it. The capture is released by the reader thread itself, because
     OpenCV captures are not safe to use from two threads; a read stuck inside FFmpeg releases it as
     soon as it returns."""
     self._stop.set()
     with self._changed:
         self._changed.notify_all()
     if self._thread is not threading.current_thread():
         self._thread.join(timeout=self._join_timeout)
         if self._thread.is_alive():
             logger.warning(
                 "RTSP reader for %s did not stop within %.1fs; it will exit when the camera answers",
                 mask_credentials(self.uri),
                 self._join_timeout,
             )
     # After the reader: stopping the proxy also closes the connection a stuck read is waiting on.
     self._stop_proxy()

 def _stop_proxy(self) -> None:
     if self._proxy is not None:
         self._proxy.stop()
         self._proxy = None

 @property
 def running(self) -> bool:
     return self._thread.is_alive()


class FileSource(_OpenCvSource):
 """Video file reader that loops back to the first frame at EOF."""

 kind = "file"

 def __init__(
     self,
     uri: str,
     capture_factory: CaptureFactory = cv2.VideoCapture,
 ) -> None:
     super().__init__("file", uri, uri, capture_factory=capture_factory)

 def read(self) -> np.ndarray | None:
     if self._cap is None or not self._cap.isOpened():
         return None
     ok, frame = self._cap.read()
     if ok and frame is not None:
         return frame

     self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
     ok, frame = self._cap.read()
     if ok and frame is not None:
         return frame
     return None


class DeviceSource(_OpenCvSource):
 """Local camera device reader (e.g. URI '0' -> device index 0)."""

 kind = "device"

 def __init__(
     self,
     uri: str = "0",
     capture_factory: CaptureFactory = cv2.VideoCapture,
 ) -> None:
     index = int(uri.strip()) if uri.strip() else 0
     super().__init__("device", uri, index, capture_factory=capture_factory)

 def read(self) -> np.ndarray | None:
     if self._cap is None or not self._cap.isOpened():
         return None
     ok, frame = self._cap.read()
     if ok and frame is not None:
         return frame
     return None


class FakeSource:
 """In-memory video source for tests without cameras or video files."""

 kind = "fake"

 def __init__(
     self,
     frames: Iterable[np.ndarray] = (),
     *,
     uri: str = "fake://camera",
     loop: bool = True,
 ) -> None:
     self.uri = uri
     self._frames: list[np.ndarray] = [f.copy() for f in frames]
     self._loop = loop
     self._index = 0
     self.closed = False

 def push(self, *frames: np.ndarray) -> None:
     self._frames.extend(f.copy() for f in frames)

 def read(self) -> np.ndarray | None:
     if self.closed or not self._frames:
         return None
     if self._index >= len(self._frames):
         if not self._loop:
             return None
         self._index = 0
     frame = self._frames[self._index].copy()
     self._index += 1
     return frame

 def close(self) -> None:
     self.closed = True


def create_video_source(
 config: SourceConfig,
 capture_factory: CaptureFactory = cv2.VideoCapture,
) -> VideoSource:
 """Instantiate the concrete VideoSource matching `config.kind`."""
 if config.kind == "rtsp":
     return RtspSource(config.uri, capture_factory=capture_factory)
 if config.kind == "file":
     return FileSource(config.uri, capture_factory=capture_factory)
 if config.kind == "device":
     return DeviceSource(config.uri, capture_factory=capture_factory)
 raise ValueError(f"unsupported video source kind: {config.kind!r}")


def source_config_from_env() -> SourceConfig:
 """Source used when none is saved: VIGILO_SOURCE_KIND / VIGILO_SOURCE_URI, default device 0."""
 kind = os.environ.get("VIGILO_SOURCE_KIND", "").strip() or "device"
 uri = os.environ.get("VIGILO_SOURCE_URI", "").strip()
 if kind not in get_args(SourceKind):
     raise ValueError(f"VIGILO_SOURCE_KIND must be one of {', '.join(get_args(SourceKind))}, got {kind!r}")
 if not uri:
     if kind != "device":
         raise ValueError(f"VIGILO_SOURCE_URI is required when VIGILO_SOURCE_KIND is {kind!r}")
     uri = "0"
 if kind == "device" and not uri.isdecimal():
     raise ValueError("VIGILO_SOURCE_URI must be a device number when VIGILO_SOURCE_KIND is 'device'")
 return SourceConfig(kind=kind, uri=uri)  # type: ignore[arg-type]
