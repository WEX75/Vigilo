import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.clock import FakeClock
from app.database import Database, IncidentRepository
from app.events import InProcessEventBus
from app.incidents import IncidentManager
from app.notify import (
 ConsoleNotifier,
 FakeNotifier,
 TelegramNotifier,
 attach_incident_notifier,
 create_notifier,
)
from app.schemas import Incident
from app.security import RuleHit
from app.snapshots import SnapshotStore


def sample_incident(incident_id: int = 1, people_count: int = 2) -> Incident:
 return Incident(
     id=incident_id,
     opened_at=datetime(2026, 11, 28, 0, 14, tzinfo=timezone.utc),
     zone_id="z-door",
     zone_name="Intrare",
     rule_types=["loiter"],
     severity="high",
     status="open",
     people_count=people_count,
     snapshot_url=f"/api/incidents/{incident_id}/snapshot",
 )


def test_fake_notifier_receives_exact_one_notification_per_incident(tmp_path: Path) -> None:
 clock = FakeClock()
 db = Database(tmp_path / "vigilo.db")
 repo = IncidentRepository(db)
 bus = InProcessEventBus()
 snapshots = SnapshotStore(directory=tmp_path / "snaps")
 notifier = FakeNotifier()

 detach = attach_incident_notifier(bus, notifier, snapshots=snapshots, repo=repo, async_delivery=False)
 mgr = IncidentManager(repo, bus=bus, snapshots=snapshots, escalation_seconds=180.0)

 hit1 = RuleHit(
     zone_id="z-door",
     zone_name="Intrare",
     rule_id="r1",
     rule_type="loiter",
     severity="low",
     people_count=1,
 )
 inc = mgr.handle_hit(hit1, clock.now(), frame=b"\xff\xd8\xff\xe0jpeg-bytes")
 assert inc is not None
 assert len(notifier.notifications) == 1
 assert notifier.notifications[0].escalated is False
 assert notifier.notifications[0].snapshot == b"\xff\xd8\xff\xe0jpeg-bytes"

 clock.advance(10.0)
 hit2 = RuleHit(
     zone_id="z-door",
     zone_name="Intrare",
     rule_id="r2",
     rule_type="group",
     severity="high",
     people_count=3,
 )
 mgr.handle_hit(hit2, clock.now(), frame=b"\xff\xd8\xff\xe0second-frame")
 assert len(notifier.notifications) == 1

 clock.advance(180.0)
 mgr.check_escalations(clock.now())
 assert len(notifier.notifications) == 2
 assert notifier.notifications[1].escalated is True

 detach()
 db.close()


def test_telegram_notifier_sends_photo_with_romanian_buttons() -> None:
 requests: list[httpx.Request] = []

 def handler(request: httpx.Request) -> httpx.Response:
     requests.append(request)
     return httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})

 client = httpx.Client(transport=httpx.MockTransport(handler))
 notifier = TelegramNotifier(
     token="123456:TEST_TOKEN",
     chat_id="1001",
     escalation_chat_id="2002",
     client=client,
 )

 inc = sample_incident(incident_id=7, people_count=2)
 notifier.notify_incident(inc, snapshot=b"\xff\xd8\xff\xe0test-jpeg", escalated=False)

 assert len(requests) == 1
 req = requests[0]
 assert req.method == "POST"
 assert req.url.path == "/bot123456:TEST_TOKEN/sendPhoto"

 body_text = req.read().decode("utf-8", errors="replace")
 assert "1001" in body_text
 assert "Vigilo: 2 persoane detectate" in body_text
 assert "zona Intrare" in body_text
 assert "02:14" in body_text
 assert "Tu decizi" in body_text
 assert "ack:7" in body_text
 assert "false_alarm:7" in body_text
 assert "snooze:7" in body_text
 assert "Mă ocup" in body_text
 assert "Alarmă falsă" in body_text
 assert "Ignoră 1 oră" in body_text

 notifier.notify_incident(inc, snapshot=None, escalated=True)
 assert len(requests) == 2
 esc_req = requests[1]
 assert esc_req.url.path == "/bot123456:TEST_TOKEN/sendMessage"
 esc_payload = json.loads(esc_req.read().decode("utf-8"))
 assert esc_payload["chat_id"] == "2002"
 assert esc_payload["text"].startswith("[ESCALADAT] Vigilo:")

 client.close()


def test_telegram_notifier_handles_callback_buttons_and_updates_incident(tmp_path: Path) -> None:
 clock = FakeClock()
 db = Database(tmp_path / "vigilo.db")
 mgr = IncidentManager(IncidentRepository(db))
 inc = mgr.handle_hit(
     RuleHit(
         zone_id="z-door",
         zone_name="Intrare",
         rule_id="r1",
         rule_type="intrusion",
         severity="high",
         people_count=1,
     ),
     clock.now(),
 )
 assert inc is not None

 answered: list[dict] = []

 def handler(request: httpx.Request) -> httpx.Response:
     if request.url.path.endswith("/getUpdates"):
         return httpx.Response(
             200,
             json={
                 "ok": True,
                 "result": [
                     {
                         "update_id": 500,
                         "callback_query": {
                             "id": "cb-1",
                             "data": f"ack:{inc.id}",
                             "message": {"chat": {"id": 1001}},
                         },
                     }
                 ],
             },
         )
     if request.url.path.endswith("/answerCallbackQuery"):
         answered.append(json.loads(request.read().decode("utf-8")))
         return httpx.Response(200, json={"ok": True, "result": True})
     return httpx.Response(404)

 def apply_action(action: str, incident_id: int) -> None:
     if action == "ack":
         mgr.acknowledge(incident_id, clock.now())
     elif action == "false_alarm":
         mgr.mark_false_alarm(incident_id, clock.now())
     elif action == "snooze":
         mgr.snooze(incident_id, clock.now())

 client = httpx.Client(transport=httpx.MockTransport(handler))
 notifier = TelegramNotifier(
     token="123456:TEST_TOKEN",
     chat_id="1001",
     client=client,
     on_action=apply_action,
 )

 handled = notifier.poll_once()
 assert handled == 1
 assert len(answered) == 1
 assert answered[0]["callback_query_id"] == "cb-1"
 assert answered[0]["text"] == "Incident confirmat."

 updated = IncidentRepository(db).get(inc.id)
 assert updated is not None
 assert updated.status == "acknowledged"

 client.close()
 db.close()


def test_create_notifier_falls_back_to_console_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
 monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
 monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
 notifier = create_notifier()
 assert isinstance(notifier, ConsoleNotifier)


def test_startup_log_says_which_notifier_is_used(caplog: pytest.LogCaptureFixture) -> None:
 with caplog.at_level(logging.INFO):
     create_notifier(token="", chat_id="1001", escalation_chat_id="")
     assert "console only" in caplog.text
     assert "TELEGRAM_BOT_TOKEN" in caplog.text
     caplog.clear()

     notifier = create_notifier(token="123456:SECRET", chat_id="1001", escalation_chat_id="2002")
     assert isinstance(notifier, TelegramNotifier)
     assert "Telegram" in caplog.text
     assert "SECRET" not in caplog.text
     notifier.stop()


def test_telegram_errors_are_logged_without_the_token(caplog: pytest.LogCaptureFixture) -> None:
 """The bot token is part of the request URL, which httpx puts in its error messages."""

 def refuse(request: httpx.Request) -> httpx.Response:
     return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

 def unreachable(request: httpx.Request) -> httpx.Response:
     raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

 for handler, reason in ((refuse, "chat not found"), (unreachable, "ConnectError")):
     caplog.clear()
     notifier = TelegramNotifier(
         token="123456:SECRET",
         chat_id="1001",
         client=httpx.Client(transport=httpx.MockTransport(handler)),
     )
     notifier.notify_incident(sample_incident(), snapshot=b"jpeg")
     notifier.process_update({"callback_query": {"id": "cb-1", "data": "ack:1", "message": {"chat": {"id": 1001}}}})
     assert caplog.text.count(reason) == 2
     assert "SECRET" not in caplog.text


def test_polling_error_is_logged_once_and_without_the_token(caplog: pytest.LogCaptureFixture) -> None:
 calls = 0

 def handler(request: httpx.Request) -> httpx.Response:
     nonlocal calls
     calls += 1
     if calls == 3:
         notifier._stop_event.set()
     return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

 notifier = TelegramNotifier(
     token="123456:SECRET",
     chat_id="1001",
     client=httpx.Client(transport=httpx.MockTransport(handler)),
     retry_seconds=0.0,
 )
 notifier._poll_loop()
 assert calls == 3
 assert caplog.text.count("Unauthorized") == 1
 assert "SECRET" not in caplog.text
