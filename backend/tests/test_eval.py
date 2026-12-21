"""eval/run_eval.py without the model: labels, scoring and one clip through the real pipeline."""

import importlib.util
import io
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.schemas import Track
from app.tracker import FakeTracker

RUN_EVAL = Path(__file__).resolve().parents[2] / "eval" / "run_eval.py"
spec = importlib.util.spec_from_file_location("run_eval", RUN_EVAL)
run_eval = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules["run_eval"] = run_eval  # dataclasses look their module up there
spec.loader.exec_module(run_eval)

HEADER = "clip,zone,zone_kind,rules,armed,expected,tail_offline_seconds,notes\n"


def write_labels(tmp_path: Path, *rows: str) -> Path:
    path = tmp_path / "labels.csv"
    path.write_text(HEADER + "".join(row + "\n" for row in rows), encoding="utf-8")
    return path


def test_labels_are_parsed_with_defaults(tmp_path: Path) -> None:
    labels = run_eval.load_labels(
        write_labels(
            tmp_path,
            "clips/a.mp4,0.1 0.2 0.5 0.6,forbidden,loiter group,1,loiter,,door at night",
            "clips/b.mp4,0 0 1 1,normal,intrusion,0,,35,",
            "# commented out,,,,,,,",
        )
    )
    assert len(labels) == 2
    a, b = labels
    assert a.clip == (tmp_path / "clips" / "a.mp4").resolve()
    assert a.zone == (0.1, 0.2, 0.5, 0.6)
    assert a.rules == ("loiter", "group")
    assert a.armed is True and a.expected == frozenset({"loiter"})
    assert a.notes == "door at night"
    assert b.armed is False and b.expected == frozenset() and b.tail_offline_seconds == 35.0


@pytest.mark.parametrize(
    "row, message",
    [
        ("a.mp4,0.1 0.2 0.5,forbidden,loiter,1,loiter,,", "zone"),
        ("a.mp4,0 0 1 1,forbidden,running,1,,,", "unknown"),
        ("a.mp4,0 0 1 1,forbidden,loiter,1,sleeping,,", "unknown"),
        ("a.mp4,0 0 1 1,outside,loiter,1,,,", "zone_kind"),
    ],
)
def test_bad_labels_are_rejected_with_the_line(tmp_path: Path, row: str, message: str) -> None:
    with pytest.raises(ValueError, match=f"line 2: .*{message}"):
        run_eval.load_labels(write_labels(tmp_path, row))


def test_scoring_counts_types_per_clip() -> None:
    score = run_eval.Score()
    score.add(frozenset({"loiter", "group"}), frozenset({"loiter"}))  # one missed
    score.add(frozenset(), frozenset({"group"}))  # one false alarm
    score.add(frozenset({"camera_offline"}), frozenset({"camera_offline"}))
    assert (score.tp, score.fp, score.fn) == (2, 1, 1)
    assert score.precision == pytest.approx(2 / 3)
    assert score.recall == pytest.approx(2 / 3)
    assert run_eval.Score().precision is None


def test_rule_bodies_use_the_demo_values() -> None:
    params = run_eval.RuleParams()
    assert params.body("loiter", "z")["seconds"] == 15.0
    assert params.body("group", "z") == {
        "zone_id": "z", "type": "group", "severity": "high", "min_people": 3, "seconds": 10.0,
    }
    assert params.body("repeated_entries", "z")["window_seconds"] == 600.0
    assert params.body("crouching", "z") == {"zone_id": "z", "type": "crouching", "severity": "low", "seconds": 5.0}


def make_clip(path: Path, seconds: float, fps: int = 10) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (640, 480))
    assert writer.isOpened()
    for _ in range(int(seconds * fps)):
        writer.write(np.full((480, 640, 3), 60, dtype=np.uint8))
    writer.release()
    return path


def test_a_clip_runs_through_the_real_pipeline_in_video_time(tmp_path: Path) -> None:
    clip = make_clip(tmp_path / "door.mp4", seconds=17)
    labels = run_eval.load_labels(
        write_labels(tmp_path, "door.mp4,0 0.5 1 0.5,forbidden,loiter group,1,loiter,,")
    )
    person = Track(label="person", confidence=0.9, box=(0.4, 0.3, 0.6, 0.9), track_id=1)

    result = run_eval.run_clip(labels[0], run_eval.RuleParams(), lambda: FakeTracker([[person]]))

    assert result.frames == 170
    assert result.video_seconds == pytest.approx(17.0)
    assert result.detected == ["loiter"]  # 17 s of video > 15 s loiter, whatever the CPU speed
    assert (result.score.tp, result.score.fp, result.score.fn) == (1, 0, 0)
    assert result.people_max == 1

    out = io.StringIO()
    total = run_eval.print_report([result], out=out)
    assert total.recall == 1.0
    assert "door" in out.getvalue() and "precision 100.0%" in out.getvalue()


def test_a_clip_followed_by_silence_raises_camera_offline(tmp_path: Path) -> None:
    make_clip(tmp_path / "cut.mp4", seconds=2)
    labels = run_eval.load_labels(write_labels(tmp_path, "cut.mp4,0 0 1 1,forbidden,loiter,1,camera_offline,35,"))
    result = run_eval.run_clip(labels[0], run_eval.RuleParams(), lambda: FakeTracker([[]]))
    assert result.detected == ["camera_offline"]


def test_a_disarmed_clip_raises_nothing(tmp_path: Path) -> None:
    make_clip(tmp_path / "day.mp4", seconds=17)
    labels = run_eval.load_labels(write_labels(tmp_path, "day.mp4,0 0 1 1,forbidden,loiter,0,,35,"))
    person = Track(label="person", confidence=0.9, box=(0.4, 0.3, 0.6, 0.9), track_id=1)
    result = run_eval.run_clip(labels[0], run_eval.RuleParams(), lambda: FakeTracker([[person]]))
    assert result.detected == []
