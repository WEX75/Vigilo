"""Run the real Vigilo pipeline on labeled clips; print precision, recall, fps and infer_ms.

For every clip in the labels file it builds the real app (create_app) with a FileSource,
the real PersonTracker (YOLO11n + ByteTrack), a temporary database and a fake notifier,
configures the zone, the rules and the arming through the REST API, then feeds the clip
frame by frame. Time is video time (an injected clock advanced by 1/fps per frame), so a
15 s loiter needs 15 s of video, however fast or slow this computer is.

Scoring is per (clip, incident type): an expected type that showed up is a true positive,
one that did not is a false negative, a type that showed up without being expected is a
false positive.

Usage (from the repository root, with the backend venv):
    python eval/make_synthetic_clips.py
    python eval/run_eval.py --labels eval/labels_synthetic.csv
    python eval/run_eval.py --labels eval/labels.csv --conf 0.35 --json eval/results/run.json
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

RULE_TYPES = ("loiter", "group", "repeated_entries", "intrusion", "crouching", "hands_high", "lying_still")
POSE_SECONDS = {"crouching": 5.0, "hands_high": 3.0, "lying_still": 10.0}  # the dashboard defaults
INCIDENT_TYPES = (*RULE_TYPES, "camera_offline")
OFFLINE_STEP_SECONDS = 0.5


@dataclass(frozen=True)
class RuleParams:
    """Rule parameters used for every clip; the defaults are the demo values from CLAUDE.md."""

    loiter_seconds: float = 15.0
    group_min_people: int = 3
    group_seconds: float = 10.0
    entries: int = 3
    window_seconds: float = 600.0
    intrusion_seconds: float = 2.0

    def body(self, rule_type: str, zone_id: str) -> dict[str, Any]:
        rule: dict[str, Any] = {"zone_id": zone_id, "type": rule_type, "severity": "high"}
        if rule_type == "loiter":
            rule["seconds"] = self.loiter_seconds
        elif rule_type == "group":
            rule |= {"min_people": self.group_min_people, "seconds": self.group_seconds}
        elif rule_type == "repeated_entries":
            rule |= {"entries": self.entries, "window_seconds": self.window_seconds}
        elif rule_type in POSE_SECONDS:
            rule |= {"seconds": POSE_SECONDS[rule_type], "severity": "low"}
        else:
            rule["seconds"] = self.intrusion_seconds
        return rule


@dataclass(frozen=True)
class ClipLabel:
    clip: Path
    zone: tuple[float, float, float, float]
    zone_kind: str
    rules: tuple[str, ...]
    armed: bool
    expected: frozenset[str]
    tail_offline_seconds: float = 0.0
    notes: str = ""


def _words(value: str | None) -> list[str]:
    return (value or "").replace(";", " ").replace("|", " ").split()


def load_labels(path: Path) -> list[ClipLabel]:
    """Read labels.csv. Lists (rules, expected, zone) are separated by spaces."""
    labels = []
    with path.open(newline="", encoding="utf-8") as f:
        for line, row in enumerate(csv.DictReader(f), start=2):
            where = f"{path.name} line {line}"
            if not (row.get("clip") or "").strip() or row["clip"].lstrip().startswith("#"):
                continue
            zone = tuple(float(v) for v in _words(row.get("zone")))
            if len(zone) != 4:
                raise ValueError(f"{where}: zone must be 'x y w h', normalized 0..1")
            rules = tuple(_words(row.get("rules")))
            expected = frozenset(_words(row.get("expected")))
            unknown = (set(rules) - set(RULE_TYPES)) | (expected - set(INCIDENT_TYPES))
            if unknown:
                raise ValueError(f"{where}: unknown rule or incident type {sorted(unknown)}")
            kind = (row.get("zone_kind") or "forbidden").strip()
            if kind not in ("forbidden", "normal"):
                raise ValueError(f"{where}: zone_kind must be forbidden or normal")
            labels.append(
                ClipLabel(
                    clip=(path.parent / row["clip"].strip()).resolve(),
                    zone=zone,  # type: ignore[arg-type]
                    zone_kind=kind,
                    rules=rules,
                    armed=(row.get("armed") or "1").strip().lower() in ("1", "yes", "true", "da"),
                    expected=expected,
                    tail_offline_seconds=float(row.get("tail_offline_seconds") or 0),
                    notes=(row.get("notes") or "").strip(),
                )
            )
    return labels


@dataclass
class Score:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    def add(self, expected: frozenset[str], detected: frozenset[str]) -> None:
        self.tp += len(expected & detected)
        self.fp += len(detected - expected)
        self.fn += len(expected - detected)

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None


@dataclass
class ClipResult:
    name: str
    expected: list[str]
    detected: list[str]
    frames: int
    video_seconds: float
    wall_seconds: float
    infer_ms: float
    people_median: float = 0.0
    people_max: int = 0
    score: Score = field(default_factory=Score)

    @property
    def fps(self) -> float:
        return self.frames / self.wall_seconds if self.wall_seconds else 0.0


class TimedTracker:
    """Decorator around a Tracker that measures the time spent in track()."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.name = inner.name
        self.calls = 0
        self.total_ms = 0.0
        self.people: list[int] = []  # people detected per frame, to explain a miss or a false alarm

    def track(self, frame: Any) -> Any:
        start = time.perf_counter()
        try:
            tracks = self._inner.track(frame)
        finally:
            self.total_ms += (time.perf_counter() - start) * 1000.0
            self.calls += 1
        self.people.append(len(tracks))
        return tracks

    @property
    def mean_ms(self) -> float:
        return self.total_ms / self.calls if self.calls else 0.0


class FiniteSource:
    """FileSource loops at the end of the file; for scoring, a clip is played exactly once."""

    def __init__(self, inner: Any, frames: int) -> None:
        self._inner = inner
        self._left = frames
        self.kind = inner.kind
        self.uri = inner.uri

    def read(self) -> Any:
        if self._left <= 0:
            return None
        self._left -= 1
        return self._inner.read()

    def close(self) -> None:
        self._inner.close()


def clip_info(path: Path) -> tuple[float, int]:
    import cv2

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise FileNotFoundError(f"cannot open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    if fps <= 0 or frames <= 0:
        raise ValueError(f"{path}: unknown fps or frame count")
    return fps, frames


def run_clip(label: ClipLabel, params: RuleParams, tracker_factory: Any) -> ClipResult:
    from fastapi.testclient import TestClient

    from app.clock import FakeClock
    from app.main import create_app
    from app.notify import FakeNotifier
    from app.origins import allowed_hosts_from_env
    from app.video import FileSource

    fps, frames = clip_info(label.clip)
    tracker = TimedTracker(tracker_factory())  # a fresh ByteTrack state for every clip
    clock = FakeClock()
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(
            source=FiniteSource(FileSource(str(label.clip)), frames),
            tracker=tracker,
            db_path=Path(tmp) / "eval.db",
            clock=clock,
            notifier=FakeNotifier(),
            snapshot_dir=Path(tmp) / "snapshots",
            auto_start=False,
        )
        # Any host the app accepts (VIGILO_ALLOWED_HOSTS, default localhost).
        with TestClient(app, base_url=f"http://{allowed_hosts_from_env()[0]}") as client:
            mode = "armed" if label.armed else "disarmed"
            client.put("/api/arming", json={"mode": mode, "schedule": {"start": "22:00", "end": "07:00"}})
            zone = client.post(
                "/api/zones", json={"name": label.clip.stem, "kind": label.zone_kind, "rect": list(label.zone)}
            )
            zone.raise_for_status()
            for rule_type in label.rules:
                client.post("/api/rules", json=params.body(rule_type, zone.json()["id"])).raise_for_status()

            pipeline = app.state.pipeline
            start = time.perf_counter()
            for _ in range(frames):
                pipeline.step_once()
                clock.advance(1.0 / fps)
            wall = time.perf_counter() - start

            for _ in range(int(label.tail_offline_seconds / OFFLINE_STEP_SECONDS)):
                pipeline.step_once()  # no frames left: the camera looks unplugged
                clock.advance(OFFLINE_STEP_SECONDS)

            incidents = client.get("/api/incidents", params={"limit": 500}).json()

    detected = frozenset(t for incident in incidents for t in incident["rule_types"])
    result = ClipResult(
        name=label.clip.stem,
        expected=sorted(label.expected),
        detected=sorted(detected),
        frames=frames,
        video_seconds=frames / fps,
        wall_seconds=wall,
        infer_ms=tracker.mean_ms,
        people_median=statistics.median(tracker.people) if tracker.people else 0.0,
        people_max=max(tracker.people, default=0),
    )
    result.score.add(label.expected, detected)
    return result


def _pct(value: float | None) -> str:
    return "  n/a" if value is None else f"{value * 100:5.1f}%"


def print_report(results: list[ClipResult], out: Any = sys.stdout) -> Score:
    total = Score()
    header = (
        f"{'clip':22} {'expected':22} {'detected':22} {'TP':>2} {'FP':>2} {'FN':>2} "
        f"{'people':>6} {'frames':>6} {'fps':>5} {'infer_ms':>8}"
    )
    print(header, file=out)
    print("-" * len(header), file=out)
    for r in results:
        s = r.score
        total.tp, total.fp, total.fn = total.tp + s.tp, total.fp + s.fp, total.fn + s.fn
        people = f"{r.people_median:g}/{r.people_max}"  # median/max people detected per frame
        print(
            f"{r.name:22} {' '.join(r.expected) or '-':22} {' '.join(r.detected) or '-':22} "
            f"{s.tp:2} {s.fp:2} {s.fn:2} {people:>6} {r.frames:6} {r.fps:5.1f} {r.infer_ms:8.1f}",
            file=out,
        )
    frames = sum(r.frames for r in results)
    wall = sum(r.wall_seconds for r in results)
    infer = sum(r.infer_ms * r.frames for r in results) / frames if frames else 0.0
    print("-" * len(header), file=out)
    print(
        f"total: {len(results)} clips, TP {total.tp}, FP {total.fp}, FN {total.fn}, "
        f"precision {_pct(total.precision).strip()}, recall {_pct(total.recall).strip()}, "
        f"{frames} frames, {frames / wall if wall else 0:.1f} fps, infer_ms {infer:.1f}",
        file=out,
    )
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--labels", type=Path, default=ROOT / "eval" / "labels.csv")
    parser.add_argument("--weights", default=str(ROOT / "backend" / "yolo11n.pt"))
    parser.add_argument("--conf", type=float, default=None, help="detection confidence (default: VIGILO_CONF or 0.25)")
    parser.add_argument("--only", nargs="*", help="run only these clip names")
    parser.add_argument("--loiter-seconds", type=float, default=RuleParams.loiter_seconds)
    parser.add_argument("--json", type=Path, help="also write the results as JSON")
    parser.add_argument("--verbose", action="store_true", help="show the backend log")
    args = parser.parse_args(argv)

    if not args.verbose:
        app_logger = logging.getLogger("app")
        app_logger.addHandler(logging.NullHandler())  # create_app then leaves logging alone
        app_logger.setLevel(logging.WARNING)

    from app.tracker import PersonTracker

    labels = load_labels(args.labels)
    if args.only:
        labels = [label for label in labels if label.clip.stem in set(args.only)]
    if not labels:
        print(f"no clips in {args.labels}", file=sys.stderr)
        return 1

    params = RuleParams(loiter_seconds=args.loiter_seconds)
    results = []
    for label in labels:
        results.append(run_clip(label, params, lambda: PersonTracker(weights=args.weights, conf=args.conf)))
    total = print_report(results)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "labels": str(args.labels),
            "conf": args.conf,
            "params": asdict(params),
            "clips": [asdict(r) | {"fps": r.fps} for r in results],
            "total": asdict(total) | {"precision": total.precision, "recall": total.recall},
        }
        args.json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
