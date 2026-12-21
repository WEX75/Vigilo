import json
import logging
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.clock import FakeClock
from app.main import create_app
from app.notify import TelegramNotifier, build_inline_keyboard
from app.schemas import ArmingMode, ArmingSchedule, ArmingState, Track
from app.telegram_commands import BOT_COMMANDS, BotReply, CommandRouter, SystemStatus, parse_command
from app.tracker import FakeTracker
from app.video import FakeSource

# 2026-12-21 01:30 UTC = 03:30 in Bucharest
NIGHT = 1_797_816_600.0


class FakeControl:
    def __init__(self, frame: bytes | None = b"jpeg") -> None:
        self.mode: ArmingMode = "schedule"
        self.frame = frame
        self.fps = 12.5
        self.people = 2
        self.open_incidents = 1

    def _state(self) -> ArmingState:
        armed = self.mode == "armed" or self.mode == "schedule"
        return ArmingState(mode=self.mode, schedule=ArmingSchedule(start="22:00", end="07:00"), armed_now=armed)

    def set_arming_mode(self, mode: ArmingMode) -> ArmingState:
        self.mode = mode
        return self._state()

    def status(self) -> SystemStatus:
        return SystemStatus(arming=self._state(), fps=self.fps, people=self.people, open_incidents=self.open_incidents)

    def current_frame(self) -> bytes | None:
        return self.frame


def router(control: FakeControl) -> CommandRouter:
    return CommandRouter(control, now=lambda: NIGHT)


def test_commands_are_parsed_like_telegram_sends_them() -> None:
    assert parse_command("/arm") == "arm"
    assert parse_command("  /Status@VigiloBot  ") == "status"
    assert parse_command("/photo acum") == "photo"
    assert parse_command("salut") is None
    assert parse_command("/") == ""


def test_arm_disarm_and_schedule_change_the_mode_and_answer_in_romanian() -> None:
    control = FakeControl()
    r = router(control)
    assert r.handle("/arm").text.startswith("Sistem armat.")
    assert control.mode == "armed"
    assert r.handle("/disarm").text.startswith("Sistem dezarmat.")
    assert control.mode == "disarmed"
    assert r.handle("/schedule").text == "Armare după program, 22:00-07:00. Acum: armat."
    assert control.mode == "schedule"


def test_status_describes_arming_camera_and_open_incidents() -> None:
    control = FakeControl()
    text = router(control).handle("/status").text
    assert text.splitlines() == [
        "Vigilo, ora 03:30",
        "Sistem: armat acum (după program 22:00-07:00).",
        "Camera: activă, 12.5 fps, 2 persoane în imagine.",
        "Incidente deschise: 1.",
    ]
    control.fps = 0.0
    assert "Camera: nu trimite imagini." in router(control).handle("/status").text


def test_photo_sends_the_current_frame_or_says_the_camera_is_silent() -> None:
    reply = router(FakeControl(frame=b"\xff\xd8frame")).handle("/photo")
    assert reply == BotReply("Imaginea de acum, ora 03:30.", photo=b"\xff\xd8frame")
    assert router(FakeControl(frame=None)).handle("/photo") == BotReply("Camera nu trimite imagini acum.")


def test_unknown_commands_and_plain_text_get_the_command_list() -> None:
    control = FakeControl()
    for text in ("/start", "/help", "salut", "/foo"):
        reply = router(control).handle(text)
        assert reply.text.startswith("Comenzi Vigilo:")
        assert all(f"/{name}" in reply.text for name, _ in BOT_COMMANDS)
    assert control.mode == "schedule"


def test_every_alert_has_a_sunt_eu_disarm_button() -> None:
    keyboard = build_inline_keyboard(7)
    buttons = [button for row in keyboard["inline_keyboard"] for button in row]
    assert {"text": "Sunt eu / Dezarmează", "callback_data": "disarm:7"} in buttons


class Recorder:
    """httpx.MockTransport handler that records what the bot sends."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/getUpdates"):
            time.sleep(0.02)  # like a long poll, so a background poller does not spin
            return httpx.Response(200, json={"ok": True, "result": []})
        return httpx.Response(200, json={"ok": True, "result": True})

    def calls(self, method: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith(f"/{method}")]


def make_notifier(recorder: Recorder, **kwargs) -> TelegramNotifier:
    return TelegramNotifier(
        token="123456:SECRET",
        chat_id="1001",
        escalation_chat_id="2002",
        client=httpx.Client(transport=httpx.MockTransport(recorder)),
        **kwargs,
    )


def message(chat_id: int, text: str) -> dict:
    return {"update_id": 1, "message": {"message_id": 5, "chat": {"id": chat_id}, "text": text}}


def test_owner_and_escalation_contact_can_send_commands() -> None:
    recorder = Recorder()
    seen: list[str] = []

    def handle(text: str) -> BotReply:
        seen.append(text)
        return BotReply("Sistem armat.")

    notifier = make_notifier(recorder, on_command=handle)
    assert notifier.process_update(message(1001, "/arm")) is True
    assert notifier.process_update(message(2002, "/arm")) is True
    assert seen == ["/arm", "/arm"]
    replies = [json.loads(r.read()) for r in recorder.calls("sendMessage")]
    assert replies == [{"chat_id": "1001", "text": "Sistem armat."}, {"chat_id": "2002", "text": "Sistem armat."}]


def test_photo_reply_is_sent_as_a_photo() -> None:
    recorder = Recorder()
    notifier = make_notifier(recorder, on_command=lambda text: BotReply("Imaginea de acum.", photo=b"\xff\xd8x"))
    notifier.process_update(message(1001, "/photo"))
    (sent,) = recorder.calls("sendPhoto")
    body = sent.read()
    assert b"Imaginea de acum." in body
    assert b"\xff\xd8x" in body
    assert b'name="chat_id"\r\n\r\n1001' in body


def test_strangers_are_ignored_and_logged_without_their_text(caplog: pytest.LogCaptureFixture) -> None:
    recorder = Recorder()
    commands: list[str] = []
    actions: list[tuple[str, int]] = []
    notifier = make_notifier(
        recorder,
        on_command=lambda text: commands.append(text) or BotReply("x"),
        on_action=lambda action, incident_id: actions.append((action, incident_id)),
    )
    with caplog.at_level(logging.WARNING):
        assert notifier.process_update(message(666, "/disarm parola-secreta")) is False
        stranger_button = {"callback_query": {"id": "cb", "data": "disarm:3", "message": {"chat": {"id": 666}}}}
        assert notifier.process_update(stranger_button) is False
        assert notifier.process_update({"callback_query": {"id": "cb", "data": "ack:3"}}) is False

    assert commands == [] and actions == []
    assert recorder.requests == [], "nothing is sent back to a stranger"
    assert "666" in caplog.text
    assert "parola-secreta" not in caplog.text
    assert "disarm" not in caplog.text
    assert "SECRET" not in caplog.text


def test_sunt_eu_button_reaches_the_action_handler_and_is_answered() -> None:
    recorder = Recorder()
    actions: list[tuple[str, int]] = []
    notifier = make_notifier(recorder, on_action=lambda action, incident_id: actions.append((action, incident_id)))
    button = {"callback_query": {"id": "cb-9", "data": "disarm:9", "message": {"chat": {"id": 2002}}}}
    assert notifier.process_update(button) is True
    assert actions == [("disarm", 9)]
    (answer,) = recorder.calls("answerCallbackQuery")
    assert json.loads(answer.read())["text"] == "Sistem dezarmat. Incidentul a fost marcat ca alarmă falsă."


def test_commands_are_registered_with_set_my_commands() -> None:
    recorder = Recorder()
    notifier = make_notifier(recorder, on_command=lambda text: BotReply("x"))
    assert notifier.register_commands() is True
    (sent,) = recorder.calls("setMyCommands")
    commands = json.loads(sent.read())["commands"]
    assert [c["command"] for c in commands] == ["arm", "disarm", "schedule", "status", "photo"]
    assert all(c["description"] for c in commands)


def test_poller_registers_commands_once_and_asks_for_messages() -> None:
    recorder = Recorder()
    notifier = make_notifier(recorder, on_command=lambda text: BotReply("x"), retry_seconds=0.0)
    notifier.start()
    deadline = time.monotonic() + 2.0
    while len(recorder.calls("getUpdates")) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    notifier.stop()
    assert len(recorder.calls("setMyCommands")) == 1
    allowed = json.loads(recorder.calls("getUpdates")[0].url.params["allowed_updates"])
    assert set(allowed) == {"callback_query", "message"}


def test_failed_registration_is_logged_once_without_the_token(caplog: pytest.LogCaptureFixture) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    notifier = TelegramNotifier(
        token="123456:SECRET", chat_id="1001", client=httpx.Client(transport=httpx.MockTransport(refuse))
    )
    assert notifier.register_commands() is False
    assert notifier.register_commands() is False
    assert caplog.text.count("failed to register Telegram commands") == 1
    assert "SECRET" not in caplog.text


def test_commands_and_sunt_eu_act_on_the_real_app(tmp_path: Path) -> None:
    clock = FakeClock(start=NIGHT)
    recorder = Recorder()
    notifier = make_notifier(recorder)
    person = Track(label="person", confidence=0.9, box=(0.3, 0.2, 0.6, 0.9), track_id=1)
    app = create_app(
        source=FakeSource([np.zeros((480, 640, 3), dtype=np.uint8)]),
        tracker=FakeTracker([[person]]),
        db_path=tmp_path / "vigilo.db",
        clock=clock,
        notifier=notifier,
        snapshot_dir=tmp_path / "snaps",
        auto_start=False,
    )
    with TestClient(app) as client:
        notifier.process_update(message(1001, "/disarm"))
        assert client.get("/api/arming").json()["mode"] == "disarmed"
        notifier.process_update(message(1001, "/arm"))
        assert client.get("/api/arming").json()["mode"] == "armed"

        zone = client.post("/api/zones", json={"name": "Intrare", "kind": "forbidden", "rect": [0, 0, 1, 1]}).json()
        client.post("/api/rules", json={"zone_id": zone["id"], "type": "intrusion", "seconds": 1, "severity": "high"})
        for _ in range(3):
            app.state.pipeline.step_once()
            clock.advance(0.6)
        (incident,) = client.get("/api/incidents").json()
        assert incident["status"] == "open"

        notifier.process_update(message(1001, "/status"))
        status_reply = json.loads(recorder.calls("sendMessage")[-1].read())["text"]
        assert "Sistem: armat acum (armat manual)." in status_reply
        assert "Incidente deschise: 1." in status_reply

        button = {"callback_query": {"id": "cb", "data": f"disarm:{incident['id']}", "message": {"chat": {"id": 1001}}}}
        notifier.process_update(button)
        assert client.get("/api/incidents").json()[0]["status"] == "false_alarm"
        arming = client.get("/api/arming").json()
        assert arming["mode"] == "disarmed" and arming["armed_now"] is False
