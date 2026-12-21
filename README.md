# Vigilo

**When the alarm is silent, the camera is not asleep.**

Vigilo watches the cameras a small shop already has, at night, and sends the owner a Telegram message with a photo when somebody behaves suspiciously around the door or inside. The owner decides whether to call 112. Vigilo never calls by itself and never tries to find out who a person is.

![The Vigilo dashboard: live video with a red zone, rules and a new incident](docs/images/dashboard.png)

*The real dashboard, running on OpenCV's sample clip [vtest.avi](https://github.com/opencv/opencv/blob/4.x/samples/data/vtest.avi). The interface is in Romanian.*

## Contents

- [Who it is for](#who-it-is-for)
- [How it works](#how-it-works)
- [Deployment](#deployment)
- [Running it](#running-it)
- [First use](#first-use)
- [Configuration](#configuration)
- [Camera setup](#camera-setup)
- [Tests and CI](#tests-and-ci)
- [Measured speed](#measured-speed)
- [Privacy](#privacy)
- [Architecture decisions](#architecture-decisions)

## Who it is for

Owners of small shops (1 to 5 locations) who are not there at night and already have cameras, usually connected to a recorder (DVR). Shop alarms break, get switched off or get cut. Vigilo is a second pair of eyes that does not depend on them.

It reacts to behavior, only while it is armed:

| Rule | What triggers it | Default |
| --- | --- | --- |
| Loitering | the same person stays in a red (forbidden) zone | 60 s |
| Group | several people are in the zone at once | 3 people, 10 s |
| Repeated entries | people keep coming back into the zone | 3 entries in 10 min |
| Intrusion | anyone is in the zone; meant for indoor zones | 2 s |
| Camera offline | the camera stops sending images; needs no zone or rule | 30 s |

Vigilo is a team project for the Software Engineering Fundamentals course (FIS) at FMI, University of Bucharest.

## How it works

```mermaid
flowchart TD
    cam["Camera: RTSP, webcam or video file"] --> source["VideoSource"]
    source -->|frames| tracker["PersonTracker: YOLO11n + ByteTrack"]
    tracker -->|"people with temporary IDs"| engine["SecurityEngine: zones, rules, arming"]
    engine -->|"rule hit"| manager["IncidentManager: grouping, cooldown, snooze, escalation"]
    manager --> store["SQLite and incident photos"]
    manager --> bus["EventBus"]
    bus --> telegram["Telegram: photo and buttons"]
    bus -->|WebSocket| dashboard["Dashboard"]
    tracker -->|"live video"| dashboard
    telegram -->|"owner's answer"| manager
    dashboard -->|"owner's answer"| manager
```

1. The backend reads the camera. RTSP is the standard protocol network cameras use to send video; browsers cannot open it, so the server does.
2. YOLO11n, a small ready-made detection model, finds the people in each image. ByteTrack links them from one image to the next, so Vigilo knows how long the same person has stayed.
3. A person is in a zone when the bottom center of their box, roughly the feet, is inside it.
4. Several rules broken in the same zone become one incident, with one photo and one message.
5. The owner answers from Telegram or from the dashboard: "Mă ocup" (I am on it), "Alarmă falsă" (false alarm) or "Ignoră 1 oră" (ignore for an hour). With no answer in 3 minutes, the incident goes to a second contact.

The backend is Python with FastAPI and SQLite ([backend/](backend/)). The dashboard is React with Vite, Tailwind, Konva and Zustand ([frontend/](frontend/)).

## Deployment

In a shop, Vigilo runs without a monitor on a computer that is always on: a small x86 mini PC (such as an Intel N100) or the PC the shop already has. It runs with Docker Compose and reaches the cameras over the local network. The laptop is only for setup and for demos: once the zones and rules are drawn, alerts go to Telegram and no browser has to stay open. The dashboard sound is a local siren for whoever has the page open.

```bash
docker compose up -d --build
```

Both services use `restart: unless-stopped`, so they come back after a crash, and after a reboot if Docker itself starts with the computer.

- Put the computer **and the router** on a UPS. The "camera offline" alert covers a camera that loses power or its connection. If the computer or the shop's internet goes down, no message can leave the shop, and a failed Telegram message is not sent again.
- Turn off sleep mode. On Windows, Docker Desktop starts only after somebody logs in.
- The API has no login, so both ports are open only on the computer itself. To set it up from a laptop on the same network, use an SSH tunnel and then open <http://localhost:5173> on the laptop:

  ```bash
  ssh -L 5173:127.0.0.1:5173 -L 8000:127.0.0.1:8000 user@BOX_IP
  ```

The reasons, the alternatives and the business model are in [ADR-004](docs/ADR-004-deployment.md) (in Romanian).

## Running it

Get the code and create the settings file. Unchanged, it uses the computer's webcam and writes alerts to the log instead of Telegram.

```bash
git clone https://github.com/WEX75/Vigilo.git
cd Vigilo
cp .env.example .env
```

In PowerShell the last line is `Copy-Item .env.example .env`. Then choose one way below. The first start downloads the detection model, about 5 MB.

### Natively on Linux

You need Python 3.10, 3.11 or 3.12 (the pinned numpy does not support 3.13) and Node.js 20 or newer. This is the simplest way to use a laptop webcam.

Backend:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --env-file ../.env
```

Dashboard, in a second terminal:

```bash
cd frontend
npm install --legacy-peer-deps
npm run dev
```

Open <http://localhost:5173>.

### Natively on Windows

Same requirements, in PowerShell. Backend:

```powershell
cd backend
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --env-file ../.env
```

If PowerShell refuses to activate the environment, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in that window and try again.

Dashboard, in a second window:

```powershell
cd frontend
npm install --legacy-peer-deps
npm run dev
```

Open <http://localhost:5173>.

### With Docker

```bash
docker compose up --build
```

Open <http://localhost:5173>.

- **Network cameras** work from Docker on any system.
- **A webcam** works only on Linux, after uncommenting the `devices` lines in [docker-compose.yml](docker-compose.yml). Docker Desktop on Windows cannot see USB webcams, so run natively there.
- The database and the photos are in the `vigilo_data` volume, separate from a native run. `docker compose down` keeps them; `docker compose down -v` deletes them.

### Is it working?

```bash
curl http://localhost:8000/api/health
```

`fps` above 0 means images are arriving. The backend log also says at start whether Telegram is active and which alert times are in use. The API reference is at <http://localhost:8000/docs>.

## First use

1. Draw a zone on the video, name it and save it. Choose the forbidden type for loitering rules. Include the floor where people stand: the feet decide who is inside.
2. Add at least one rule for the zone. A zone without rules never alerts.
3. Press "Armează", or keep the schedule (22:00 to 07:00 by default). While disarmed, nothing alerts.
4. Click "Testează sunetul". Browsers block sound until the first click in the page. The switch next to it turns the siren on or off for that browser.

If no alert can fire at the moment, the "Alerte Live" panel says why.

### Drawing zones

Above the video, choose **Dreptunghi** to drag a rectangle, or **Poligon** to click one corner at a time. Close a polygon with a double click or a click on its first point (at least 3 points), drag any corner to adjust it, then save.

A person is inside a zone when the bottom of their box (their feet) is inside it, so draw the zone on the floor, not around the door frame. A camera mounted high sees the floor in perspective: a rectangular area in front of the door looks like a trapezoid, wide near the camera and narrow further away. Use a polygon and click the corners where the floor area actually is in the image. A rectangle around that trapezoid would also take in floor beside the door and alert on people walking past.

## Configuration

All settings are in `.env`, in the repository root (not in `backend/` or `frontend/`). Git ignores the file; keep passwords and tokens only there. After a change, restart the backend; with Docker, run `docker compose up -d` again.

| Variable | Default | Meaning |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | empty | the bot's token; without it, alerts go only to the log and the dashboard |
| `TELEGRAM_CHAT_ID` | empty | who gets the alerts |
| `TELEGRAM_ESCALATION_CHAT_ID` | empty | the second contact, for unanswered alerts; if empty, the first one is alerted again |
| `VIGILO_SOURCE_KIND` | `device` | `device` (webcam), `rtsp` (network camera) or `file` |
| `VIGILO_SOURCE_URI` | `0` | webcam number, RTSP address or file path |
| `VIGILO_RTSP_PROXY` | empty | `1` reaches RTSP cameras through a local proxy that answers `OPTIONS` (for cameras that never do, like the HomeGuard HGWOB-256) |
| `VIGILO_CONF` | `0.25` | how sure the model must be that it sees a person, 0 to 1; higher means fewer false detections and more missed people |
| `VIGILO_POSE` | `1` | `0` turns off the pose model; the crouching, hands high and lying still rules then never fire |
| `VIGILO_POSE_WEIGHTS` | `yolo11n-pose.pt` | pose model file, downloaded on first use if missing |
| `VIGILO_DESCRIBE` | empty | `1` adds a one-sentence description of what people do to each new incident, made by a vision model on this computer (see below) |
| `VIGILO_DESCRIBE_MODEL` | `gemma3:4b` | the Ollama model used for descriptions |
| `VIGILO_OLLAMA_URL` | `http://127.0.0.1:11434` | where Ollama runs; from Docker, `http://host.docker.internal:11434` with `extra_hosts` set |
| `SNAPSHOT_RETENTION_DAYS` | `7` | days until incident photos are deleted |
| `VIGILO_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | web pages allowed to use the API |
| `VIGILO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | names under which the backend can be called |
| `VIGILO_COOLDOWN_SECONDS` | `300` | after "Mă ocup" or "Alarmă falsă", the same rule types stay quiet in that zone |
| `VIGILO_SNOOZE_SECONDS` | `3600` | after "Ignoră", the whole zone stays quiet |
| `VIGILO_ESCALATION_SECONDS` | `180` | time without an answer until the second contact is alerted |
| `VIGILO_CAMERA_OFFLINE_SECONDS` | `30` | time without images until the "camera offline" alert |

### Telegram

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` and follow the steps. Put the token it gives you in `TELEGRAM_BOT_TOKEN`. Whoever has the token controls the bot; if it leaks, send `/revoke` to BotFather.
2. Open your new bot, press Start and send it any message. A bot cannot write first, so the second contact must do this too.
3. **With the Vigilo backend stopped**, open this address in a browser, with your token in place of `TOKEN`:

   ```text
   https://api.telegram.org/botTOKEN/getUpdates?allowed_updates=["message"]
   ```

   The chat ID is the number after `"chat":{"id":`. Put it in `TELEGRAM_CHAT_ID`, and the second person's in `TELEGRAM_ESCALATION_CHAT_ID`. If the result is empty, send the bot another message and reload the page.
4. Start the backend. The log must say `notifications: Telegram` and then `Telegram commands registered`.

The bot answers these commands, in Romanian, and shows them in the `/` menu:

| Command | What it does |
| --- | --- |
| `/arm` | Arm now, whatever the schedule says |
| `/disarm` | Disarm now ("it is me") |
| `/schedule` | Go back to arming by schedule |
| `/status` | Armed or not, camera fps, people in view, open incidents |
| `/photo` | The current camera image, with the person boxes |

Every alert also has a **Sunt eu / Dezarmează** button: it marks that incident as a false alarm and disarms the system. Only the two chats in `TELEGRAM_CHAT_ID` and `TELEGRAM_ESCALATION_CHAT_ID` can use the commands and the buttons. Messages from any other chat are ignored and logged with their chat ID only, never their text.

### Demo values

The normal times are too long for a presentation. For a demo, set these in `.env` and restart the backend:

```dotenv
VIGILO_COOLDOWN_SECONDS=30
VIGILO_ESCALATION_SECONDS=30
```

Also create the loitering rule with 15 seconds instead of 60.

### Incident descriptions (optional, off by default)

With `VIGILO_DESCRIBE=1`, each new incident's photo is also sent to a vision model running on the same computer through [Ollama](https://ollama.com), which writes one Romanian sentence about what the people do ("Două persoane stau lângă ușa magazinului închis."). The photo never leaves the computer, the alert is not delayed, and any answer that mentions gender, age, hair or clothes is thrown away ([ADR-007](docs/ADR-007-incident-description.md)). The sentence appears under the incident in the dashboard.

```bash
ollama pull gemma3:4b   # about 3.3 GB
```

Measured on 21 December 2026 on the laptop above with `python scripts/bench_describe.py`, on four incident photos the model had not seen before: **69 seconds per photo** (68.5 to 69.5), the same with and without the graphics card allowed (Ollama used the processor). An N100 will be slower. The sentences were also unreliable: on an empty street the model saw three people, and on a photo with four people it counted two. Keep it off until a faster and more accurate model is found; the photo itself is what the owner should judge.

## Camera setup

For a network camera or a recorder, set the source in `.env`:

```dotenv
VIGILO_SOURCE_KIND=rtsp
VIGILO_SOURCE_URI=rtsp://USER:PASSWORD@CAMERA_IP:554/PATH
```

- The path depends on the manufacturer and is in the camera's manual. Try the address in VLC first (Media, Open Network Stream).
- Choose the camera's low-resolution stream ("sub-stream"). Vigilo resizes every image to 640x480 anyway, and the small stream costs less processor time.
- Special characters in the password must be URL-encoded, for example `@` as `%40`.
- A source saved from the dashboard is kept in the database and wins over `.env`. Put addresses with passwords in `.env`, not in the dashboard.

### HomeGuard HGWOB-256: through the local proxy (not yet tried on the camera)

This is the camera the team has. It is a Wi-Fi and Ethernet network camera; its cable carries only power, so it cannot be used as a USB webcam. What we found:

- Port 554 (RTSP) is open, and the paths `/live/ch0` and `/live/ch1` exist: they answer 401, so they ask for a username and password.
- The credentials are under "Local account" in the Homeguardlive phone app. The username is not `admin`.
- The camera never answers `OPTIONS`, the first request RTSP programs send. FFmpeg and OpenCV, which Vigilo uses, wait for that answer and hang.

Vigilo has a small RTSP proxy for this ([backend/app/rtsp_proxy.py](backend/app/rtsp_proxy.py), [ADR-006](docs/ADR-006-rtsp-proxy.md)). It runs inside the backend on `127.0.0.1`, answers `OPTIONS` itself and passes everything else to the camera unchanged. Turn it on in `.env`:

```dotenv
VIGILO_SOURCE_KIND=rtsp
VIGILO_SOURCE_URI=rtsp://USER:PASSWORD@CAMERA_IP:554/live/ch1
VIGILO_RTSP_PROXY=1
```

With the proxy on, video comes over the same TCP connection (`rtsp_transport;tcp`). The tests check it against a fake camera that ignores `OPTIONS`, and with the real FFmpeg: without the proxy FFmpeg stops at `OPTIONS`, with it FFmpeg goes on to `DESCRIBE`, `SETUP` and `PLAY`. It has not been tried on the HomeGuard camera itself yet. If it still does not work, use a laptop webcam, a phone with an RTSP camera app, or a video file.

## Tests and CI

```bash
cd backend
python -m pytest -m "not model" -v   # without the real detection model, as in CI
python -m pytest -v                  # everything

cd ../frontend
npm test
npm run build
```

On 7 December 2026 all of them pass: 121 backend tests (120 without the model) and 14 frontend tests. The rules are tested with a fake clock, camera and detector, so the suite needs no camera or network and runs in seconds.

[GitHub Actions](.github/workflows/ci.yml) runs the backend tests without the model, the frontend tests and the frontend build on every pull request to `main`. Detection accuracy on real night footage has not been evaluated yet.

[eval/](eval/README.md) runs the whole pipeline on labeled video clips and prints precision, recall and speed. On 12 synthetic clips built from two sample photos (no real footage yet) it reports precision 90.9% and recall 90.9% at 32.5 frames per second; the one missed incident is a group of 4 people in an infrared-like image, where only 2 are detected. The real clips still have to be filmed, as described there.

## Measured speed

Measured on 7 December 2026 on a laptop with an AMD Ryzen 7 260 (8 cores), on battery in power-saver mode. Detection runs on the processor, not on a graphics card. The video is `vtest.avi`, with several people in view. The values are the median, lowest and highest of 30 readings of `/api/health`, one per second.

| Setup | `fps` (images processed per second) | `infer_ms` (detection time per image) |
| --- | --- | --- |
| Native, Ubuntu | 26.5 (25.5 to 28.5) | 28.9 ms (25.5 to 34.1) |
| Docker, all cores | 25.0 (22.5 to 27.0) | 32.3 ms (27.6 to 36.9) |
| Docker, limited to 4 cores | 9.0 (6.0 to 12.5) | 104 ms (68 to 149) |

The laptop's own webcam gave similar numbers in an earlier run: 26 to 28 images per second and 30 to 32 ms. An Intel N100 mini PC has not been measured, and these numbers do not predict its speed. Measure it with the real camera before installing it in a shop.

### With the pose model

The pose model runs only on people inside a forbidden zone that has a pose rule, while armed ([ADR-005](docs/ADR-005-multi-model-pipeline.md)). Measured on 21 December 2026 on the same laptop (power mode not checked), with `python scripts/bench_pose.py` on 20 s synthetic clips at 640x480 (see [eval/](eval/README.md)), one zone over the whole frame, so everybody in view goes through the pose model (the worst case). Two runs each, alternated:

| Clip | People sent to pose | `fps` without pose | `fps` with pose | `infer_ms` | `pose_ms` |
| --- | --- | --- | --- | --- | --- |
| 2 people, still | 3 boxes | 34.6, 32.8 | 19.1, 20.1 | 28 to 29 ms | 20.3 to 21.5 ms |
| 4 people, still | 3 | 31.6, 33.0 | 19.3, 23.2 | 22.5 to 30 ms | 17.5 to 19.7 ms |
| 4 people, infrared-like | 2 | 37.7, 40.1 | 25.3, 25.0 | 22 to 24.5 ms | 14.6 ms |
| empty street | 0 | 42.9, 43.3 | 43.1, 43.5 | 21.5 to 21.7 ms | not run |

About 7 ms per person. With nobody at the door it costs nothing.

## Privacy

- **No face recognition and no identification.** The model only answers "is this a person". Tracking numbers are temporary and are not stored.
- **No continuous recording.** An image is saved only when an incident opens, one per incident.
- **Photos are deleted** after `SNAPSHOT_RETENTION_DAYS`, 7 days by default. This covers the copies kept by Vigilo, not the ones already sent to Telegram chats.
- **Video is processed in the shop.** Only the incident message and its photo leave it, through Telegram, plus the current image when the owner asks for it with `/photo` (not saved on disk).
- The database holds only zones, rules, settings and incidents.

An [automated test](backend/tests/test_privacy.py) checks that no image is saved without an incident and that old photos are deleted.

Before real use, the shop needs a "Zonă supravegheată video" sign, cameras that cover only its own premises, and a data protection impact assessment (DPIA).

## Architecture decisions

- [ADR-001: Binary WebSocket frames and future geofencing](docs/ADR-001-binary-websocket-and-geofencing.md). The first prototype, with the webcam in the browser; replaced by ADR-003.
- [ADR-002: Frontend state and interactive drawing](docs/ADR-002-frontend-state-canvas.md) (in Romanian). Konva and Zustand.
- [ADR-003: The move to night security and server-side video](docs/ADR-003-security-pivot.md) (in Romanian).
- [ADR-004: Running on an always-on computer in the shop](docs/ADR-004-deployment.md) (in Romanian).
- [ADR-005: A second (pose) model only for people in forbidden zones](docs/ADR-005-multi-model-pipeline.md) (in Romanian, proposed). Crouching, hands high, lying still.
- [ADR-006: A local RTSP proxy for cameras that ignore OPTIONS](docs/ADR-006-rtsp-proxy.md) (in Romanian, proposed).
- [ADR-007: An optional incident description by a local vision model](docs/ADR-007-incident-description.md) (in Romanian, proposed, recommended off).
