"""Second-stage analyzers (Strategy): look closer at a few tracked people.

PoseAnalyzer runs yolo11n-pose on a crop of each person it is given and returns 17 COCO
keypoints per person. The pipeline gives it only the people inside a forbidden zone that
has a pose rule, while armed (SecurityEngine.pose_candidates), so on a quiet night it does
not run at all. Ultralytics is imported lazily, so tests and the security engine never
load it.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence
from typing import Protocol

import numpy as np

from .schemas import Keypoint, Track

logger = logging.getLogger(__name__)

DEFAULT_POSE_WEIGHTS = "yolo11n-pose.pt"
POSE_IMGSZ = 256  # a person crop is small; 256 keeps a crop around 7 ms on a laptop CPU
CROP_MARGIN = 0.1
MIN_CROP_PIXELS = 16

Keypoints = list[Keypoint]


class Analyzer(Protocol):
    name: str

    def analyze(self, frame: np.ndarray, tracks: Sequence[Track]) -> list[Keypoints | None]:
        """Keypoints for each track, in the same order; None where nothing was found."""
        ...


class NullAnalyzer:
    """Pose analysis turned off (VIGILO_POSE=0): pose rules never fire."""

    name = "none"

    def analyze(self, frame: np.ndarray, tracks: Sequence[Track]) -> list[Keypoints | None]:
        return [None] * len(tracks)


class FakeAnalyzer:
    """Scripted keypoints by track ID, for tests without the pose model."""

    name = "fake"

    def __init__(self, keypoints_by_track: dict[int, Keypoints] | None = None) -> None:
        self.keypoints_by_track = dict(keypoints_by_track or {})
        self.calls: list[list[int | None]] = []

    def analyze(self, frame: np.ndarray, tracks: Sequence[Track]) -> list[Keypoints | None]:
        self.calls.append([t.track_id for t in tracks])
        return [self.keypoints_by_track.get(t.track_id) if t.track_id is not None else None for t in tracks]


def _crop_box(box: tuple[float, float, float, float], width: int, height: int) -> tuple[int, int, int, int] | None:
    x1, y1, x2, y2 = box
    mx, my = (x2 - x1) * CROP_MARGIN, (y2 - y1) * CROP_MARGIN
    left, top = int(max(0.0, x1 - mx) * width), int(max(0.0, y1 - my) * height)
    right, bottom = int(min(1.0, x2 + mx) * width), int(min(1.0, y2 + my) * height)
    if right - left < MIN_CROP_PIXELS or bottom - top < MIN_CROP_PIXELS:
        return None
    return left, top, right, bottom


class PoseAnalyzer:
    """yolo11n-pose on person crops. If the model cannot be loaded, pose rules stay silent."""

    name = "yolo11n-pose"

    def __init__(self, weights: str = DEFAULT_POSE_WEIGHTS, model_factory: Callable[[str], object] | None = None) -> None:
        self._weights = weights
        self._model_factory = model_factory
        self._model: object | None = None
        self._failed = False

    def _load(self) -> object | None:
        if self._model is None and not self._failed:
            try:
                if self._model_factory is not None:
                    self._model = self._model_factory(self._weights)
                else:
                    from ultralytics import YOLO

                    self._model = YOLO(self._weights)
                logger.info("pose analyzer loaded: %s", self._weights)
            except Exception:
                # Logged once; detection and the other rules keep working.
                logger.exception("pose model %s could not be loaded, pose rules are off", self._weights)
                self._failed = True
        return self._model

    def analyze(self, frame: np.ndarray, tracks: Sequence[Track]) -> list[Keypoints | None]:
        result: list[Keypoints | None] = [None] * len(tracks)
        model = self._load()
        if model is None or not tracks:
            return result

        height, width = frame.shape[:2]
        crops, owners, offsets = [], [], []
        for i, track in enumerate(tracks):
            area = _crop_box(track.box, width, height)
            if area is None:
                continue
            left, top, right, bottom = area
            crops.append(frame[top:bottom, left:right])
            owners.append(i)
            offsets.append(area)
        if not crops:
            return result

        predictions = model.predict(crops, imgsz=POSE_IMGSZ, device="cpu", verbose=False)  # type: ignore[attr-defined]
        for owner, (left, top, right, bottom), pred in zip(owners, offsets, predictions):
            keypoints = pred.keypoints
            if keypoints is None or pred.boxes is None or len(pred.boxes) == 0:
                continue
            # The person the crop was made for fills most of it; a neighbour is cut off and smaller.
            wh = pred.boxes.xywhn[:, 2] * pred.boxes.xywhn[:, 3]
            best = int(wh.argmax())
            xyn = keypoints.xyn[best].tolist()
            conf = keypoints.conf[best].tolist() if keypoints.conf is not None else [1.0] * len(xyn)
            cw, ch = right - left, bottom - top
            result[owner] = [
                ((left + x * cw) / width, (top + y * ch) / height, float(c)) if c > 0 else (0.0, 0.0, 0.0)
                for (x, y), c in zip(xyn, conf)
            ]
        return result


def create_analyzer_from_env() -> Analyzer:
    """VIGILO_POSE=0 turns pose analysis off; VIGILO_POSE_WEIGHTS picks the model file."""
    if os.environ.get("VIGILO_POSE", "1").strip().lower() in ("0", "false", "no", "off"):
        logger.info("pose analyzer: off (VIGILO_POSE=0)")
        return NullAnalyzer()
    return PoseAnalyzer(os.environ.get("VIGILO_POSE_WEIGHTS", "").strip() or DEFAULT_POSE_WEIGHTS)
