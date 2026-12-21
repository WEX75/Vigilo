# CLAUDE.md — Vigilo (FIS team project)

Repository: https://github.com/WEX75/Vigilo

Context for every Claude Code session in this repository. Read it fully before changing anything. It replaces the previous Romanian version.

## 0. How to work with the user (read first)

- Always answer the user in Romanian (casual, direct). Code, identifiers, commit messages and code comments stay in English. User-facing UI text and Telegram messages are in Romanian.
- Be direct and honest. If something is a bad idea, say so and say why. No flattery.
- When you introduce a technical piece the user may not know (RTSP, ByteTrack, MJPEG, WebSocket, a pattern), explain it in plain words, in two or three sentences, before or while using it.
- When you finish a step, show the real git diff --stat, the real diff of the important files and the real test output. Never a summary in their place.
- Anything only the user can do (Telegram token, camera password, router settings, GitHub settings, sudo installs, pushing) goes in a separate list at the end titled "De făcut de tine".
- No emoji anywhere: code, UI, commits, docs, notifications, answers.
- Commits: small, imperative, English (security: add loiter debounce). Use the repository's configured git identity. Never add Co-Authored-By, Claude-Session, "Generated with Claude Code" or any other AI attribution line to commits or pull requests.
- Do not push unless the user asks. Work on a branch, never commit code directly to main.
- If anything in this file contradicts the code, stop and ask instead of guessing.

## 1. The product

Vigilo: when the alarm is silent, the camera is not asleep.

Small shops have alarms that sometimes fail: they break, get switched off or get cut. Vigilo connects to the cameras a shop already has and watches behavior around the door and inside the shop at night. When it sees something suspicious it sends the owner a phone alert with a photo. The owner decides whether to call 112. The system never calls the police by itself.

Suspicious means signals, never identity:

- one person stays too long in the red (forbidden) zone at the door or window (loitering);
- a group of people stays in the red zone;
- repeated entries into the red zone within a short window (someone keeps coming back to the door);
- anyone inside the shop while the system is armed (intrusion);
- the camera stops sending frames while armed (power or internet cut).

Primary customer: owner of a small shop (1 to 5 locations) who is not there at night and already has cameras (usually a Hikvision or Dahua DVR with RTSP). Malls and guard dispatch centers are a later extension, not scope.

Difference from the built-in intrusion detection of Hikvision/Dahua cameras: behavior over time instead of a single event, few and tunable false alarms, escalation when the owner does not answer, a "camera offline" alert, works with any RTSP camera, Romanian and Telegram.

This is a Fundamentele Ingineriei Software (FIS) course project at FMI, University of Bucharest. It is graded on software engineering: requirements, architecture, design patterns, tests, CI, ADRs. Person detection is taken off the shelf (YOLO); the effort goes into the behavior engine, the alert flow and code quality.

## 2. Decisions already made (do not reopen them without the team)

- No face recognition, no identification of people. Facial data is biometric data (GDPR art. 9) and shop cameras film employees and passers-by. It also fails in winter (hoods, scarves). To avoid alerts when the owner arrives: arming schedule plus a "Sunt eu / Dezarmează" button in the app and in the notification.
- No "masked person" alarm signal. In winter it fires constantly.
- No automatic call to 112. A human decides.
- No in-hours theft detection, weapons or objects. Different product.
- Deployment (ADR-004): Vigilo runs headless on an always-on box in the shop, a small x86 mini PC (such as an Intel N100) or the shop's existing PC, with docker compose and restart: unless-stopped, connected to the cameras over the local network. The laptop is only for setup and for the demo: the dashboard is used to draw zones and rules, after that alerts go to Telegram and the browser sound is a local siren. Not on the camera itself, not in the cloud, not on a Raspberry Pi. Sold and installed by CCTV installers as box plus monthly subscription.
- No YOLO-World / open vocabulary. yolo11n.pt with the person class is enough and faster.

## 3. Repository state (main, 7 December 2026, after PR #3 and the docs/readme-and-deploy branch)

| Area | State |
| --- | --- |
| backend/ | Done by Andrei (PR #1, 28 Nov). FastAPI, sqlite3 repositories, security engine, incidents, snapshots, Telegram notifier, video sources, person tracker, MJPEG feed, WebSocket. 15 modules, about 4,600 lines with tests. Extended in PR #2 and PR #3 (webcam as default source, real fps, CORS and host allowlists, durations from .env, cooldown per rule type). pytest -m "not model": 120 passed, 1 deselected (the deselected one loads the real model; with it, 121 passed). |
| backend/app/ | main.py (create_app + lifespan, routes), schemas.py, video.py (RtspSource, FileSource, DeviceSource, FakeSource), tracker.py (yolo11n + ByteTrack, lazy import), zones.py, schedule.py, security.py, incidents.py, snapshots.py, notify.py, events.py, database.py, origins.py, durations.py, clock.py. |
| docs/ | ADR-001, ADR-002 (Konva + Zustand), ADR-003 (security pivot, server-side video, sqlite3, Telegram), ADR-004 (deployment on a box in the shop). ADR-001 is in English and describes the old browser-webcam design, replaced by ADR-003; the others are in Romanian, and new ones should be too. Next one is ADR-005. docs/images/ has the README screenshot. |
| frontend/ | React 18 + Vite + Tailwind (dark) + Konva + Zustand, by Carol. Looks good, keep it. Connected to the backend: api.js (REST), events.js (WebSocket with reconnect), store.js (Zustand), mapping.js (pure conversions: 640x480 stage pixels to normalized rect, tip to kind, rule form to API body), soundSetting.js (sound on/off, kept in localStorage, default on), tested with npm test (node --test, no extra dependency): 14 passed. Panels: viewport and zones, source, arming, rules, incidents (with the sound switch, the sound test button and a note saying why no alert can fire). The dev server listens only on 127.0.0.1. |
| .env.example | TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_ESCALATION_CHAT_ID, VIGILO_CONF, VIGILO_SOURCE_KIND, VIGILO_SOURCE_URI, SNAPSHOT_RETENTION_DAYS, VIGILO_CORS_ORIGINS, VIGILO_ALLOWED_HOSTS, and the four alert durations from section 6. The real file is .env in the repository root, never in backend/ or frontend/. .env is in .gitignore. |
| docker-compose.yml | backend on 8000 (with env_file: .env, a model cache volume and a /data volume with the SQLite database and the snapshots, separate from a native run), frontend on 5173 (nginx with the built page, no hot reload), both published only on 127.0.0.1 because the API has no authentication. The webcam mapping /dev/video0:/dev/video0 is a commented example for Linux. |
| .github/workflows/ci.yml | Runs pytest -m "not model" -v, npm test and npm run build, on pushes to main and feature/** and on pull requests to main. |
| .claude/settings.json | Already added. Turns off AI attribution in commits and pull requests. |
| README.md | Rewritten for Vigilo: how it works, deployment, running, configuration, Telegram, camera, tests, measured speed, privacy. |
| eval/ | Does not exist yet. |
| Branches | On the remote: main, plus feature/integration (PR #2) and feature/frontend-wiring (PR #3), both merged and safe to delete. |

## 4. Architecture (as built)

```text
RTSP camera / video file / local webcam
        |
   VideoSource (Strategy: RtspSource | FileSource | DeviceSource | FakeSource), background thread
        |  frames
   PersonTracker (yolo11n + ByteTrack) -----> MJPEG /api/video_feed (640x480, boxes + IDs)
        |  list[Track]
   zones.assign  ->  SecurityEngine (rules + arming + debounce, injected Clock)
        |  RuleHit
   IncidentManager (aggregation, cooldown, snooze, escalation, snapshot)
        |  Incident
   EventBus (Observer)
     |-> IncidentRepository (SQLite) + SnapshotStore (JPEG files, retention)
     |-> Notifier (Strategy: TelegramNotifier | ConsoleNotifier | FakeNotifier)
     |-> WebSocket /ws/events -> frontend
```

Architecture rules:

- SecurityEngine and IncidentManager never import OpenCV, Ultralytics or httpx. They get tracks and timestamps, so they are tested without a model or network.
- Time comes only from the injected Clock.
- Ultralytics is imported lazily inside PersonTracker, so tests start fast.
- The video pipeline runs in a background thread; the API never blocks on inference.
- Zone coordinates are normalized 0..1 in the backend (rect = [x, y, w, h]). The frontend converts from its 640x480 stage pixels.
- The MJPEG frame is exactly 640x480 (letterboxed), so Konva rectangles land exactly on the image. The viewport must use object-contain.
- Notifications never block the pipeline.

## 5. API contract (implemented in backend/app/main.py)

REST, all under /api:

| Method | Route | Purpose |
| --- | --- | --- |
| GET | /api/health | {"status", "source", "detector", "fps", "infer_ms", "frame_age_ms", "armed_now"}; fps is the number of frames processed per second, averaged over the last 2 seconds; frame_age_ms is the time since the newest frame arrived from the source (for RTSP, when the background reader got it from the camera), null until the current source has delivered a frame |
| GET / PUT | /api/source | {"kind": "rtsp" \| "file" \| "device", "uri": "..."}; saved in the DB and reopened on restart; GET masks user:password@ in the uri |
| GET | /api/video_feed | MJPEG multipart/x-mixed-replace, 640x480 |
| GET / POST | /api/zones | {"name", "kind": "normal" \| "forbidden", "rect": [x, y, w, h]} normalized |
| DELETE | /api/zones/{id} | delete a zone and its rules |
| GET / POST | /api/rules | {"zone_id", "type": "loiter" \| "group" \| "repeated_entries" \| "intrusion", "seconds", "min_people", "entries", "window_seconds", "severity", "enabled"} |
| PATCH / DELETE | /api/rules/{id} | partial update / delete |
| GET / PUT | /api/arming | {"mode": "schedule" \| "armed" \| "disarmed", "schedule": {"start": "22:00", "end": "07:00"}}, GET also returns armed_now |
| GET | /api/incidents?limit=50 | newest first |
| GET | /api/incidents/{id}/snapshot | incident JPEG |
| POST | /api/incidents/{id}/ack, /false_alarm, /snooze | actions from the UI and from Telegram |

WebSocket /ws/events: server to client JSON, {"type": "incident", "incident": {...}} and {"type": "status", "fps", "frame_age_ms", "armed_now", "people", "snooze_seconds"}.

Browser requests (REST and WebSocket) are accepted only from VIGILO_CORS_ORIGINS, by default the frontend on port 5173; a foreign Origin gets 403. This includes "Try it out" for POST and PUT in /docs, unless http://localhost:8000 is added to the list. The Host header must be in VIGILO_ALLOWED_HOSTS (default localhost and 127.0.0.1, against DNS rebinding), otherwise the answer is 400.

Before changing the contract, read backend/app/main.py and schemas.py; they are the source of truth. Do not break existing tests.

## 6. Security rules (implemented in security.py and incidents.py)

Evaluated only while armed.

- loiter: the same track stays in a forbidden zone for at least seconds (default 60, demo 15).
- group: at least min_people distinct tracks in the zone at once for at least seconds (default 3 people, 10 s).
- repeated_entries: at least entries entries into the zone within window_seconds (default 3 in 600 s). Counts entries, not IDs, because ByteTrack gives a new ID to someone who leaves the frame and comes back. Only outside-to-inside transitions while armed count: people already inside when the system becomes armed, or whose ID changes inside the zone, are not entries.
- intrusion: anyone in the zone for at least seconds (default 2). Meant for indoor zones.
- camera_offline: no frame for at least 30 s while armed.

Shared behavior: 1 s debounce, aggregation of rules into one open incident per zone, 5 min cooldown after an incident is acknowledged or marked as a false alarm (only for the same rule types in that zone, so a group still alerts after a loiter), 1 h snooze (the whole zone), escalation to the second contact after 3 min without acknowledgement, one bus event per transition and never one per frame. The durations come from .env: VIGILO_COOLDOWN_SECONDS, VIGILO_SNOOZE_SECONDS, VIGILO_ESCALATION_SECONDS, VIGILO_CAMERA_OFFLINE_SECONDS; the backend prints them at start.

## 7. The camera: HomeGuard HGWOB-256

What is known (shop listing): 2K outdoor Wi-Fi camera, 2.4 GHz Wi-Fi and one RJ-45 Ethernet port, power 5 V 1 A, H.265/H.264, microSD, phone app "Homeguardlive". It is a network (IP) camera, not a USB webcam: its cable is power only, video cannot come through USB.

Status: postponed. Until we come back to it, the source is the laptop's built-in webcam (`{"kind": "device", "uri": "0"}`), with the backend running natively on Ubuntu, not in Docker.

What we found by testing it:

- Port 554 is open.
- The paths `/live/ch0` and `/live/ch1` answer 401 to DESCRIBE, so RTSP exists and asks for credentials.
- The credentials come from "Local account" in the phone app. The username is not admin.
- The camera never answers OPTIONS, the first request an RTSP client sends, so ffmpeg and OpenCV hang while connecting.

Possible later fix: a small local RTSP proxy that answers OPTIONS itself and forwards everything else to the camera.

Original plan, on hold (probing with cv2.VideoCapture hangs on this camera because of OPTIONS):

1. Put the camera and the laptop on the same network. Find the camera IP (router's DHCP client list, or the device info screen in the app).
2. Write backend/scripts/probe_camera.py (no new dependencies): given an IP and optional user/password, check which TCP ports are open among 554, 8554, 80, 8080, 8081, 8000, 34567, then try a list of candidate RTSP URLs with cv2.VideoCapture (FFmpeg backend), e.g. `rtsp://user:pass@IP:554/live/ch0`, `/live/ch1`, `/11`, `/12`, `/stream1`, `/stream2`, `/onvif1`, `/h264`, `/cam/realmonitor?channel=1&subtype=1`, and print which one returns a frame and its resolution. Never print or log the password.
3. If one works: prefer the low-resolution sub-stream (fewer CPU cycles, enough for person detection), then `PUT /api/source {"kind": "rtsp", "uri": "..."}`. Credentials live only in .env (VIGILO_SOURCE_KIND=rtsp and VIGILO_SOURCE_URI), never in git.
4. If none works, say so plainly. Fallbacks for the demo, in order: the laptop's own webcam (`{"kind": "device", "uri": "0"}`), a phone running an "IP Webcam" style app (RTSP), or a recorded video file (`{"kind": "file", ...}`). Do not spend more than one session fighting the camera.
5. H.265 streams decode with the FFmpeg bundled in opencv-python-headless; if decoding fails, switch the camera to H.264 in its app.

Docker note: on Linux a USB webcam needs `devices: ["/dev/video0:/dev/video0"]` in docker-compose.yml; on Windows, Docker Desktop cannot see USB webcams at all. Network (RTSP) cameras work from Docker everywhere.

## 8. Running it

Backend, Linux/macOS (Python 3.10 to 3.12; on 3.13 the pinned numpy has no wheel). If python3 is newer, create the venv with python3.12:

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
python -m pytest -m "not model" -v
cp ../.env.example ../.env        # first time only, then fill it in
python -m uvicorn app.main:app --reload --env-file ../.env
```

Windows (PowerShell): same, with `py -3.10 -m venv .venv` and `.\.venv\Scripts\Activate.ps1`.

`--env-file` works because uvicorn[standard] brings python-dotenv. Without a Telegram token the app uses the console notifier and still runs; the start log says which one is active.

When no source is saved in the DB, the backend starts from VIGILO_SOURCE_KIND and VIGILO_SOURCE_URI in .env (default: device 0). A source saved with PUT /api/source wins over .env.

Check: `curl localhost:8000/api/health`. Set a source: `curl -X PUT localhost:8000/api/source -H 'content-type: application/json' -d '{"kind":"device","uri":"0"}'`.

Frontend: `cd frontend && npm install --legacy-peer-deps && npm run dev`, then http://localhost:5173.

Docker: `docker compose up --build`.

## 9. Remaining work, in order

Branch from main for each step. Each step ends with green tests, real diff, commit.

1. Baseline (done, PR #2). Run the backend tests and start the backend; show real output. CI runs pytest -m "not model" -v.
2. Camera (postponed, see section 7). Use the laptop webcam for now. Later: the RTSP proxy, then document the result in the README.
3. Frontend wiring (done, PR #3; Carol's code, keep her look and structure):
   - api.js: USE_MOCK = false, base URL from import.meta.env.VITE_API_URL with http://localhost:8000 as default, real routes from section 5, load zones and rules from the backend on start;
   - convert coordonate {x, y, width, height} (stage pixels) to normalized rect and back; tip: 'interzisa' to kind: 'forbidden';
   - VisionViewport.jsx: object-contain, live feed from /api/video_feed, keep the offline fallback;
   - replace the random alert generator in EventLog.jsx with real incidents from GET /api/incidents plus /ws/events, with snapshot thumbnails and the three action buttons;
   - rule form: type, seconds, min people, entries, window; arming panel: mode, schedule, arm/disarm buttons; source panel;
   - sound only on real high incidents; remove every emoji from the UI;
   - npm run build must pass.
4. Detection quality (the user's focus). Measure FPS and infer_ms on the user's laptop with the real camera. Tune VIGILO_CONF, input size and frame skipping. Check night (infrared, grayscale) images: people must still be detected at the door distance. Record the numbers in the README and, if a setting changes, in a new ADR. The README has first numbers from the laptop; the real camera, night images and an N100 class mini PC are not measured yet.
5. Evaluation (eval/): 10 to 20 short clips filmed by the team at a door (normal passers-by, someone waiting, a group, someone coming back, entry inside, camera unplugged), labels.csv with the expected incident per clip, and eval/run_eval.py that runs the real pipeline with FileSource and prints precision, recall and FPS. Clips stay out of git.
6. README rewritten for Vigilo (done on docs/readme-and-deploy). Eval numbers are added after step 5.
7. Demo rehearsal (section 10), three times in a row without errors.

## 10. Demo scenario

Before the demo set VIGILO_COOLDOWN_SECONDS=30 and VIGILO_ESCALATION_SECONDS=30 in .env and restart the backend. Its log must show "notifications: Telegram" and "durations: cooldown 30s, snooze 3600s, escalation 30s, camera offline 30s".

1. Source: the HomeGuard camera over RTSP (or a fallback from section 7) pointed at the classroom door. Red zone "Intrare" drawn around the door. Arming: "armed".
2. A teammate stands at the door for 15 s: Telegram alert with the photo on the owner's phone, incident in the dashboard, sound.
3. Press "Mă ocup" in Telegram: the incident becomes acknowledged in the dashboard too.
4. Three teammates stand at the door together: group incident.
5. Nobody answers for 30 s (demo setting): escalation to the second phone.
6. Unplug the camera: "camera offline" alert.
7. Switch to "schedule": outside the window no alerts appear.

## 11. Privacy and legal (tested non-functional requirements)

- No identification; person is only a class, tracking IDs are temporary and never stored.
- Frames are written to disk only as incident snapshots in SNAPSHOT_DIR, deleted after SNAPSHOT_RETENTION_DAYS (default 7). No continuous recording.
- SQLite holds zones, rules, settings and incidents only.
- Business docs mention: a "Zonă supravegheată video" sign, cameras cover the shop's own premises, a DPIA before real use.
- test_privacy.py enforces this; keep it green.

## 12. Conventions

- Python 3.10 compatible code, type hints, Pydantic v2. React function components, Tailwind, no new UI libraries.
- No new dependencies without a written reason in the commit message.
- Secrets (Telegram token, camera password, RTSP URL with credentials) only in .env. Never in code, logs, tests or git.
- Every new architecture decision gets a short ADR in docs/ (context, decision, alternatives, consequences).
- Code changes reach main only through a pull request with green CI.
