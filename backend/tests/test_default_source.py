import logging
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.clock import FakeClock
from app.main import create_app
from app.notify import FakeNotifier
from app.schemas import SourceConfig
from app.tracker import FakeTracker
from app.video import FakeSource, RtspSource, source_config_from_env


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
 monkeypatch.delenv("VIGILO_SOURCE_KIND", raising=False)
 monkeypatch.delenv("VIGILO_SOURCE_URI", raising=False)


def _app(tmp_path: Path, opened: list[SourceConfig]):
 def factory(config: SourceConfig) -> FakeSource:
     opened.append(config)
     source = FakeSource([np.zeros((480, 640, 3), dtype=np.uint8)], uri=config.uri)
     source.kind = config.kind
     return source

 return create_app(
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=FakeClock(),
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     source_factory=factory,
     auto_start=False,
 )


def test_env_defaults_to_device_zero(monkeypatch: pytest.MonkeyPatch) -> None:
 assert source_config_from_env() == SourceConfig(kind="device", uri="0")

 monkeypatch.setenv("VIGILO_SOURCE_KIND", "")
 monkeypatch.setenv("VIGILO_SOURCE_URI", " ")
 assert source_config_from_env() == SourceConfig(kind="device", uri="0")


def test_env_values_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
 monkeypatch.setenv("VIGILO_SOURCE_KIND", "file")
 monkeypatch.setenv("VIGILO_SOURCE_URI", "demo.mp4")
 assert source_config_from_env() == SourceConfig(kind="file", uri="demo.mp4")


@pytest.mark.parametrize(("kind", "uri"), [("usb", "0"), ("rtsp", ""), ("file", ""), ("device", "cam")])
def test_invalid_env_is_rejected(monkeypatch: pytest.MonkeyPatch, kind: str, uri: str) -> None:
 monkeypatch.setenv("VIGILO_SOURCE_KIND", kind)
 monkeypatch.setenv("VIGILO_SOURCE_URI", uri)
 with pytest.raises(ValueError):
     source_config_from_env()


def test_app_starts_from_env_without_saving_it(tmp_path: Path) -> None:
 opened: list[SourceConfig] = []
 app = _app(tmp_path, opened)
 with TestClient(app) as client:
     assert opened == [SourceConfig(kind="device", uri="0")]
     assert client.get("/api/source").json() == {"kind": "device", "uri": "0"}
     assert app.state.pipeline.settings.get_source() is None


def test_saved_source_wins_over_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
 with TestClient(_app(tmp_path, [])) as client:
     assert client.put("/api/source", json={"kind": "file", "uri": "saved.mp4"}).status_code == 200

 monkeypatch.setenv("VIGILO_SOURCE_KIND", "device")
 monkeypatch.setenv("VIGILO_SOURCE_URI", "1")
 opened: list[SourceConfig] = []
 with TestClient(_app(tmp_path, opened)):
     assert opened == [SourceConfig(kind="file", uri="saved.mp4")]


@pytest.mark.parametrize("kind", ["usb", ""])
def test_bad_env_does_not_stop_the_app_or_leak_the_uri(
 tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
 monkeypatch.setenv("VIGILO_SOURCE_KIND", kind)
 monkeypatch.setenv("VIGILO_SOURCE_URI", "rtsp://user:secret@cam/live/ch0")
 with caplog.at_level(logging.DEBUG), TestClient(_app(tmp_path, [])) as client:
     assert client.get("/api/health").json()["source"] is None
 assert "VIGILO_SOURCE_" in caplog.text
 assert "secret" not in caplog.text


def test_camera_credentials_stay_out_of_api_responses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
 monkeypatch.setenv("VIGILO_SOURCE_KIND", "rtsp")
 monkeypatch.setenv("VIGILO_SOURCE_URI", "rtsp://user:p@ss/secret@cam:554/live/ch0")
 opened: list[SourceConfig] = []
 with TestClient(_app(tmp_path, opened)) as client:
     assert opened[0].uri == "rtsp://user:p@ss/secret@cam:554/live/ch0"
     masked = {"kind": "rtsp", "uri": "rtsp://***@cam:554/live/ch0"}
     assert client.get("/api/source").json() == masked
     assert client.get("/api/health").json()["source"] == masked


def test_rtsp_reconnect_log_has_no_credentials(caplog: pytest.LogCaptureFixture) -> None:
 class ClosedCapture:
     def isOpened(self) -> bool:
         return False

     def release(self) -> None: ...

 source = RtspSource("rtsp://user:secret@cam/live/ch0", capture_factory=lambda _: ClosedCapture(), reconnect_delay=0.0)
 assert source.read() is None
 source.close()  # the reader thread would otherwise keep reconnecting for the rest of the session
 assert not source.running
 assert "disconnected" in caplog.text
 assert "secret" not in caplog.text


def test_saving_the_running_source_again_releases_the_camera_first(tmp_path: Path) -> None:
 in_use: set[str] = set()

 class ExclusiveSource(FakeSource):
     """Like a V4L2 webcam: a second open fails while the first one is still held."""

     kind = "device"

     def __init__(self, config: SourceConfig) -> None:
         busy = config.uri in in_use
         super().__init__([] if busy else [np.zeros((480, 640, 3), dtype=np.uint8)], uri=config.uri)
         in_use.add(config.uri)

     def close(self) -> None:
         super().close()
         in_use.discard(self.uri)

 app = create_app(
     tracker=FakeTracker(),
     db_path=tmp_path / "vigilo.db",
     clock=FakeClock(),
     notifier=FakeNotifier(),
     snapshot_dir=tmp_path / "snaps",
     source_factory=ExclusiveSource,
     auto_start=False,
 )
 with TestClient(app) as client:
     assert app.state.pipeline.step_once() is True
     app.state.pipeline.start = lambda: None
     assert client.put("/api/source", json={"kind": "device", "uri": "0"}).status_code == 200
     assert app.state.pipeline.step_once() is True
