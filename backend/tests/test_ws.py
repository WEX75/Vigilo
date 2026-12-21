from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from app.clock import FakeClock
from app.main import create_app
from app.notify import FakeNotifier
from app.schemas import Track
from app.tracker import FakeTracker
from app.video import FakeSource


def test_ws_events_streams_status_and_new_incidents(tmp_path: Path) -> None:
 clock = FakeClock()
 person = Track(label="person", confidence=0.92, box=(0.35, 0.25, 0.45, 0.65), track_id=7)
 app = create_app(
     source=FakeSource([np.zeros((480, 640, 3), dtype=np.uint8)]),
     tracker=FakeTracker([[person], [person]]),
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 with TestClient(app) as client:
     client.put("/api/arming", json={"mode": "armed", "schedule": {"start": "22:00", "end": "07:00"}})
     zone = client.post(
         "/api/zones",
         json={"name": "Intrare", "kind": "forbidden", "rect": [0.2, 0.2, 0.5, 0.6]},
     ).json()
     client.post(
         "/api/rules",
         json={"zone_id": zone["id"], "type": "intrusion", "seconds": 1.0, "severity": "high"},
     )

     with client.websocket_connect("/ws/events") as ws:
         initial = ws.receive_json()
         assert initial["type"] == "status"
         assert initial["armed_now"] is True

         app.state.pipeline.step_once()
         clock.advance(1.0)
         app.state.pipeline.step_once()

         msg = ws.receive_json()
         assert msg["type"] == "incident"
         assert msg["event"] == "incident_opened"
         assert msg["incident"]["zone_name"] == "Intrare"
         assert msg["incident"]["rule_types"] == ["intrusion"]


def test_ws_status_reports_how_old_the_last_frame_is(tmp_path: Path) -> None:
 clock = FakeClock()
 app = create_app(
     source=FakeSource([np.zeros((480, 640, 3), dtype=np.uint8)]),
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=clock,
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     auto_start=False,
 )

 with TestClient(app) as client:
     with client.websocket_connect("/ws/events") as ws:
         assert ws.receive_json()["frame_age_ms"] is None

     app.state.pipeline.step_once()
     clock.advance(0.4)
     with client.websocket_connect("/ws/events") as ws:
         status = ws.receive_json()
         assert status["type"] == "status"
         assert status["frame_age_ms"] == 400.0
