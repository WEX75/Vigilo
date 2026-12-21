"""Alert notifications (Strategy): TelegramNotifier, ConsoleNotifier, and FakeNotifier."""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx

from .database import IncidentRepository
from .durations import format_duration_ro
from .events import EventBus, Unsubscribe
from .incidents import DEFAULT_SNOOZE_SECONDS, INCIDENTS_TOPIC
from .schemas import Incident
from .snapshots import SnapshotStore
from .telegram_commands import BOT_COMMANDS, BotReply

logger = logging.getLogger(__name__)

CommandHandler = Callable[[str], BotReply]

DEFAULT_TIMEZONE = "Europe/Bucharest"

_RULE_LABELS_RO: dict[str, str] = {
 "loiter": "staționare prelungită",
 "group": "grup de persoane",
 "repeated_entries": "intrări repetate",
 "intrusion": "intruziune în interior",
 "camera_offline": "cameră offline (flux video întrerupt)",
 "crouching": "persoană ghemuită",
 "hands_high": "mâini ridicate",
 "lying_still": "persoană căzută, nemișcată",
}

_ACTION_CONFIRMATIONS_RO: dict[str, str] = {
 "ack": "Incident confirmat.",
 "false_alarm": "Incident marcat ca alarmă falsă.",
 "snooze": "Alertele pentru această zonă au fost ignorate timp de {snooze}.",
 "disarm": "Sistem dezarmat. Incidentul a fost marcat ca alarmă falsă.",
}


def format_incident_message(
 incident: Incident,
 tz_name: str = DEFAULT_TIMEZONE,
 *,
 escalated: bool = False,
) -> str:
 """Format a clear Romanian alert message without emojis."""
 local_dt = incident.opened_at.astimezone(ZoneInfo(tz_name))
 hour_str = local_dt.strftime("%H:%M")
 reasons = ", ".join(_RULE_LABELS_RO.get(r, r) for r in incident.rule_types)
 zone_part = f"zona {incident.zone_name}" if incident.zone_name else "sistem"

 if incident.people_count <= 0:
     subject = f"Alertă ({reasons})"
 elif incident.people_count == 1:
     subject = f"1 persoană detectată ({reasons})"
 else:
     subject = f"{incident.people_count} persoane detectate ({reasons})"

 prefix = "[ESCALADAT] " if escalated else ""
 return f"{prefix}Vigilo: {subject} în {zone_part}, {hour_str}. Tu decizi dacă suni la 112."


def build_inline_keyboard(incident_id: int, snooze_seconds: float = DEFAULT_SNOOZE_SECONDS) -> dict[str, Any]:
 """Build Telegram inline keyboard for owner response."""
 return {
     "inline_keyboard": [
         [
             {"text": "Mă ocup", "callback_data": f"ack:{incident_id}"},
             {"text": "Alarmă falsă", "callback_data": f"false_alarm:{incident_id}"},
             {"text": f"Ignoră {format_duration_ro(snooze_seconds)}", "callback_data": f"snooze:{incident_id}"},
         ],
         [{"text": "Sunt eu / Dezarmează", "callback_data": f"disarm:{incident_id}"}],
     ]
 }


@dataclass(frozen=True)
class SentNotification:
 incident: Incident
 snapshot: bytes | None
 escalated: bool


class Notifier(Protocol):
 def notify_incident(
     self,
     incident: Incident,
     snapshot: bytes | None = None,
     *,
     escalated: bool = False,
 ) -> None: ...

 def start(self) -> None: ...

 def stop(self) -> None: ...


class FakeNotifier:
 """In-memory notifier for tests."""

 def __init__(self) -> None:
     self.notifications: list[SentNotification] = []

 def notify_incident(
     self,
     incident: Incident,
     snapshot: bytes | None = None,
     *,
     escalated: bool = False,
 ) -> None:
     self.notifications.append(SentNotification(incident=incident, snapshot=snapshot, escalated=escalated))

 def start(self) -> None:
     pass

 def stop(self) -> None:
     pass


class ConsoleNotifier:
 """Fallback notifier when Telegram credentials are not configured."""

 def __init__(self, tz_name: str = DEFAULT_TIMEZONE) -> None:
     self._tz_name = tz_name

 def notify_incident(
     self,
     incident: Incident,
     snapshot: bytes | None = None,
     *,
     escalated: bool = False,
 ) -> None:
     msg = format_incident_message(incident, tz_name=self._tz_name, escalated=escalated)
     logger.warning("%s (snapshot=%s)", msg, "yes" if snapshot else "no")

 def start(self) -> None:
     pass

 def stop(self) -> None:
     pass


def _chat_id_of(update: dict[str, Any]) -> str | None:
 """Chat of a message, or of the message a pressed button belongs to."""
 message = update.get("message")
 if not isinstance(message, dict):
     callback = update.get("callback_query")
     message = callback.get("message") if isinstance(callback, dict) else None
 chat = message.get("chat") if isinstance(message, dict) else None
 chat_id = chat.get("id") if isinstance(chat, dict) else None
 return None if chat_id is None else str(chat_id)


class TelegramNotifier:
 """Sends incident photos/messages via Telegram Bot API, polls button presses and commands.

 Only TELEGRAM_CHAT_ID and TELEGRAM_ESCALATION_CHAT_ID may press buttons or send commands.
 Anything else is ignored and logged with its chat ID, never with its text.
 """

 def __init__(
     self,
     token: str,
     chat_id: str,
     escalation_chat_id: str | None = None,
     *,
     client: httpx.Client | None = None,
     tz_name: str = DEFAULT_TIMEZONE,
     on_action: Callable[[str, int], Any] | None = None,
     on_command: CommandHandler | None = None,
     poll_timeout: int = 10,
     retry_seconds: float = 1.0,
     snooze_seconds: float = DEFAULT_SNOOZE_SECONDS,
 ) -> None:
     self._token = token.strip()
     self._chat_id = chat_id.strip()
     self._escalation_chat_id = escalation_chat_id.strip() if escalation_chat_id else None
     self._allowed_chats = {c for c in (self._chat_id, self._escalation_chat_id) if c}
     self._base_url = f"https://api.telegram.org/bot{self._token}"
     self._owns_client = client is None
     self._client = client or httpx.Client(timeout=float(poll_timeout + 5))
     self._tz_name = tz_name
     self._on_action = on_action
     self._on_command = on_command
     self._poll_timeout = poll_timeout
     self._retry_seconds = retry_seconds
     self._snooze_seconds = snooze_seconds

     self._offset = 0
     self._commands_registered = False
     self._register_error: str | None = None
     self._stop_event = threading.Event()
     self._poll_thread: threading.Thread | None = None

 def _describe_error(self, exc: httpx.HTTPError) -> str:
     """Short reason for the log. Never log the exception itself: its URL contains the bot token."""
     if isinstance(exc, httpx.HTTPStatusError):
         try:
             reason = exc.response.json()["description"]
         except (ValueError, KeyError, TypeError):
             reason = exc.response.reason_phrase
         return f"HTTP {exc.response.status_code}: {reason}"
     return f"{type(exc).__name__}: {exc}".replace(self._token, "***")

 def set_action_handler(self, handler: Callable[[str, int], Any] | None) -> None:
     self._on_action = handler

 def set_command_handler(self, handler: CommandHandler | None) -> None:
     self._on_command = handler

 def register_commands(self) -> bool:
     """Publish the command list (setMyCommands), so Telegram shows it in the "/" menu."""
     try:
         resp = self._client.post(
             f"{self._base_url}/setMyCommands",
             json={"commands": [{"command": name, "description": text} for name, text in BOT_COMMANDS]},
         )
         resp.raise_for_status()
     except httpx.HTTPError as exc:
         error = self._describe_error(exc)
         if error != self._register_error:  # retried on every poll, logged once per reason
             logger.error("failed to register Telegram commands: %s", error)
         self._register_error = error
         return False
     self._commands_registered = True
     self._register_error = None
     logger.info("Telegram commands registered: %s", ", ".join(f"/{name}" for name, _ in BOT_COMMANDS))
     return True

 def _send_reply(self, chat_id: str, reply: BotReply) -> None:
     try:
         if reply.photo:
             resp = self._client.post(
                 f"{self._base_url}/sendPhoto",
                 data={"chat_id": chat_id, "caption": reply.text},
                 files={"photo": ("vigilo.jpg", reply.photo, "image/jpeg")},
             )
         else:
             resp = self._client.post(f"{self._base_url}/sendMessage", json={"chat_id": chat_id, "text": reply.text})
         resp.raise_for_status()
     except httpx.HTTPError as exc:
         logger.error("failed to send Telegram reply: %s", self._describe_error(exc))

 def _process_message(self, message: dict[str, Any], chat_id: str) -> bool:
     text = message.get("text")
     if not isinstance(text, str) or self._on_command is None:
         return False
     reply = self._on_command(text)
     self._send_reply(chat_id, reply)
     return True

 def notify_incident(
     self,
     incident: Incident,
     snapshot: bytes | None = None,
     *,
     escalated: bool = False,
 ) -> None:
     target_chat = (
         self._escalation_chat_id
         if (escalated and self._escalation_chat_id)
         else self._chat_id
     )
     caption = format_incident_message(incident, tz_name=self._tz_name, escalated=escalated)
     keyboard = build_inline_keyboard(incident.id, self._snooze_seconds)

     try:
         if snapshot:
             resp = self._client.post(
                 f"{self._base_url}/sendPhoto",
                 data={
                     "chat_id": target_chat,
                     "caption": caption,
                     "reply_markup": json.dumps(keyboard, ensure_ascii=False),
                 },
                 files={"photo": (f"incident_{incident.id}.jpg", snapshot, "image/jpeg")},
             )
         else:
             resp = self._client.post(
                 f"{self._base_url}/sendMessage",
                 json={
                     "chat_id": target_chat,
                     "text": caption,
                     "reply_markup": keyboard,
                 },
             )
         resp.raise_for_status()
         logger.info("Telegram notification sent for incident %s (escalated=%s)", incident.id, escalated)
     except httpx.HTTPError as exc:
         logger.error(
             "failed to send Telegram notification for incident %s: %s", incident.id, self._describe_error(exc)
         )

 def process_update(self, update: dict[str, Any]) -> bool:
     """Handle one Telegram update: a pressed button (callback_query) or a command message."""
     kind = "message" if isinstance(update.get("message"), dict) else "callback_query"
     if not isinstance(update.get(kind), dict):
         return False

     chat_id = _chat_id_of(update)
     if chat_id is None or chat_id not in self._allowed_chats:
         # The text is not logged: it may be anything a stranger typed.
         logger.warning("Telegram %s from unauthorized chat %s ignored", kind, chat_id or "unknown")
         return False

     if kind == "message":
         return self._process_message(update["message"], chat_id)

     callback = update["callback_query"]

     callback_id = str(callback.get("id", ""))
     raw_data = str(callback.get("data", ""))
     parts = raw_data.split(":", 1)
     if len(parts) != 2:
         return False

     action, raw_id = parts
     if action not in _ACTION_CONFIRMATIONS_RO:
         return False
     try:
         incident_id = int(raw_id)
     except ValueError:
         return False

     if self._on_action is not None:
         self._on_action(action, incident_id)

     if callback_id:
         try:
             resp = self._client.post(
                 f"{self._base_url}/answerCallbackQuery",
                 json={
                     "callback_query_id": callback_id,
                     "text": _ACTION_CONFIRMATIONS_RO[action].format(
                         snooze=format_duration_ro(self._snooze_seconds)
                     ),
                 },
             )
             resp.raise_for_status()
         except httpx.HTTPError as exc:
             logger.error("failed to answer Telegram callback query: %s", self._describe_error(exc))

     return True

 def poll_once(self) -> int:
     """Fetch and process pending callback updates once. Returns count of handled callbacks."""
     resp = self._client.get(
         f"{self._base_url}/getUpdates",
         params={
             "offset": self._offset,
             "timeout": self._poll_timeout,
             "allowed_updates": json.dumps(["callback_query", "message"]),
         },
     )
     resp.raise_for_status()
     payload = resp.json()
     updates = payload.get("result", []) if isinstance(payload, dict) else []

     handled = 0
     for item in updates:
         if not isinstance(item, dict):
             continue
         update_id = item.get("update_id")
         if isinstance(update_id, int) and update_id >= self._offset:
             self._offset = update_id + 1
         if self.process_update(item):
             handled += 1
     return handled

 def _poll_loop(self) -> None:
     last_error: str | None = None
     while not self._stop_event.is_set():
         try:
             if not self._commands_registered and self._on_command is not None:
                 # Done here, not in start(), so a slow network never delays the backend start.
                 self.register_commands()
             self.poll_once()
             last_error = None
         except httpx.HTTPError as exc:
             error = self._describe_error(exc)
             if error != last_error:
                 logger.error("Telegram polling error, buttons will not work: %s", error)
             last_error = error
             self._stop_event.wait(self._retry_seconds)
         except Exception:
             logger.exception("Telegram update could not be processed")
             self._stop_event.wait(self._retry_seconds)

 def start(self) -> None:
     if self._poll_thread is not None and self._poll_thread.is_alive():
         return
     self._stop_event.clear()
     self._poll_thread = threading.Thread(target=self._poll_loop, name="telegram-poller", daemon=True)
     self._poll_thread.start()

 def stop(self) -> None:
     self._stop_event.set()
     if self._poll_thread is not None:
         self._poll_thread.join(timeout=2.0)
         self._poll_thread = None
     if self._owns_client:
         self._client.close()


def create_notifier(
 token: str | None = None,
 chat_id: str | None = None,
 escalation_chat_id: str | None = None,
 on_action: Callable[[str, int], Any] | None = None,
 snooze_seconds: float = DEFAULT_SNOOZE_SECONDS,
) -> Notifier:
 """Create TelegramNotifier when credentials exist, otherwise ConsoleNotifier."""
 resolved_token = token if token is not None else os.environ.get("TELEGRAM_BOT_TOKEN", "")
 resolved_chat = chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")
 resolved_esc = (
     escalation_chat_id
     if escalation_chat_id is not None
     else os.environ.get("TELEGRAM_ESCALATION_CHAT_ID", "")
 )

 if not resolved_token.strip() or not resolved_chat.strip():
     logger.warning("notifications: console only, TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is empty")
     return ConsoleNotifier()

 logger.info("notifications: Telegram (escalation contact: %s)", "yes" if resolved_esc.strip() else "no")

 return TelegramNotifier(
     token=resolved_token,
     chat_id=resolved_chat,
     escalation_chat_id=resolved_esc or None,
     on_action=on_action,
     snooze_seconds=snooze_seconds,
 )


def attach_incident_notifier(
 bus: EventBus,
 notifier: Notifier,
 snapshots: SnapshotStore | None = None,
 repo: IncidentRepository | None = None,
 *,
 async_delivery: bool = True,
) -> Unsubscribe:
 """Subscribe `notifier` to `incident_opened` and `incident_escalated` events."""
 work_queue: queue.Queue[tuple[Incident, bool] | None] = queue.Queue()
 worker: threading.Thread | None = None

 def _deliver(incident: Incident, escalated: bool) -> None:
     snap_bytes: bytes | None = None
     if snapshots is not None and repo is not None:
         snap_path = repo.get_snapshot_path(incident.id)
         if snap_path:
             snap_bytes = snapshots.read(snap_path)
     notifier.notify_incident(incident, snapshot=snap_bytes, escalated=escalated)

 if async_delivery:
     def _worker_loop() -> None:
         while True:
             item = work_queue.get()
             if item is None:
                 work_queue.task_done()
                 break
             inc, esc = item
             try:
                 _deliver(inc, esc)
             except Exception:
                 logger.exception("notification worker failed")
             finally:
                 work_queue.task_done()

     worker = threading.Thread(target=_worker_loop, name="notifier-worker", daemon=True)
     worker.start()

 def _on_event(message: Any) -> None:
     if not isinstance(message, dict):
         return
     event_type = message.get("type")
     incident = message.get("incident")
     if not isinstance(incident, Incident):
         return
     if event_type == "incident_opened":
         if async_delivery:
             work_queue.put((incident, False))
         else:
             _deliver(incident, False)
     elif event_type == "incident_escalated":
         if async_delivery:
             work_queue.put((incident, True))
         else:
             _deliver(incident, True)

 unsub = bus.subscribe(INCIDENTS_TOPIC, _on_event)

 def stop_all() -> None:
     unsub()
     if worker is not None:
         work_queue.put(None)
         worker.join(timeout=2.0)

 return stop_all
