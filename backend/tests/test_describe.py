"""Optional incident description by a local vision-language model, tested with a fake model."""

import base64
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.clock import FakeClock
from app.database import Database, IncidentRepository
from app.describe import (
    FakeDescriber,
    OllamaDescriber,
    attach_incident_describer,
    clean_description,
    create_describer_from_env,
)
from app.events import InProcessEventBus
from app.incidents import INCIDENTS_TOPIC, IncidentManager
from app.main import create_app
from app.notify import FakeNotifier
from app.schemas import Track
from app.security import RuleHit
from app.snapshots import SnapshotStore
from app.tracker import FakeTracker
from app.video import FakeSource


@pytest.mark.parametrize(
    "answer, expected",
    [
        ("O persoană stă lângă ușă.", "O persoană stă lângă ușă."),
        ("**Două persoane** stau în fața ușii de aproape un minut. Apoi pleacă.", "Două persoane stau în fața ușii de aproape un minut."),
        ("o persoană se apleacă spre încuietoare", "O persoană se apleacă spre încuietoare."),
        ("O persoană părăsește zona de lângă poartă.", "O persoană părăsește zona de lângă poartă."),
        ("Nu se vede nicio persoană.", "Nu se vede nicio persoană."),
    ],
)
def test_answers_about_actions_are_kept_as_one_sentence(answer: str, expected: str) -> None:
    assert clean_description(answer) == expected


@pytest.mark.parametrize(
    "answer",
    [
        "Un bărbat stă lângă ușă.",
        "O femeie se uită pe geam.",
        "O persoană tânără stă la ușă.",
        "O persoană cu glugă stă la ușă.",
        "O persoană îmbrăcată în negru se apleacă.",
        "O persoană cu barbă și ochelari stă la ușă.",
        "O persoană de aproximativ 30 de ani așteaptă.",
        "A man is standing at the door.",
        "",
        "   ",
    ],
)
def test_answers_about_who_someone_is_are_dropped(answer: str) -> None:
    assert clean_description(answer) is None


def test_long_answers_are_cut() -> None:
    long = "O persoană " + "stă lângă ușă și " * 30 + "pleacă."
    cleaned = clean_description(long)
    assert cleaned is not None and len(cleaned) <= 220 and cleaned.endswith("...")


def test_ollama_describer_sends_the_photo_and_the_romanian_prompt() -> None:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.read()))
        assert request.url.path == "/api/generate"
        return httpx.Response(200, json={"response": "O persoană stă lângă ușă."})

    describer = OllamaDescriber(
        "gemma3:4b", "http://127.0.0.1:11434/", client=httpx.Client(transport=httpx.MockTransport(handler)), cpu_only=True
    )
    assert describer.describe(b"\xff\xd8jpeg") == "O persoană stă lângă ușă."
    (body,) = sent
    assert body["model"] == "gemma3:4b" and body["stream"] is False
    assert base64.b64decode(body["images"][0]) == b"\xff\xd8jpeg"
    assert "limba română" in body["prompt"] and "Nu descrie fețe" in body["prompt"]
    assert body["options"]["num_gpu"] == 0 and body["options"]["temperature"] == 0


def test_descriptions_are_off_unless_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIGILO_DESCRIBE", raising=False)
    assert create_describer_from_env() is None
    monkeypatch.setenv("VIGILO_DESCRIBE", "1")
    monkeypatch.setenv("VIGILO_DESCRIBE_MODEL", "qwen2.5vl:3b")
    describer = create_describer_from_env()
    assert describer is not None and describer.name == "ollama:qwen2.5vl:3b"


class Setup:
    def __init__(self, tmp_path: Path, describer) -> None:
        self.db = Database(tmp_path / "vigilo.db")
        self.repo = IncidentRepository(self.db)
        self.bus = InProcessEventBus()
        self.snapshots = SnapshotStore(directory=tmp_path / "snaps")
        self.events: list[dict] = []
        self.bus.subscribe(INCIDENTS_TOPIC, self.events.append)
        self.manager = IncidentManager(self.repo, bus=self.bus, snapshots=self.snapshots)
        self.detach = attach_incident_describer(self.bus, describer, self.repo, self.snapshots, async_delivery=False)

    def open(self, zone: str = "z", frame: bytes | None = b"\xff\xd8photo"):
        hit = RuleHit(zone_id=zone, zone_name="Intrare", rule_id="r", rule_type="loiter", severity="high", people_count=1)
        return self.manager.handle_hit(hit, 1_800_000_000.0, frame=frame)


def test_a_new_incident_gets_its_description_and_the_dashboard_is_told(tmp_path: Path) -> None:
    describer = FakeDescriber()
    s = Setup(tmp_path, describer)
    incident = s.open()
    assert describer.images == [b"\xff\xd8photo"]
    assert s.repo.get(incident.id).description == "O persoană stă lângă ușă."
    assert [e["type"] for e in s.events] == ["incident_opened", "incident_updated"]
    assert s.events[-1]["incident"].description == "O persoană stă lângă ușă."


def test_no_photo_no_description_and_personal_traits_are_not_stored(tmp_path: Path, caplog) -> None:
    describer = FakeDescriber("Un bărbat cu glugă stă la ușă.")
    s = Setup(tmp_path, describer)
    without_photo = s.open(zone="a", frame=None)
    assert describer.images == []
    with caplog.at_level(logging.WARNING):
        with_photo = s.open(zone="b")
    assert s.repo.get(without_photo.id).description is None
    assert s.repo.get(with_photo.id).description is None
    assert "description dropped" in caplog.text and "bărbat" not in caplog.text


def test_a_missing_model_server_is_logged_once_and_alerts_go_on(tmp_path: Path, caplog) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    describer = OllamaDescriber(client=httpx.Client(transport=httpx.MockTransport(refuse)))
    s = Setup(tmp_path, describer)
    with caplog.at_level(logging.ERROR):
        first, second = s.open(zone="a"), s.open(zone="b")
    assert first is not None and second is not None
    assert caplog.text.count("incident description failed") == 1


def test_the_app_stores_and_returns_the_description(tmp_path: Path) -> None:
    clock = FakeClock()
    person = Track(label="person", confidence=0.9, box=(0.3, 0.2, 0.6, 0.9), track_id=1)
    app = create_app(
        source=FakeSource([np.zeros((480, 640, 3), dtype=np.uint8)]),
        tracker=FakeTracker([[person]]),
        db_path=tmp_path / "vigilo.db",
        clock=clock,
        notifier=FakeNotifier(),
        snapshot_dir=tmp_path / "snaps",
        describer=FakeDescriber("O persoană stă nemișcată lângă ușă"),
        auto_start=False,
    )
    with TestClient(app) as client:
        client.put("/api/arming", json={"mode": "armed", "schedule": {"start": "22:00", "end": "07:00"}})
        zone = client.post("/api/zones", json={"name": "Intrare", "kind": "forbidden", "rect": [0, 0, 1, 1]}).json()
        client.post("/api/rules", json={"zone_id": zone["id"], "type": "intrusion", "seconds": 1})
        for _ in range(4):
            app.state.pipeline.step_once()
            clock.advance(0.6)
        (incident,) = client.get("/api/incidents").json()
        assert incident["description"] == "O persoană stă nemișcată lângă ușă."


def test_an_old_database_gets_the_description_column(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, opened_at TEXT NOT NULL, zone_id TEXT, "
        "zone_name TEXT, rule_types TEXT NOT NULL, severity TEXT NOT NULL, status TEXT NOT NULL, "
        "people_count INTEGER NOT NULL, snapshot_path TEXT)"
    )
    conn.execute(
        "INSERT INTO incidents (opened_at, zone_id, zone_name, rule_types, severity, status, people_count) "
        "VALUES (?, 'z', 'Intrare', '[\"loiter\"]', 'high', 'open', 1)",
        (datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat(),),
    )
    conn.commit()
    conn.close()

    db = Database(path)
    repo = IncidentRepository(db)
    (old,) = repo.recent()
    assert old.description is None
    assert repo.set_description(old.id, "O persoană stă lângă ușă.").description == "O persoană stă lângă ușă."
    db.close()
