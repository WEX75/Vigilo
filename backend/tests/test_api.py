import time
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from app.clock import FakeClock
from app.main import create_app
from app.notify import FakeNotifier
from app.schemas import SourceConfig, Track
from app.tracker import FakeTracker
from app.video import FakeSource


def blank_frame() -> np.ndarray:
 return np.zeros((480, 640, 3), dtype=np.uint8)


def test_zones_rules_arming_and_source_rest_api(tmp_path: Path) -> None:
 clock = FakeClock()
 app = create_app(
     source=FakeSource([blank_frame()]),
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 with TestClient(app) as client:
     health = client.get("/api/health").json()
     assert health["status"] == "ok"
     assert health["detector"] == "fake"

     arming = client.put(
         "/api/arming",
         json={"mode": "armed", "schedule": {"start": "22:00", "end": "07:00"}},
     )
     assert arming.status_code == 200
     assert arming.json()["armed_now"] is True

     z_resp = client.post(
         "/api/zones",
         json={"name": "Intrare", "kind": "forbidden", "rect": [0.2, 0.2, 0.4, 0.5]},
     )
     assert z_resp.status_code == 201
     zone_id = z_resp.json()["id"]

     bad_rule = client.post(
         "/api/rules",
         json={"zone_id": "z-does-not-exist", "type": "intrusion", "seconds": 2.0},
     )
     assert bad_rule.status_code == 422

     r_resp = client.post(
         "/api/rules",
         json={"zone_id": zone_id, "type": "loiter", "seconds": 15.0, "severity": "high"},
     )
     assert r_resp.status_code == 201
     rule_id = r_resp.json()["id"]

     patch_resp = client.patch(f"/api/rules/{rule_id}", json={"seconds": 20.0})
     assert patch_resp.status_code == 200
     assert patch_resp.json()["seconds"] == 20.0

     feed = client.get("/api/video_feed?once=true")
     assert feed.status_code == 200
     assert "multipart/x-mixed-replace" in feed.headers["content-type"]
     assert b"\xff\xd8" in feed.content

     assert client.delete(f"/api/zones/{zone_id}").status_code == 204
     assert client.get("/api/rules").json() == []


def test_incident_lifecycle_and_snapshot_endpoints(tmp_path: Path) -> None:
 clock = FakeClock()
 person_track = Track(label="person", confidence=0.95, box=(0.35, 0.25, 0.45, 0.65), track_id=1)
 source = FakeSource([blank_frame()])
 tracker = FakeTracker([[person_track], [person_track]])
 notifier = FakeNotifier()

 app = create_app(
     source=source,
     tracker=tracker,
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=notifier,
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 with TestClient(app) as client:
     client.put("/api/arming", json={"mode": "armed", "schedule": {"start": "22:00", "end": "07:00"}})
     zone = client.post(
         "/api/zones",
         json={"name": "Interior", "kind": "normal", "rect": [0.2, 0.2, 0.5, 0.6]},
     ).json()
     client.post(
         "/api/rules",
         json={"zone_id": zone["id"], "type": "intrusion", "seconds": 2.0, "severity": "high"},
     )

     app.state.pipeline.step_once()
     clock.advance(2.0)
     app.state.pipeline.step_once()

     incidents = client.get("/api/incidents").json()
     assert len(incidents) == 1
     inc_id = incidents[0]["id"]
     assert incidents[0]["status"] == "open"
     assert incidents[0]["snapshot_url"] == f"/api/incidents/{inc_id}/snapshot"
     assert len(notifier.notifications) == 1

     snap_resp = client.get(f"/api/incidents/{inc_id}/snapshot")
     assert snap_resp.status_code == 200
     assert snap_resp.headers["content-type"] == "image/jpeg"
     assert snap_resp.content.startswith(b"\xff\xd8")

     ack_resp = client.post(f"/api/incidents/{inc_id}/ack")
     assert ack_resp.status_code == 200
     assert ack_resp.json()["status"] == "acknowledged"


def test_health_reports_inference_time(tmp_path: Path) -> None:
 class SlowTracker(FakeTracker):
     def track(self, frame: np.ndarray) -> list[Track]:
         time.sleep(0.02)
         return super().track(frame)

 app = create_app(
     source=FakeSource([blank_frame()]),
     tracker=SlowTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=FakeClock(),
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 with TestClient(app) as client:
     assert client.get("/api/health").json()["infer_ms"] == 0.0
     app.state.pipeline.step_once()
     assert client.get("/api/health").json()["infer_ms"] >= 20.0


def test_health_fps_counts_frames_processed_in_the_last_two_seconds(tmp_path: Path) -> None:
 clock = FakeClock()
 source = FakeSource([blank_frame()])
 app = create_app(
     source=source,
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 def run(seconds: float, rate: int) -> None:
     for _ in range(int(seconds * rate)):
         clock.advance(1.0 / rate)
         app.state.pipeline.step_once()

 with TestClient(app) as client:

     def fps() -> float:
         return client.get("/api/health").json()["fps"]

     assert fps() == 0.0

     run(seconds=4, rate=8)
     assert fps() == 8.0

     run(seconds=1, rate=16)
     assert fps() == 12.0

     source.close()
     run(seconds=1, rate=16)
     assert fps() == 8.0
     run(seconds=1, rate=16)
     assert fps() == 0.0


def test_health_reports_how_old_the_last_frame_is(tmp_path: Path) -> None:
 clock = FakeClock()

 app = create_app(
     source=FakeSource([blank_frame()]),
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     source_factory=lambda _config: FakeSource([blank_frame()]),
     auto_start=False,
 )

 with TestClient(app) as client:

     def age() -> float | None:
         return client.get("/api/health").json()["frame_age_ms"]

     assert age() is None
     app.state.pipeline.step_once()
     assert age() == 0.0
     clock.advance(0.25)
     assert age() == 250.0

     # A new source has delivered nothing yet. (Not through PUT /api/source: that starts the pipeline.)
     app.state.pipeline.set_source(SourceConfig(kind="file", uri="demo.mp4"))
     assert age() is None
     app.state.pipeline.step_once()
     assert age() == 0.0


def test_frame_age_uses_the_capture_time_of_a_source_with_its_own_reader(tmp_path: Path) -> None:
 clock = FakeClock()

 class ReaderSource(FakeSource):
     """Like RtspSource: a background reader stamps each frame when it arrives from the camera."""

     last_frame_at: float | None = None

 source = ReaderSource([blank_frame()])
 app = create_app(
     source=source,
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 with TestClient(app) as client:
     # The reader got a frame 0.1 s ago that the pipeline has not processed yet.
     source.last_frame_at = clock.now() - 0.1
     assert client.get("/api/health").json()["frame_age_ms"] == 100.0
     app.state.pipeline.step_once()
     clock.advance(0.5)
     assert client.get("/api/health").json()["frame_age_ms"] == 600.0
