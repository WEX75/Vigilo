"""Pose rules (crouching, hands_high, lying_still) with hand-made keypoints, no pose model."""

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.analyzers import FakeAnalyzer, NullAnalyzer, PoseAnalyzer, create_analyzer_from_env
from app.clock import FakeClock
from app.main import create_app
from app.notify import FakeNotifier
from app.postures import is_crouching, is_hands_high, is_lying, posture_observed, torso_angle
from app.schemas import Rule, RuleIn, Track, Zone
from app.security import SecurityEngine
from app.tracker import FakeTracker, annotate_frame
from app.video import FakeSource

NAMES = {
    "nose": 0, "l_shoulder": 5, "r_shoulder": 6, "l_wrist": 9, "r_wrist": 10,
    "l_hip": 11, "r_hip": 12, "l_knee": 13, "r_knee": 14, "l_ankle": 15, "r_ankle": 16,
}


def body(**points: tuple[float, float]) -> list[tuple[float, float, float]]:
    """17 keypoints, all invisible except the named ones (x, y normalized)."""
    keypoints = [(0.0, 0.0, 0.0)] * 17
    for name, (x, y) in points.items():
        keypoints[NAMES[name]] = (x, y, 0.9)
    return keypoints


STANDING = body(
    nose=(0.5, 0.22), l_shoulder=(0.46, 0.3), r_shoulder=(0.54, 0.3), l_wrist=(0.44, 0.5), r_wrist=(0.56, 0.5),
    l_hip=(0.47, 0.5), r_hip=(0.53, 0.5), l_knee=(0.47, 0.68), r_knee=(0.53, 0.68),
    l_ankle=(0.47, 0.85), r_ankle=(0.53, 0.85),
)
HANDS_UP = [*STANDING]
HANDS_UP[9], HANDS_UP[10] = (0.44, 0.15, 0.9), (0.56, 0.15, 0.9)
CROUCHING = body(
    l_shoulder=(0.46, 0.55), r_shoulder=(0.54, 0.55), l_hip=(0.47, 0.72), r_hip=(0.53, 0.72),
    l_knee=(0.45, 0.70), r_knee=(0.55, 0.70), l_ankle=(0.47, 0.82), r_ankle=(0.53, 0.82),
)
LYING = body(l_shoulder=(0.3, 0.78), r_shoulder=(0.3, 0.84), l_hip=(0.5, 0.8), r_hip=(0.5, 0.86), l_wrist=(0.25, 0.7))


def person(keypoints=None, box=(0.4, 0.2, 0.6, 0.9), track_id: int = 1) -> Track:
    return Track(label="person", confidence=0.9, box=box, track_id=track_id, keypoints=keypoints)


# --- postures ---------------------------------------------------------------


def test_standing_person_shows_no_posture() -> None:
    assert torso_angle(STANDING) == pytest.approx(90.0)
    assert not is_crouching(STANDING)
    assert not is_hands_high(STANDING)
    assert not is_lying(person(STANDING))


def test_hands_above_the_shoulders_are_hands_high() -> None:
    assert is_hands_high(HANDS_UP)
    almost = [*STANDING]
    almost[9] = (0.44, 0.27, 0.9)  # just above the shoulders, within the margin
    assert not is_hands_high(almost)


def test_hips_near_the_heels_is_crouching_even_without_ankles() -> None:
    assert is_crouching(CROUCHING)
    knees_only = [*CROUCHING]
    knees_only[15] = knees_only[16] = (0.0, 0.0, 0.0)
    assert is_crouching(knees_only)
    standing_knees_only = [*STANDING]
    standing_knees_only[15] = standing_knees_only[16] = (0.0, 0.0, 0.0)
    assert not is_crouching(standing_knees_only)


def test_legs_out_of_view_give_no_opinion() -> None:
    cut = [*STANDING]
    for i in (13, 14, 15, 16):
        cut[i] = (0.0, 0.0, 0.0)
    assert not is_crouching(cut)


def test_a_horizontal_torso_is_lying_and_never_hands_high() -> None:
    assert torso_angle(LYING) < 30
    assert is_lying(person(LYING))
    assert not is_hands_high(LYING)
    assert not is_crouching(LYING)


def test_lying_falls_back_to_a_very_wide_box() -> None:
    assert is_lying(person(None, box=(0.2, 0.7, 0.8, 0.85)))
    assert not is_lying(person(None, box=(0.1, 0.3, 0.9, 0.99)))  # two people side by side, or cut
    assert not posture_observed("crouching", person(None))


def test_low_confidence_keypoints_are_ignored() -> None:
    faint = [(x, y, 0.3) for x, y, _ in HANDS_UP]
    assert not is_hands_high(faint)


# --- schema -----------------------------------------------------------------


def test_pose_rules_are_low_severity() -> None:
    assert RuleIn(zone_id="z", type="crouching", seconds=3).severity == "low"
    with pytest.raises(ValidationError, match="always low severity"):
        RuleIn(zone_id="z", type="hands_high", seconds=3, severity="high")


# --- engine -----------------------------------------------------------------

DOOR = Zone(id="door", name="Intrare", kind="forbidden", rect=(0.0, 0.0, 0.5, 1.0))
INSIDE = Zone(id="inside", name="Interior", kind="normal", rect=(0.5, 0.0, 0.5, 1.0))


def rule(rule_type: str, seconds: float = 3.0, zone_id: str = "door") -> Rule:
    return Rule(id=f"r-{rule_type}-{zone_id}", zone_id=zone_id, type=rule_type, seconds=seconds)


def left(keypoints=None, track_id: int = 1, dx: float = 0.0) -> Track:
    return person(keypoints, box=(0.1 + dx, 0.2, 0.3 + dx, 0.9), track_id=track_id)


def run(engine: SecurityEngine, frames: list[list[Track]], clock: FakeClock, step: float = 0.5, armed: bool = True):
    hits = []
    for tracks in frames:
        hits.extend(engine.update(tracks, clock.now(), armed=armed))
        clock.advance(step)
    return hits


def test_crouching_for_the_rule_time_raises_one_low_hit() -> None:
    engine = SecurityEngine([DOOR], [rule("crouching", 3)])
    hits = run(engine, [[left(CROUCHING)]] * 12, FakeClock())
    assert [(h.rule_type, h.severity, h.zone_id) for h in hits] == [("crouching", "low", "door")]


def test_a_short_crouch_or_a_standing_person_raises_nothing() -> None:
    engine = SecurityEngine([DOOR], [rule("crouching", 3), rule("hands_high", 3)])
    clock = FakeClock()
    assert run(engine, [[left(CROUCHING)]] * 4 + [[left(STANDING)]] * 10, clock) == []
    assert run(engine, [[left(None)]] * 10, clock) == [], "no keypoints: no opinion"


def test_hands_high_raises_its_own_rule_type() -> None:
    engine = SecurityEngine([DOOR], [rule("hands_high", 2)])
    hits = run(engine, [[left(HANDS_UP)]] * 8, FakeClock())
    assert [h.rule_type for h in hits] == ["hands_high"]


def test_pose_rules_are_silent_when_disarmed_or_outside_forbidden_zones() -> None:
    engine = SecurityEngine([DOOR, INSIDE], [rule("crouching", 1), rule("crouching", 1, zone_id="inside")])
    clock = FakeClock()
    assert run(engine, [[left(CROUCHING)]] * 8, clock, armed=False) == []
    inside = person(CROUCHING, box=(0.6, 0.2, 0.8, 0.9))
    assert run(engine, [[inside]] * 8, clock) == []


def test_lying_still_needs_the_person_to_stay_in_place() -> None:
    engine = SecurityEngine([DOOR], [rule("lying_still", 5)])
    clock = FakeClock()
    moving = [[left(LYING, dx=0.03 * (i // 2))] for i in range(14)]  # crawls 6% every second
    assert run(engine, moving, clock) == []
    still = [[left(LYING, track_id=2)]] * 14
    hits = run(engine, still, clock)
    assert [(h.rule_type, h.severity) for h in hits] == [("lying_still", "low")]


def test_only_people_in_forbidden_zones_with_pose_rules_are_candidates() -> None:
    engine = SecurityEngine([DOOR, INSIDE], [rule("crouching"), Rule(id="l", zone_id="inside", type="intrusion", seconds=2)])
    at_door = left(None, track_id=1)
    inside = person(None, box=(0.6, 0.2, 0.8, 0.9), track_id=2)
    assert engine.pose_candidates([at_door, inside], armed=True) == [at_door]
    assert engine.pose_candidates([at_door, inside], armed=False) == []

    loiter_only = SecurityEngine([DOOR], [Rule(id="l", zone_id="door", type="loiter", seconds=15)])
    assert loiter_only.pose_candidates([at_door], armed=True) == [], "no pose rule: the second model never runs"


def test_security_engine_does_not_import_ultralytics() -> None:
    import app.postures
    import app.security

    for module in (app.security, app.postures):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "ultralytics" not in source and "cv2" not in source and "torch" not in source


# --- analyzers ---------------------------------------------------------------


class FakeBoxes:
    def __init__(self, xywhn: list[list[float]]) -> None:
        self.xywhn = np.array(xywhn, dtype=float)
        self.conf = np.full(len(xywhn), 0.9)

    def __len__(self) -> int:
        return len(self.xywhn)


class FakeKeypoints:
    def __init__(self, xyn: list[list[list[float]]]) -> None:
        self.xyn = np.array(xyn, dtype=float)
        self.conf = np.full(self.xyn.shape[:2], 0.8)


class FakePrediction:
    def __init__(self, boxes: list[list[float]], keypoints: list[list[list[float]]]) -> None:
        self.boxes = FakeBoxes(boxes)
        self.keypoints = FakeKeypoints(keypoints)


class FakePoseModel:
    def __init__(self) -> None:
        self.crops: list[np.ndarray] = []

    def predict(self, crops, **kwargs):
        self.crops.extend(crops)
        # Two people in each crop: a small neighbour first, then the big one the crop is for.
        small = [[0.5, 0.5]] * 17
        big = [[0.25, 0.75]] * 17
        return [FakePrediction([[0.9, 0.5, 0.1, 0.3], [0.5, 0.5, 0.8, 0.9]], [small, big]) for _ in crops]


def test_pose_analyzer_maps_crop_keypoints_back_to_the_frame() -> None:
    model = FakePoseModel()
    analyzer = PoseAnalyzer(model_factory=lambda weights: model)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    tiny = person(box=(0.5, 0.5, 0.51, 0.51), track_id=9)  # too small to crop
    result = analyzer.analyze(frame, [person(box=(0.25, 0.25, 0.75, 0.75)), tiny])

    assert len(model.crops) == 1
    assert model.crops[0].shape[:2] == (288, 384)  # the box plus a 10% margin on each side
    assert result[1] is None
    x, y, conf = result[0][0]
    # crop spans x 0.2..0.8 and y 0.2..0.8 of the frame; 0.25/0.75 of it is 0.35 / 0.65
    assert (round(x, 3), round(y, 3), conf) == (0.35, 0.65, pytest.approx(0.8))


def test_pose_analyzer_that_cannot_load_its_model_stays_silent(caplog: pytest.LogCaptureFixture) -> None:
    def broken(weights: str):
        raise FileNotFoundError(weights)

    analyzer = PoseAnalyzer(model_factory=broken)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    assert analyzer.analyze(frame, [person()]) == [None]
    assert analyzer.analyze(frame, [person()]) == [None]
    assert caplog.text.count("could not be loaded") == 1


def test_pose_can_be_turned_off_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIGILO_POSE", "0")
    assert isinstance(create_analyzer_from_env(), NullAnalyzer)
    monkeypatch.setenv("VIGILO_POSE", "1")
    assert isinstance(create_analyzer_from_env(), PoseAnalyzer)


def test_skeleton_is_drawn_only_for_analyzed_people() -> None:
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    plain = annotate_frame(frame, [person(None)])
    with_pose = annotate_frame(frame, [person(STANDING)])
    assert int(with_pose.sum()) > int(plain.sum())


# --- pipeline ----------------------------------------------------------------


def make_app(tmp_path: Path, tracks: list[Track], analyzer: FakeAnalyzer, clock: FakeClock):
    return create_app(
        source=FakeSource([np.zeros((480, 640, 3), dtype=np.uint8)]),
        tracker=FakeTracker([tracks]),
        db_path=tmp_path / "vigilo.db",
        clock=clock,
        snapshot_dir=tmp_path / "snaps",
        analyzer=analyzer,
        notifier=FakeNotifier(),
        auto_start=False,
    )


def setup_door(client: TestClient, mode: str) -> None:
    client.put("/api/arming", json={"mode": mode, "schedule": {"start": "22:00", "end": "07:00"}})
    zone = client.post("/api/zones", json={"name": "Intrare", "kind": "forbidden", "rect": [0, 0, 0.5, 1]}).json()
    response = client.post("/api/rules", json={"zone_id": zone["id"], "type": "crouching", "seconds": 2})
    assert response.status_code == 201 and response.json()["severity"] == "low"
    high = client.post("/api/rules", json={"zone_id": zone["id"], "type": "crouching", "seconds": 2, "severity": "high"})
    assert high.status_code == 422


def test_pipeline_analyzes_only_people_at_the_door_and_opens_a_low_incident(tmp_path: Path) -> None:
    clock = FakeClock()
    analyzer = FakeAnalyzer({1: CROUCHING})
    passer_by = person(None, box=(0.6, 0.2, 0.8, 0.9), track_id=2)
    app = make_app(tmp_path, [left(None, track_id=1), passer_by], analyzer, clock)
    with TestClient(app) as client:
        setup_door(client, "armed")
        for _ in range(8):
            app.state.pipeline.step_once()
            clock.advance(0.5)
        (incident,) = client.get("/api/incidents").json()
        assert incident["rule_types"] == ["crouching"] and incident["severity"] == "low"
        assert analyzer.calls and all(ids == [1] for ids in analyzer.calls)
        assert client.get("/api/health").json()["analyzer"] == "fake"


def test_pipeline_never_runs_the_analyzer_while_disarmed(tmp_path: Path) -> None:
    clock = FakeClock()
    analyzer = FakeAnalyzer({1: CROUCHING})
    app = make_app(tmp_path, [left(None, track_id=1)], analyzer, clock)
    with TestClient(app) as client:
        setup_door(client, "disarmed")
        for _ in range(8):
            app.state.pipeline.step_once()
            clock.advance(0.5)
        assert analyzer.calls == []
        assert client.get("/api/incidents").json() == []


@pytest.mark.model
def test_real_pose_model_finds_standing_people() -> None:
    import cv2
    import ultralytics

    from app.tracker import PersonTracker, letterbox_640x480

    image = cv2.imread(str(Path(ultralytics.__file__).parent / "assets" / "bus.jpg"))
    frame = letterbox_640x480(image)
    tracks = PersonTracker().track(frame)
    keypoints = PoseAnalyzer().analyze(frame, tracks)
    analyzed = [kp for kp in keypoints if kp is not None]
    assert len(analyzed) >= 3
    assert not any(is_crouching(kp) or is_hands_high(kp) for kp in analyzed)
