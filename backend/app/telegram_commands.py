"""Telegram bot commands (/arm, /disarm, /schedule, /status, /photo) with Romanian replies.

Pure logic: the router gets the command text and talks to the rest of Vigilo only through
the SystemControl port, so it is tested without Telegram, a camera or a database.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from .schemas import ArmingMode, ArmingState

DEFAULT_TIMEZONE = "Europe/Bucharest"

# Registered with setMyCommands, so Telegram shows them in the "/" menu.
BOT_COMMANDS: tuple[tuple[str, str], ...] = (
    ("arm", "Armează sistemul acum"),
    ("disarm", "Sunt eu: dezarmează sistemul"),
    ("schedule", "Armare după program"),
    ("status", "Starea sistemului și a camerei"),
    ("photo", "Imaginea de acum de la cameră"),
)


@dataclass(frozen=True)
class SystemStatus:
    arming: ArmingState
    fps: float
    people: int
    open_incidents: int


@dataclass(frozen=True)
class BotReply:
    text: str
    photo: bytes | None = None


class SystemControl(Protocol):
    """What the bot may do with Vigilo (implemented in main.py)."""

    def set_arming_mode(self, mode: ArmingMode) -> ArmingState: ...

    def status(self) -> SystemStatus: ...

    def current_frame(self) -> bytes | None: ...


def _people_ro(count: int) -> str:
    if count == 1:
        return "1 persoană"
    return f"{count} persoane"


def _armed_now_ro(state: ArmingState) -> str:
    return "armat" if state.armed_now else "dezarmat"


def _mode_ro(state: ArmingState) -> str:
    if state.mode == "armed":
        return "armat manual"
    if state.mode == "disarmed":
        return "dezarmat manual"
    return f"după program {state.schedule.start}-{state.schedule.end}"


HELP_TEXT = "Comenzi Vigilo:\n" + "\n".join(f"/{name} - {description}" for name, description in BOT_COMMANDS)


def parse_command(text: str) -> str | None:
    """'/Status@VigiloBot extra' -> 'status'; None if the text is not a command."""
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    word = stripped[1:].split(maxsplit=1)[0] if len(stripped) > 1 else ""
    return word.split("@", 1)[0].lower()


class CommandRouter:
    """Turns a command message into a reply, through the SystemControl port."""

    def __init__(
        self,
        control: SystemControl,
        now: Callable[[], float],
        tz_name: str = DEFAULT_TIMEZONE,
    ) -> None:
        self._control = control
        self._now = now
        self._tz = ZoneInfo(tz_name)

    def handle(self, text: str) -> BotReply:
        command = parse_command(text)
        if command == "arm":
            self._control.set_arming_mode("armed")
            return BotReply("Sistem armat. Alertele sunt active până dezarmezi.")
        if command == "disarm":
            self._control.set_arming_mode("disarmed")
            return BotReply("Sistem dezarmat. Nu trimit alerte până nu armezi din nou sau revii la program (/schedule).")
        if command == "schedule":
            state = self._control.set_arming_mode("schedule")
            return BotReply(
                f"Armare după program, {state.schedule.start}-{state.schedule.end}. Acum: {_armed_now_ro(state)}."
            )
        if command == "status":
            return BotReply(self._status_text(self._control.status()))
        if command == "photo":
            frame = self._control.current_frame()
            if frame is None:
                return BotReply("Camera nu trimite imagini acum.")
            return BotReply(f"Imaginea de acum, ora {self._local_time()}.", photo=frame)
        return BotReply(HELP_TEXT)

    def _local_time(self) -> str:
        return datetime.fromtimestamp(self._now(), tz=self._tz).strftime("%H:%M")

    def _status_text(self, status: SystemStatus) -> str:
        camera = (
            f"Camera: activă, {status.fps:g} fps, {_people_ro(status.people)} în imagine."
            if status.fps > 0
            else "Camera: nu trimite imagini."
        )
        return "\n".join(
            [
                f"Vigilo, ora {self._local_time()}",
                f"Sistem: {_armed_now_ro(status.arming)} acum ({_mode_ro(status.arming)}).",
                camera,
                f"Incidente deschise: {status.open_incidents}.",
            ]
        )
