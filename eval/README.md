# Evaluation

`run_eval.py` runs the real Vigilo pipeline (the FastAPI app with a `FileSource`, YOLO11n + ByteTrack, the security engine and the incident manager) on labeled video clips and prints, per clip and in total, which incidents were expected, which ones appeared, precision, recall, `fps` and `infer_ms`.

Time inside the pipeline is video time: an injected clock moves by 1/fps per frame. A 15 s loiter needs 15 s of video, whether the computer processes it in 5 s or in 50 s. `fps` in the report is how many frames per second this computer processed, which says whether it keeps up with a live camera.

Clips stay out of git (`eval/.gitignore`): they show real people.

## Running it

From the repository root, with the backend virtual environment active:

```bash
python eval/make_synthetic_clips.py                      # 12 synthetic clips, about 10 s
python eval/run_eval.py --labels eval/labels_synthetic.csv
python eval/run_eval.py --labels eval/labels.csv         # the real clips, once filmed
```

Options: `--conf 0.35` (detection confidence, same as `VIGILO_CONF`), `--only clip_a clip_b`, `--loiter-seconds 20`, `--json eval/results/run.json`, `--verbose` (backend log).

## labels.csv

One row per clip. Lists inside a field are separated by spaces.

| Column | Meaning | Example |
| --- | --- | --- |
| `clip` | path relative to the labels file | `clips/real/03_wait_door.mp4` |
| `zone` | `x y w h`, normalized 0..1 of the 640x480 frame Vigilo sees | `0.3 0.5 0.4 0.5` |
| `zone_kind` | `forbidden` (door, window) or `normal` (inside) | `forbidden` |
| `rules` | rules on the zone: `loiter`, `group`, `repeated_entries`, `intrusion` | `loiter group repeated_entries` |
| `armed` | `1` or `0` | `1` |
| `expected` | incident types that should appear, empty for none; `camera_offline` is allowed | `loiter` |
| `tail_offline_seconds` | seconds without frames after the clip (simulates a cut camera) | `35` |
| `notes` | free text | `waits 25 s, hood up` |

Rows whose `clip` starts with `#` are skipped. Rule parameters are the demo values: loiter 15 s, group 3 people for 10 s, 3 entries in 600 s, intrusion 2 s.

A person is in a zone when the bottom center of their box, roughly the feet, is inside it. Draw the zone where feet are, not where heads are. The easiest way to get the numbers: open the clip as the source in the dashboard (`{"kind": "file", "uri": "..."}`), draw the zone, then read `rect` from `GET /api/zones`. Remember that the frame is letterboxed to 640x480 (black bars for other aspect ratios).

Scoring is per (clip, incident type). Expected and present: true positive. Expected and missing: false negative. Present and not expected: false positive. A clip with no expected incident and no incident counts for nothing, so also look at the per clip table.

## Synthetic set (no people filmed)

`make_synthetic_clips.py` builds 12 clips at 10 fps from the two sample photos in the Ultralytics package (`bus.jpg`, 4 people; `zidane.jpg`, 2 people). Movement is simulated by sliding a crop window over the photo placed between two empty synthetic street images, so people slide in and out of the frame. Night variants are grayscale, dark and noisy, like an infrared image. There is also an empty scene and a clip followed by 35 s without frames.

This set checks that the pipeline works end to end and catches gross errors. It does not measure real accuracy: nobody walks, turns, crouches or wears a hood, the lighting never changes, and there are only two different photos.

Results on 21 December 2026, laptop with an AMD Ryzen 7 260, CPU only, `conf` 0.25:

```text
clip                   expected               detected               TP FP FN people frames   fps infer_ms
----------------------------------------------------------------------------------------------------------
static_zidane          loiter                 group loiter            1  1  0    2/3    200  29.8     32.3
static_bus             group loiter           group loiter            2  0  0    3/3    200  36.1     26.5
sway_bus               group loiter           group loiter            2  0  0    3/4    250  33.8     28.4
night_zidane           loiter                 loiter                  1  0  0    2/2    200  30.5     31.6
night_bus              group loiter           loiter                  1  0  1    2/2    200  34.9     27.4
passby_bus             -                      -                       0  0  0    3/3    200  34.2     28.0
passby_zidane          -                      -                       0  0  0    1/2    120  31.5     30.6
back_and_forth_zidane  repeated_entries       repeated_entries        1  0  0    2/3    380  31.6     30.5
intrusion_bus          intrusion              intrusion               1  0  0    3/3    100  34.6     27.6
disarmed_bus           -                      -                       0  0  0    3/3    200  29.7     32.4
empty_street           -                      -                       0  0  0    0/0    200  34.3     28.2
camera_offline         camera_offline         camera_offline          1  0  0    0/0     50  29.9     32.4
----------------------------------------------------------------------------------------------------------
total: 12 clips, TP 10, FP 1, FN 1, precision 90.9%, recall 90.9%, 2300 frames, 32.5 fps, infer_ms 29.6
```

`people` is the median and the maximum number of people detected per frame. What the two errors say:

- `static_zidane`, false `group`: the photo has 2 people, but the model sometimes finds a third box (`max 3`) whose feet land in the zone, long enough for the 10 s group rule.
- `night_bus`, missed `group`: in the infrared-like version only 2 of the 4 people are found (`2/2`), so the group of 3 is never seen. The same scene in color gives 3. Night images lose people; this is the first thing to check with real night footage.

`conf` 0.15 and 0.35 gave the same score (TP 10, FP 1, FN 1). Twelve clips from two photos are far too few to tune `VIGILO_CONF`; do it on the real clips.

## Filming the real clips (10 to 20)

Goal: clips that look like what a shop camera sees at night, with the incidents Vigilo must and must not report. Filming people at the faculty needs everyone's consent; film only team members, and keep the clips off GitHub.

Camera:

- Mount the phone or camera high and still, as a shop camera would be (2 to 2.5 m, looking down at the door, on a shelf or taped to a wall). Do not hold it in the hand.
- Landscape, 720p or 1080p, 15 to 30 fps. Turn off stabilization, HDR and beauty filters.
- Keep the same position for all clips of one scene, so one zone fits all of them.
- Film each scene twice if you can: lights on, and lights off or at dusk (or with the HomeGuard camera's infrared, once it works).

Scenes, 20 to 60 s each, with a few seconds of empty scene at the start and the end:

| # | Scene | `rules` | `expected` |
| --- | --- | --- | --- |
| 1 | Nobody, empty door | `loiter group repeated_entries` | none |
| 2 | One person walks past the door without stopping | `loiter group repeated_entries` | none |
| 3 | Two people walk past together | `loiter group repeated_entries` | none |
| 4 | One person waits at the door 25 s (phone in hand) | `loiter group repeated_entries` | `loiter` |
| 5 | Same as 4, hood up, back to the camera | `loiter group repeated_entries` | `loiter` |
| 6 | One person stops 8 s, then leaves | `loiter group repeated_entries` | none |
| 7 | Three people stand together at the door 15 s | `loiter group repeated_entries` | `group` (and `loiter` if more than 15 s) |
| 8 | One person comes to the door, leaves the frame, comes back, three times within 2 minutes | `loiter group repeated_entries` | `repeated_entries` |
| 9 | One person crouches at the door 20 s (as if at the lock) | `loiter group repeated_entries` | `loiter` |
| 10 | One person walks inside (indoor zone, `zone_kind normal`) | `intrusion` | `intrusion` |
| 11 | Same as 10, with `armed` 0 | `intrusion` | none |
| 12 | Scene 4, then cover the lens or unplug the camera; or use `tail_offline_seconds 35` | `loiter` | `loiter camera_offline` |
| 13 | A car or a bicycle passes, nobody on foot | `loiter group repeated_entries` | none |
| 14 | Rain, a moving shadow or headlights on the door, nobody there | `loiter group repeated_entries` | none |

Name the files with the number and a short description (`04_wait_door_night.mp4`), put them in `eval/clips/real/`, copy this table into `eval/labels.csv` with the zone you drew, and run `run_eval.py`. Record the numbers, the computer and the date in the main README.
