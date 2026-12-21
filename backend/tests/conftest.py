import pytest


@pytest.fixture(autouse=True)
def _allow_test_client_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Starlette's TestClient calls the app as http://testserver."""
    monkeypatch.setenv("VIGILO_ALLOWED_HOSTS", "testserver")


@pytest.fixture(autouse=True)
def _clean_ffmpeg_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """RtspSource writes OPENCV_FFMPEG_CAPTURE_OPTIONS into the process environment; start each test
    without it and remove it afterwards, so one test cannot change what another sees."""
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", raising=False)
