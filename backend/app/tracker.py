"""Person detection and ByteTrack tracking (Strategy) plus 640x480 MJPEG rendering."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Sequence
from typing import Any, Protocol

import cv2
import numpy as np

from .schemas import Track

logger = logging.getLogger(__name__)

FRAME_WIDTH = 640
FRAME_HEIGHT = 480
DEFAULT_WEIGHTS = "yolo11n.pt"
DEFAULT_CONF = 0.25


def _clamp(value: float) -> float:
 return min(1.0, max(0.0, float(value)))


def letterbox_640x480(frame: np.ndarray) -> np.ndarray:
 """Fit `frame` inside a 640x480 BGR canvas preserving aspect ratio."""
 h, w = frame.shape[:2]
 if h == FRAME_HEIGHT and w == FRAME_WIDTH:
     return frame.copy()

 scale = min(FRAME_WIDTH / w, FRAME_HEIGHT / h)
 new_w = max(1, int(round(w * scale)))
 new_h = max(1, int(round(h * scale)))
 resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LINEAR)

 canvas = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
 x_offset = (FRAME_WIDTH - new_w) // 2
 y_offset = (FRAME_HEIGHT - new_h) // 2
 canvas[y_offset : y_offset + new_h, x_offset : x_offset + new_w] = resized
 return canvas


# COCO limbs: arms, shoulders, torso, hips, legs.
SKELETON = ((5, 7), (7, 9), (6, 8), (8, 10), (5, 6), (5, 11), (6, 12), (11, 12), (11, 13), (13, 15), (12, 14), (14, 16))
SKELETON_MIN_CONF = 0.5


def _draw_skeleton(frame: np.ndarray, keypoints: Sequence[tuple[float, float, float]]) -> None:
 h, w = frame.shape[:2]
 points = [
     (int(round(x * w)), int(round(y * h))) if c >= SKELETON_MIN_CONF else None for x, y, c in keypoints
 ]
 for a, b in SKELETON:
     if a < len(points) and b < len(points) and points[a] and points[b]:
         cv2.line(frame, points[a], points[b], (248, 189, 56), 2, cv2.LINE_AA)
 for point in points:
     if point:
         cv2.circle(frame, point, 3, (248, 189, 56), -1, cv2.LINE_AA)


def annotate_frame(frame: np.ndarray, tracks: Sequence[Track]) -> np.ndarray:
 """Draw person boxes, track IDs and, for analyzed people, the pose skeleton on a 640x480 frame."""
 annotated = frame.copy()
 h, w = annotated.shape[:2]
 for track in tracks:
     if track.keypoints:
         _draw_skeleton(annotated, track.keypoints)
     x1, y1, x2, y2 = track.box
     px1 = int(round(x1 * w))
     py1 = int(round(y1 * h))
     px2 = int(round(x2 * w))
     py2 = int(round(y2 * h))
     cv2.rectangle(annotated, (px1, py1), (px2, py2), (34, 197, 94), 2)
     tag = f"person #{track.track_id}" if track.track_id is not None else "person"
     text_y = max(16, py1 - 6)
     cv2.putText(
         annotated,
         tag,
         (px1, text_y),
         cv2.FONT_HERSHEY_SIMPLEX,
         0.5,
         (34, 197, 94),
         1,
         cv2.LINE_AA,
     )
 return annotated


def encode_jpeg(frame: np.ndarray, quality: int = 80) -> bytes:
 """Encode a BGR frame to JPEG bytes."""
 ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
 if not ok:
     raise ValueError("failed to encode frame as JPEG")
 return encoded.tobytes()


class Tracker(Protocol):
 name: str

 def track(self, frame: np.ndarray) -> list[Track]: ...


class PersonTracker:
 """Ultralytics YOLO11n + ByteTrack restricted to COCO class 0 (`person`)."""

 name = "yolo11n-bytetrack"

 def __init__(
     self,
     weights: str = DEFAULT_WEIGHTS,
     conf: float | None = None,
 ) -> None:
     from ultralytics import YOLO

     self._conf = conf if conf is not None else float(os.environ.get("VIGILO_CONF", DEFAULT_CONF))
     self._model = YOLO(weights)

 def track(self, frame: np.ndarray) -> list[Track]:
     results = self._model.track(
         frame,
         persist=True,
         tracker="bytetrack.yaml",
         classes=[0],
         conf=self._conf,
         device="cpu",
         verbose=False,
     )
     if not results:
         return []

     boxes = results[0].boxes
     if boxes is None or len(boxes) == 0:
         return []

     xyxyn_list = boxes.xyxyn.tolist()
     conf_list = boxes.conf.tolist()
     id_list: list[Any] = boxes.id.tolist() if boxes.id is not None else [None] * len(xyxyn_list)

     tracks: list[Track] = []
     for coords, score, raw_id in zip(xyxyn_list, conf_list, id_list):
         x1, y1, x2, y2 = (_clamp(v) for v in coords)
         track_id = int(raw_id) if raw_id is not None else None
         tracks.append(
             Track(
                 label="person",
                 confidence=_clamp(score),
                 box=(x1, y1, x2, y2),
                 track_id=track_id,
             )
         )
     return tracks


class FakeTracker:
 """Scripted person tracker for unit and integration tests without ML weights."""

 name = "fake"

 def __init__(self, frames: Iterable[Sequence[Track]] = ()) -> None:
     self._frames: list[list[Track]] = [list(frame) for frame in frames]
     self._last: list[Track] = []
     self.calls = 0

 def script(self, *frames: Sequence[Track]) -> None:
     self._frames.extend(list(frame) for frame in frames)

 def track(self, frame: np.ndarray) -> list[Track]:
     self.calls += 1
     if self._frames:
         self._last = self._frames.pop(0)
     return list(self._last)
