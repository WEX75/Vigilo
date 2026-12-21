import numpy as np
import pytest

from app.schemas import Track
from app.tracker import FakeTracker, PersonTracker, annotate_frame, encode_jpeg, letterbox_640x480
from app.video import DeviceSource, FakeSource, FileSource, RtspSource


class _MockCapture:
 """Simulated cv2.VideoCapture for testing file looping and RTSP reconnects."""

 def __init__(self, frames: list[np.ndarray], *, fail_first: bool = False) -> None:
     self._frames = list(frames)
     self._pos = 0
     self._opened = not fail_first
     self.released = False

 def isOpened(self) -> bool:
     return self._opened

 def read(self) -> tuple[bool, np.ndarray | None]:
     if not self._opened or self._pos >= len(self._frames):
         return False, None
     frame = self._frames[self._pos]
     self._pos += 1
     return True, frame

 def set(self, prop_id: int, value: float) -> bool:
     if value == 0:
         self._pos = 0
     return True

 def release(self) -> None:
     self.released = True
     self._opened = False


def blank_frame(w: int = 320, h: int = 240, color: int = 0) -> np.ndarray:
 return np.full((h, w, 3), color, dtype=np.uint8)


def test_file_source_loops_at_eof() -> None:
 f1 = blank_frame(color=10)
 f2 = blank_frame(color=20)
 src = FileSource("demo.mp4", capture_factory=lambda _: _MockCapture([f1, f2]))

 assert np.array_equal(src.read(), f1)
 assert np.array_equal(src.read(), f2)
 assert np.array_equal(src.read(), f1)
 src.close()


def test_rtsp_source_reconnects_after_drop() -> None:
 f1 = blank_frame(color=55)
 attempts = 0

 def factory(_: str) -> _MockCapture:
     nonlocal attempts
     attempts += 1
     if attempts == 1:
         return _MockCapture([], fail_first=True)
     return _MockCapture([f1])

 # The frame comes from the background reader, so read() waits for it instead of reading inline.
 src = RtspSource("rtsp://example/stream", capture_factory=factory, reconnect_delay=0.01, read_timeout=2.0)
 frame = src.read()
 src.close()
 assert attempts >= 2
 assert frame is not None and np.array_equal(frame, f1)


def test_device_and_fake_source() -> None:
 opened_indices: list[object] = []

 def dev_factory(idx: object) -> _MockCapture:
     opened_indices.append(idx)
     return _MockCapture([blank_frame(color=77)])

 dev = DeviceSource("0", capture_factory=dev_factory)
 assert opened_indices == [0]
 assert dev.read() is not None
 dev.close()

 fake = FakeSource([blank_frame(color=1), blank_frame(color=2)], loop=False)
 assert fake.read() is not None
 assert fake.read() is not None
 assert fake.read() is None


def test_letterbox_annotate_and_encode_jpeg() -> None:
 wide = blank_frame(w=1280, h=720, color=100)
 boxed = letterbox_640x480(wide)
 assert boxed.shape == (480, 640, 3)
 assert int(boxed[0, 320].sum()) == 0
 assert int(boxed[240, 320].sum()) == 300

 tracks = [Track(label="person", confidence=0.9, box=(0.2, 0.2, 0.4, 0.8), track_id=5)]
 annotated = annotate_frame(boxed, tracks)
 assert annotated.shape == (480, 640, 3)

 jpeg = encode_jpeg(annotated)
 assert jpeg.startswith(b"\xff\xd8")


def test_fake_tracker_scripts_frames() -> None:
 t1 = [Track(label="person", confidence=0.88, box=(0.1, 0.1, 0.3, 0.6), track_id=1)]
 tracker = FakeTracker([t1])
 assert tracker.track(blank_frame()) == t1
 assert tracker.track(blank_frame()) == t1
 assert tracker.calls == 2


@pytest.mark.model
def test_real_person_tracker_runs_on_synthetic_frame() -> None:
 tracker = PersonTracker()
 result = tracker.track(letterbox_640x480(blank_frame()))
 assert isinstance(result, list)
