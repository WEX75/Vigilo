"""FastAPI application: REST API, MJPEG /api/video_feed, /ws/events, and background pipeline."""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError

from .analyzers import Analyzer, NullAnalyzer, create_analyzer_from_env
from .clock import Clock, SystemClock
from .database import (
 Database,
 IncidentRepository,
 RuleRepository,
 SettingsRepository,
 UnknownZoneError,
 ZoneRepository,
)
from .describe import Describer, attach_incident_describer, create_describer_from_env
from .durations import seconds_from_env
from .events import EventBus, InProcessEventBus
from .incidents import (
 DEFAULT_COOLDOWN_SECONDS,
 DEFAULT_ESCALATION_SECONDS,
 DEFAULT_SNOOZE_SECONDS,
 INCIDENTS_TOPIC,
 IncidentManager,
)
from .notify import Notifier, TelegramNotifier, attach_incident_notifier, create_notifier
from .origins import OriginGuard, allowed_hosts_from_env, allowed_origins_from_env
from .schedule import ArmingController
from .schemas import (
 ArmingConfig,
 ArmingMode,
 ArmingState,
 Incident,
 Rule,
 RuleIn,
 RuleType,
 Severity,
 SourceConfig,
 Track,
 Zone,
 ZoneIn,
)
from .security import DEFAULT_CAMERA_OFFLINE_SECONDS, SecurityEngine
from .snapshots import SnapshotStore
from .telegram_commands import CommandRouter, SystemStatus
from .tracker import FRAME_HEIGHT, FRAME_WIDTH, PersonTracker, Tracker, annotate_frame, encode_jpeg, letterbox_640x480
from .video import VideoSource, create_video_source, mask_credentials, source_config_from_env

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = "vigilo.db"
FPS_WINDOW_SECONDS = 2.0


def _configure_logging() -> None:
 """Show the app's INFO messages: uvicorn configures only its own loggers.

 The root logger is left alone on purpose. At INFO, httpx logs every URL, and the
 Telegram ones contain the bot token.
 """
 app_logger = logging.getLogger(__package__)
 if not app_logger.handlers:
     handler = logging.StreamHandler()
     handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
     app_logger.addHandler(handler)
     app_logger.setLevel(logging.INFO)


class RulePatch(BaseModel):
 """Partial update of a rule."""

 zone_id: str | None = None
 type: RuleType | None = None
 seconds: float | None = None
 min_people: int | None = None
 entries: int | None = None
 window_seconds: float | None = None
 severity: Severity | None = None
 enabled: bool | None = None


@dataclass
class RuntimeStats:
 fps: float = 0.0
 infer_ms: float = 0.0
 pose_ms: float = 0.0
 people: int = 0
 latest_jpeg: bytes | None = None
 frame_age_ms: float | None = None  # None until the current source has delivered a frame


class PipelineRunner:
 """Runs video capture -> person tracking -> security rules -> incident handling in a background thread."""

 def __init__(
     self,
     *,
     db: Database,
     zones: ZoneRepository,
     rules: RuleRepository,
     settings: SettingsRepository,
     incidents_repo: IncidentRepository,
     arming: ArmingController,
     engine: SecurityEngine,
     incidents: IncidentManager,
     snapshots: SnapshotStore,
     bus: EventBus,
     clock: Clock,
     source: VideoSource | None = None,
     tracker: Tracker | None = None,
     source_factory: Callable[[SourceConfig], VideoSource] = create_video_source,
     tracker_factory: Callable[[], Tracker] = PersonTracker,
     analyzer: Analyzer | None = None,
     poll_interval: float = 0.03,
 ) -> None:
     self.db = db
     self.zones = zones
     self.rules = rules
     self.settings = settings
     self.incidents_repo = incidents_repo
     self.arming = arming
     self.engine = engine
     self.incidents = incidents
     self.snapshots = snapshots
     self.bus = bus
     self.clock = clock

     self._source_factory = source_factory
     self._tracker_factory = tracker_factory
     self._analyzer: Analyzer = analyzer if analyzer is not None else NullAnalyzer()
     self._poll_interval = poll_interval

     self._lock = threading.RLock()
     self._source: VideoSource | None = source
     self._tracker: Tracker | None = tracker
     self._stats = RuntimeStats()
     self._frame_times: deque[float] = deque()
     self._last_frame_at: float | None = None  # capture time of the last frame read from the source
     self._last_cleanup_at: float | None = None

     self._stop_event = threading.Event()
     self._thread: threading.Thread | None = None

 @property
 def tracker_name(self) -> str:
     with self._lock:
         if self._tracker is not None:
             return self._tracker.name
     return "yolo11n-bytetrack"

 @property
 def analyzer_name(self) -> str:
     return self._analyzer.name

 def get_source_config(self) -> SourceConfig | None:
     """Current source for API responses, with camera credentials masked."""
     saved = self.settings.get_source()
     if saved is not None:
         return SourceConfig(kind=saved.kind, uri=mask_credentials(saved.uri))
     with self._lock:
         if self._source is not None and self._source.kind in ("rtsp", "file", "device"):
             return SourceConfig(kind=self._source.kind, uri=mask_credentials(self._source.uri))  # type: ignore[arg-type]
     return None

 def set_source(self, config: SourceConfig) -> SourceConfig:
     with self._lock:
         current = self._source
         reopening = current is not None and (current.kind, current.uri) == (config.kind, config.uri)
         if reopening:
             self._source = None
     if current is not None and reopening:
         # A webcam can be opened only once, so the running one is released first.
         current.close()

     new_source = self._source_factory(config)
     with self._lock:
         old_source = self._source
         self._source = new_source
         self._last_frame_at = None
     if old_source is not None:
         old_source.close()
     self.settings.set_source(config)
     return config

 def reload_engine(self) -> None:
     self.engine.configure(self.zones.list_all(), self.rules.list_all())

 def _drop_old_frame_times(self) -> None:
     now = self.clock.now()
     while self._frame_times and now - self._frame_times[0] >= FPS_WINDOW_SECONDS:
         self._frame_times.popleft()

 def get_stats(self) -> RuntimeStats:
     with self._lock:
         # Dropped on read too, so fps falls to 0 when frames stop coming.
         self._drop_old_frame_times()
         return RuntimeStats(
             fps=round(len(self._frame_times) / FPS_WINDOW_SECONDS, 1),
             infer_ms=self._stats.infer_ms,
             pose_ms=self._stats.pose_ms,
             people=self._stats.people,
             latest_jpeg=self._stats.latest_jpeg,
             frame_age_ms=self._frame_age_ms(),
         )

 def _frame_age_ms(self) -> float | None:
     # A source with its own reader thread (RtspSource) knows when its newest frame arrived, even if
     # the pipeline has not taken it yet; for the others it is when the pipeline read the frame.
     captured = getattr(self._source, "last_frame_at", None)
     if captured is None:
         captured = self._last_frame_at
     if captured is None:
         return None
     return round(max(0.0, self.clock.now() - captured) * 1000.0, 1)

 def _ensure_tracker(self) -> Tracker:
     with self._lock:
         if self._tracker is None:
             self._tracker = self._tracker_factory()
         return self._tracker

 def step_once(self) -> bool:
     """Process a single frame if a source is active. Returns True if a frame was processed."""
     now = self.clock.now()
     armed = self.arming.is_armed(now)

     if self._last_cleanup_at is None or now - self._last_cleanup_at >= 3600.0:
         self.snapshots.cleanup(now)
         self._last_cleanup_at = now

     with self._lock:
         source = self._source

     if source is None:
         self.incidents.check_escalations(now)
         return False

     frame = source.read()
     if frame is not None:
         with self._lock:
             if self._source is source:
                 self._last_frame_at = getattr(source, "last_frame_at", None) or self.clock.now()
     if frame is None:
         offline_hit = self.engine.check_camera_offline(now, armed=armed)
         if offline_hit is not None:
             self.incidents.handle_hit(offline_hit, now, frame=None)
         self.incidents.check_escalations(now)
         return False

     tracker = self._ensure_tracker()
     boxed = letterbox_640x480(frame)
     infer_start = time.perf_counter()
     tracks = tracker.track(boxed)
     infer_ms = (time.perf_counter() - infer_start) * 1000.0
     tracks, pose_ms = self._analyze_poses(boxed, tracks, armed)
     annotated = annotate_frame(boxed, tracks)
     jpeg = encode_jpeg(annotated)

     people_count = sum(1 for t in tracks if t.label.strip().lower() == "person")
     with self._lock:
         self._frame_times.append(self.clock.now())
         self._drop_old_frame_times()
         self._stats.infer_ms = _smooth(self._stats.infer_ms, infer_ms)
         if pose_ms is not None:
             self._stats.pose_ms = _smooth(self._stats.pose_ms, pose_ms)
         self._stats.people = people_count
         self._stats.latest_jpeg = jpeg

     hits = self.engine.update(tracks, now, armed=armed)
     for hit in hits:
         self.incidents.handle_hit(hit, now, frame=jpeg)

     self.incidents.check_escalations(now)
     return True

 def _analyze_poses(self, frame: np.ndarray, tracks: list[Track], armed: bool) -> tuple[list[Track], float | None]:
     """Keypoints for the people in forbidden zones with pose rules, while armed; nobody else."""
     candidates = self.engine.pose_candidates(tracks, armed=armed)
     if not candidates:
         return tracks, None
     start = time.perf_counter()
     keypoints = self._analyzer.analyze(frame, candidates)
     pose_ms = (time.perf_counter() - start) * 1000.0
     by_track = {id(t): kp for t, kp in zip(candidates, keypoints)}
     analyzed = [t.model_copy(update={"keypoints": by_track[id(t)]}) if id(t) in by_track else t for t in tracks]
     return analyzed, pose_ms

 def _run_loop(self) -> None:
     while not self._stop_event.is_set():
         try:
             processed = self.step_once()
         except Exception:
             logger.exception("pipeline step failed")
             processed = False
         wait_time = 0.005 if processed else self._poll_interval
         self._stop_event.wait(wait_time)

 def start(self) -> None:
     if self._thread is not None and self._thread.is_alive():
         return
     self._stop_event.clear()
     self._thread = threading.Thread(target=self._run_loop, name="vigilo-pipeline", daemon=True)
     self._thread.start()

 def stop(self) -> None:
     self._stop_event.set()
     if self._thread is not None:
         self._thread.join(timeout=2.0)
         self._thread = None
     with self._lock:
         if self._source is not None:
             self._source.close()
             self._source = None


class PipelineControl:
 """SystemControl for the Telegram commands, on top of the running pipeline (Adapter)."""

 def __init__(self, pipeline: PipelineRunner) -> None:
     self._p = pipeline

 def set_arming_mode(self, mode: ArmingMode) -> ArmingState:
     return set_arming_mode(self._p, mode)

 def status(self) -> SystemStatus:
     stats = self._p.get_stats()
     open_incidents = sum(1 for i in self._p.incidents_repo.recent(500) if i.status in ("open", "escalated"))
     return SystemStatus(
         arming=self._p.arming.state(self._p.clock.now()),
         fps=stats.fps,
         people=stats.people,
         open_incidents=open_incidents,
     )

 def current_frame(self) -> bytes | None:
     stats = self._p.get_stats()
     # A frame older than the fps window means the camera stopped: no stale photo.
     return stats.latest_jpeg if stats.fps > 0 else None


def set_arming_mode(p: PipelineRunner, mode: ArmingMode) -> ArmingState:
 """Change only the arming mode (Telegram /arm, /disarm, /schedule, "Sunt eu"), keep the schedule."""
 cfg = p.arming.configure(p.arming.get_config().model_copy(update={"mode": mode}))
 p.settings.set_arming(cfg)
 logger.info("arming mode set to %s", mode)
 return p.arming.state(p.clock.now())


def _smooth(previous: float, sample: float) -> float:
 """Exponential moving average for the timings shown in /api/health."""
 return round(sample if previous == 0.0 else 0.8 * previous + 0.2 * sample, 1)


def _pipeline(request: Request) -> PipelineRunner:
 return request.app.state.pipeline


def _placeholder_jpeg() -> bytes:
 blank = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
 return encode_jpeg(blank)


def create_app(
 *,
 source: VideoSource | None = None,
 tracker: Tracker | None = None,
 db_path: str | Path | None = None,
 clock: Clock | None = None,
 notifier: Notifier | None = None,
 snapshot_dir: str | Path | None = None,
 retention_days: float | None = None,
 source_factory: Callable[[SourceConfig], VideoSource] = create_video_source,
 tracker_factory: Callable[[], Tracker] = PersonTracker,
 analyzer: Analyzer | None = None,
 analyzer_factory: Callable[[], Analyzer] = create_analyzer_from_env,
 describer: Describer | None = None,
 auto_start: bool = True,
) -> FastAPI:
 @asynccontextmanager
 async def lifespan(app: FastAPI) -> AsyncIterator[None]:
     _configure_logging()
     cooldown_seconds = seconds_from_env("VIGILO_COOLDOWN_SECONDS", DEFAULT_COOLDOWN_SECONDS)
     snooze_seconds = seconds_from_env("VIGILO_SNOOZE_SECONDS", DEFAULT_SNOOZE_SECONDS)
     escalation_seconds = seconds_from_env("VIGILO_ESCALATION_SECONDS", DEFAULT_ESCALATION_SECONDS)
     offline_seconds = seconds_from_env("VIGILO_CAMERA_OFFLINE_SECONDS", DEFAULT_CAMERA_OFFLINE_SECONDS)
     logger.info(
         "durations: cooldown %gs, snooze %gs, escalation %gs, camera offline %gs",
         cooldown_seconds,
         snooze_seconds,
         escalation_seconds,
         offline_seconds,
     )
     resolved_clock = clock or SystemClock()
     db = Database(db_path or os.environ.get("DATABASE_PATH", DEFAULT_DB_PATH))
     zones = ZoneRepository(db)
     rules = RuleRepository(db)
     settings = SettingsRepository(db)
     incidents_repo = IncidentRepository(db)

     arming = ArmingController(settings.get_arming())
     engine = SecurityEngine(zones.list_all(), rules.list_all(), offline_seconds=offline_seconds)
     bus = InProcessEventBus()
     snapshots = SnapshotStore(directory=snapshot_dir, retention_days=retention_days)
     incidents_mgr = IncidentManager(
         incidents_repo,
         bus=bus,
         snapshots=snapshots,
         cooldown_seconds=cooldown_seconds,
         snooze_seconds=snooze_seconds,
         escalation_seconds=escalation_seconds,
     )

     active_source = source
     if active_source is None:
         try:
             active_source = source_factory(settings.get_source() or source_config_from_env())
         except Exception:
             # The URI may hold camera credentials, so it is not logged.
             logger.exception("failed to open the initial video source")

     def handle_telegram_action(action: str, incident_id: int) -> None:
         now = resolved_clock.now()
         if action == "ack":
             incidents_mgr.acknowledge(incident_id, now)
         elif action == "false_alarm":
             incidents_mgr.mark_false_alarm(incident_id, now)
         elif action == "snooze":
             incidents_mgr.snooze(incident_id, now)
         elif action == "disarm":
             # "Sunt eu / Dezarmează": the owner is there, so this alert was not a break-in.
             incidents_mgr.mark_false_alarm(incident_id, now)
             set_arming_mode(app.state.pipeline, "disarmed")

     active_notifier = notifier if notifier is not None else create_notifier(
         on_action=handle_telegram_action, snooze_seconds=snooze_seconds
     )
     if isinstance(active_notifier, TelegramNotifier):
         active_notifier.set_action_handler(handle_telegram_action)

     detach_notifier = attach_incident_notifier(
         bus,
         active_notifier,
         snapshots=snapshots,
         repo=incidents_repo,
         async_delivery=(notifier is None),
     )

     # Optional (VIGILO_DESCRIBE=1): a local vision model describes each new incident's photo.
     active_describer = describer if describer is not None else create_describer_from_env()
     detach_describer = (
         attach_incident_describer(
             bus, active_describer, incidents_repo, snapshots, async_delivery=(describer is None)
         )
         if active_describer is not None
         else (lambda: None)
     )

     pipeline = PipelineRunner(
         db=db,
         zones=zones,
         rules=rules,
         settings=settings,
         incidents_repo=incidents_repo,
         arming=arming,
         engine=engine,
         incidents=incidents_mgr,
         snapshots=snapshots,
         bus=bus,
         clock=resolved_clock,
         source=active_source,
         tracker=tracker,
         source_factory=source_factory,
         tracker_factory=tracker_factory,
         # The pose model itself loads only when a person first stands in a zone with a pose rule.
         analyzer=analyzer if analyzer is not None else analyzer_factory(),
     )
     app.state.pipeline = pipeline
     if isinstance(active_notifier, TelegramNotifier):
         router = CommandRouter(PipelineControl(pipeline), now=resolved_clock.now)
         active_notifier.set_command_handler(router.handle)
     # Started after the pipeline exists: button presses and commands act on it.
     active_notifier.start()
     if auto_start:
         pipeline.start()

     try:
         yield
     finally:
         pipeline.stop()
         detach_describer()
         detach_notifier()
         active_notifier.stop()
         db.close()

 app = FastAPI(title="Vigilo", lifespan=lifespan)
 origins = allowed_origins_from_env()
 app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])
 app.add_middleware(OriginGuard, allowed=origins)
 app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts_from_env(), www_redirect=False)

 @app.get("/api/health")
 def health(request: Request) -> dict[str, Any]:
     p = _pipeline(request)
     stats = p.get_stats()
     src = p.get_source_config()
     return {
         "status": "ok",
         "source": src.model_dump() if src is not None else None,
         "detector": p.tracker_name,
         "fps": stats.fps,
         "infer_ms": stats.infer_ms,
         "analyzer": p.analyzer_name,
         "pose_ms": stats.pose_ms,
         "frame_age_ms": stats.frame_age_ms,
         "armed_now": p.arming.is_armed(p.clock.now()),
     }

 @app.get("/api/source")
 def get_source(request: Request) -> SourceConfig | None:
     return _pipeline(request).get_source_config()

 @app.put("/api/source")
 def put_source(body: SourceConfig, request: Request) -> SourceConfig:
     p = _pipeline(request)
     try:
         cfg = p.set_source(body)
     except ValueError as exc:
         raise HTTPException(422, str(exc)) from None
     p.start()
     return cfg

 @app.get("/api/video_feed")
 async def video_feed(request: Request, once: bool = Query(default=False)) -> StreamingResponse:
     p = _pipeline(request)
     fallback = _placeholder_jpeg()

     async def frame_stream() -> AsyncIterator[bytes]:
         while True:
             if await request.is_disconnected():
                 break
             jpeg = p.get_stats().latest_jpeg or fallback
             yield (
                 b"--frame\r\n"
                 b"Content-Type: image/jpeg\r\n"
                 + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                 + jpeg
                 + b"\r\n"
             )
             if once:
                 break
             await asyncio.sleep(0.05)

     return StreamingResponse(
         frame_stream(),
         media_type="multipart/x-mixed-replace; boundary=frame",
     )

 @app.get("/api/zones")
 def list_zones(request: Request) -> list[Zone]:
     return _pipeline(request).zones.list_all()

 @app.post("/api/zones", status_code=status.HTTP_201_CREATED)
 def create_zone(body: ZoneIn, request: Request) -> Zone:
     p = _pipeline(request)
     zone = p.zones.add(body)
     p.reload_engine()
     return zone

 @app.delete("/api/zones/{zone_id}", status_code=status.HTTP_204_NO_CONTENT)
 def delete_zone(zone_id: str, request: Request) -> Response:
     p = _pipeline(request)
     if not p.zones.delete(zone_id):
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"zone {zone_id} not found")
     p.reload_engine()
     return Response(status_code=status.HTTP_204_NO_CONTENT)

 @app.get("/api/rules")
 def list_rules(request: Request) -> list[Rule]:
     return _pipeline(request).rules.list_all()

 @app.post("/api/rules", status_code=status.HTTP_201_CREATED)
 def create_rule(body: RuleIn, request: Request) -> Rule:
     p = _pipeline(request)
     try:
         rule = p.rules.add(body)
     except UnknownZoneError:
         raise HTTPException(422, f"zone {body.zone_id} does not exist") from None
     p.reload_engine()
     return rule

 @app.patch("/api/rules/{rule_id}")
 def update_rule(rule_id: str, body: RulePatch, request: Request) -> Rule:
     p = _pipeline(request)
     try:
         rule = p.rules.update(rule_id, body.model_dump(exclude_unset=True))
     except UnknownZoneError as exc:
         raise HTTPException(422, f"zone {exc} does not exist") from None
     except ValidationError as exc:
         raise HTTPException(422, exc.errors(include_url=False, include_context=False)) from None
     if rule is None:
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"rule {rule_id} not found")
     p.reload_engine()
     return rule

 @app.delete("/api/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
 def delete_rule(rule_id: str, request: Request) -> Response:
     p = _pipeline(request)
     if not p.rules.delete(rule_id):
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"rule {rule_id} not found")
     p.reload_engine()
     return Response(status_code=status.HTTP_204_NO_CONTENT)

 @app.get("/api/arming")
 def get_arming(request: Request) -> ArmingState:
     p = _pipeline(request)
     return p.arming.state(p.clock.now())

 @app.put("/api/arming")
 def put_arming(body: ArmingConfig, request: Request) -> ArmingState:
     p = _pipeline(request)
     try:
         cfg = p.arming.configure(body)
     except ValueError as exc:
         raise HTTPException(422, str(exc)) from None
     p.settings.set_arming(cfg)
     return p.arming.state(p.clock.now())

 @app.get("/api/incidents")
 def list_incidents(request: Request, limit: int = Query(default=50, ge=1, le=500)) -> list[Incident]:
     return _pipeline(request).incidents_repo.recent(limit)

 @app.get("/api/incidents/{incident_id}/snapshot")
 def get_incident_snapshot(incident_id: int, request: Request) -> Response:
     p = _pipeline(request)
     snap_path = p.incidents_repo.get_snapshot_path(incident_id)
     if snap_path is None:
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"snapshot for incident {incident_id} not found")
     data = p.snapshots.read(snap_path)
     if data is None:
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"snapshot file missing for incident {incident_id}")
     return Response(content=data, media_type="image/jpeg")

 @app.post("/api/incidents/{incident_id}/ack")
 def ack_incident(incident_id: int, request: Request) -> Incident:
     p = _pipeline(request)
     updated = p.incidents.acknowledge(incident_id, p.clock.now())
     if updated is None:
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"incident {incident_id} not found")
     return updated

 @app.post("/api/incidents/{incident_id}/false_alarm")
 def false_alarm_incident(incident_id: int, request: Request) -> Incident:
     p = _pipeline(request)
     updated = p.incidents.mark_false_alarm(incident_id, p.clock.now())
     if updated is None:
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"incident {incident_id} not found")
     return updated

 @app.post("/api/incidents/{incident_id}/snooze")
 def snooze_incident(incident_id: int, request: Request) -> Incident:
     p = _pipeline(request)
     updated = p.incidents.snooze(incident_id, p.clock.now())
     if updated is None:
         raise HTTPException(status.HTTP_404_NOT_FOUND, f"incident {incident_id} not found")
     return updated

 @app.websocket("/ws/events")
 async def events_ws(websocket: WebSocket) -> None:
     p: PipelineRunner = websocket.app.state.pipeline
     await websocket.accept()
     outgoing: queue.Queue[dict[str, Any]] = queue.Queue()

     def on_incident(msg: Any) -> None:
         if isinstance(msg, dict) and isinstance(msg.get("incident"), Incident):
             outgoing.put(
                 {
                     "type": "incident",
                     "event": msg.get("type", "incident_updated"),
                     "incident": msg["incident"].model_dump(mode="json"),
                 }
             )

     unsub = p.bus.subscribe(INCIDENTS_TOPIC, on_incident)

     def status_payload() -> dict[str, Any]:
         stats = p.get_stats()
         return {
             "type": "status",
             "fps": stats.fps,
             "frame_age_ms": stats.frame_age_ms,
             "armed_now": p.arming.is_armed(p.clock.now()),
             # Lets the dashboard follow a mode changed from Telegram (/arm, /disarm, /schedule).
             "arming_mode": p.arming.get_config().mode,
             "people": stats.people,
             "snooze_seconds": p.incidents.snooze_seconds,
         }

     try:
         await websocket.send_json(status_payload())
         last_status = time.monotonic()
         while True:
             sent_any = False
             while True:
                 try:
                     item = outgoing.get_nowait()
                 except queue.Empty:
                     break
                 await websocket.send_json(item)
                 sent_any = True

             now_mono = time.monotonic()
             if now_mono - last_status >= 1.0:
                 await websocket.send_json(status_payload())
                 last_status = now_mono
                 sent_any = True

             if not sent_any:
                 await asyncio.sleep(0.05)
     except WebSocketDisconnect:
         pass
     finally:
         unsub()

 return app


app = create_app()
