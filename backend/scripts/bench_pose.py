"""Measure the pipeline speed with and without the pose analyzer on a video file.

Runs the real app (FileSource, YOLO11n + ByteTrack, SecurityEngine) twice on the same
clip, armed, with one forbidden zone over the whole frame:
  - without pose: a loiter rule, the analyzer off;
  - with pose: loiter plus crouching, hands_high and lying_still, so every person in
    the frame goes through yolo11n-pose (the worst case: everybody is at the door).

Usage, from backend/ with the venv active:
    python scripts/bench_pose.py ../eval/clips/synthetic/static_bus.mp4 [more clips...]
"""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.analyzers import NullAnalyzer, PoseAnalyzer  # noqa: E402
from app.clock import FakeClock  # noqa: E402
from app.main import create_app  # noqa: E402
from app.notify import FakeNotifier  # noqa: E402
from app.origins import allowed_hosts_from_env  # noqa: E402
from app.tracker import PersonTracker  # noqa: E402
from app.video import FileSource  # noqa: E402


class Timed:
    """Wraps a tracker or an analyzer and records how long each call took (Decorator)."""

    def __init__(self, inner: Any, method: str) -> None:
        self._inner = inner
        self._method = method
        self.name = inner.name
        self.ms: list[float] = []
        self.people: list[int] = []

    def _call(self, *args: Any) -> Any:
        start = time.perf_counter()
        result = getattr(self._inner, self._method)(*args)
        self.ms.append((time.perf_counter() - start) * 1000.0)
        return result

    def track(self, frame: np.ndarray) -> Any:
        return self._call(frame)

    def analyze(self, frame: np.ndarray, tracks: Any) -> Any:
        self.people.append(len(tracks))
        return self._call(frame, tracks)


def frame_count(path: Path) -> tuple[int, float]:
    import cv2

    cap = cv2.VideoCapture(str(path))
    frames, fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), cap.get(cv2.CAP_PROP_FPS) or 10.0
    cap.release()
    return frames, fps


def run(clip: Path, with_pose: bool, tracker: PersonTracker, pose: PoseAnalyzer) -> dict[str, Any]:
    frames, fps = frame_count(clip)
    timed_tracker = Timed(tracker, "track")
    timed_pose = Timed(pose if with_pose else NullAnalyzer(), "analyze")
    clock = FakeClock()
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(
            source=FileSource(str(clip)),
            tracker=timed_tracker,
            analyzer=timed_pose,
            db_path=Path(tmp) / "bench.db",
            clock=clock,
            notifier=FakeNotifier(),
            snapshot_dir=Path(tmp) / "snaps",
            auto_start=False,
        )
        with TestClient(app, base_url=f"http://{allowed_hosts_from_env()[0]}") as client:
            client.put("/api/arming", json={"mode": "armed", "schedule": {"start": "22:00", "end": "07:00"}})
            zone = client.post("/api/zones", json={"name": "Intrare", "kind": "forbidden", "rect": [0, 0, 1, 1]})
            zone_id = zone.json()["id"]
            client.post("/api/rules", json={"zone_id": zone_id, "type": "loiter", "seconds": 15}).raise_for_status()
            if with_pose:
                for rule_type in ("crouching", "hands_high", "lying_still"):
                    rule = {"zone_id": zone_id, "type": rule_type, "seconds": 3}
                    client.post("/api/rules", json=rule).raise_for_status()
            start = time.perf_counter()
            for _ in range(frames):
                app.state.pipeline.step_once()
                clock.advance(1.0 / fps)
            wall = time.perf_counter() - start
            incidents = client.get("/api/incidents").json()
    return {
        "incidents": " ".join(sorted({t for i in incidents for t in i["rule_types"]})) or "-",
        "frames": frames,
        "fps": frames / wall,
        "infer_ms": statistics.median(timed_tracker.ms),
        "pose_ms": statistics.median(timed_pose.ms) if with_pose and timed_pose.ms else 0.0,
        "pose_people": statistics.median(timed_pose.people) if with_pose and timed_pose.people else 0.0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("clips", nargs="+", type=Path)
    args = parser.parse_args()
    logging.getLogger("app").addHandler(logging.NullHandler())
    logging.getLogger("app").setLevel(logging.WARNING)

    tracker = PersonTracker()
    pose = PoseAnalyzer()
    warm = np.zeros((480, 640, 3), dtype=np.uint8)
    tracker.track(warm)  # first calls are slow (model load, allocation): keep them out
    pose.analyze(warm, [])
    pose._load()

    print(
        f"{'clip':22} {'pose':5} {'frames':>6} {'fps':>6} {'infer_ms':>8} {'pose_ms':>8} {'people/pose':>11}  incidents"
    )
    for clip in args.clips:
        for with_pose in (False, True, False, True):  # alternated, so heat and turbo hit both
            r = run(clip, with_pose, tracker, pose)
            print(
                f"{clip.stem:22} {'yes' if with_pose else 'no':5} {r['frames']:6} {r['fps']:6.1f} "
                f"{r['infer_ms']:8.1f} {r['pose_ms']:8.1f} {r['pose_people']:11g}  {r['incidents']}"
            )


if __name__ == "__main__":
    main()
