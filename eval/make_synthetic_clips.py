"""Build a small synthetic evaluation set without filming anybody.

People come from the two sample photos shipped with Ultralytics (bus.jpg, zidane.jpg).
Movement is simulated by sliding a 4:3 crop window over a wider "world" image: the
photo in the middle, an empty synthetic street on both sides. The night variants are
grayscale, dark and noisy, like an infrared camera image.

These clips only exercise the pipeline end to end (static people, a moving camera, an
empty scene, a camera that stops). They are NOT a substitute for the real clips described
in eval/README.md: people do not walk, they slide.

Usage (from the repository root, with the backend venv):
    python eval/make_synthetic_clips.py            # writes eval/clips/synthetic/*.mp4
"""

from __future__ import annotations

import argparse
import csv
import math
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

EVAL_DIR = Path(__file__).resolve().parent
FPS = 10
WIDTH, HEIGHT = 640, 480
LABEL_FIELDS = ["clip", "zone", "zone_kind", "rules", "armed", "expected", "tail_offline_seconds", "notes"]


def ultralytics_asset(name: str) -> Path:
    import ultralytics

    path = Path(ultralytics.__file__).parent / "assets" / name
    if not path.exists():
        raise SystemExit(f"{name} not found in the Ultralytics package ({path})")
    return path


def empty_street(height: int, width: int, seed: int = 7) -> np.ndarray:
    """A dark, empty shop front: wall gradient, a door, shutters and texture. No people."""
    rng = np.random.default_rng(seed)
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    wall = (70 + 40 * y) * np.ones((height, width), dtype=np.float32)
    img = np.dstack([wall * 0.9, wall * 0.95, wall]).astype(np.uint8)
    pavement = int(height * 0.82)
    img[pavement:] = (55, 58, 60)
    for x0 in range(0, width, max(1, width // 5)):
        w = width // 7
        top = int(height * 0.25)
        cv2.rectangle(img, (x0 + 20, top), (x0 + 20 + w, pavement - 10), (88, 92, 98), -1)
        for yy in range(top, pavement - 10, 18):
            cv2.line(img, (x0 + 20, yy), (x0 + 20 + w, yy), (70, 72, 78), 2)
    noise = rng.normal(0, 6, img.shape)
    return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def padded_world(photo: np.ndarray, pad: int) -> np.ndarray:
    """The photo with an empty street on both sides, so people can leave the frame."""
    h = photo.shape[0]
    left = empty_street(h, pad, seed=1)
    right = empty_street(h, pad, seed=2)
    return np.hstack([left, photo, right])


def crop(world: np.ndarray, center_x: float) -> np.ndarray:
    """4:3 window as high as the world, centered at `center_x`, resized to 640x480."""
    h, w = world.shape[:2]
    win = int(round(h * WIDTH / HEIGHT))
    x0 = int(round(center_x - win / 2))
    x0 = min(max(0, x0), w - win)
    return cv2.resize(world[:, x0 : x0 + win], (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)


def night(frame: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Infrared-like: grayscale, dark, low contrast, sensor noise, slightly soft."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray = 18 + gray * 0.35
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    gray += rng.normal(0, 10, gray.shape)
    gray = np.clip(gray, 0, 255).astype(np.uint8)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def sensor_noise(frame: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    return np.clip(frame.astype(np.float32) + rng.normal(0, 3, frame.shape), 0, 255).astype(np.uint8)


@dataclass(frozen=True)
class Clip:
    name: str
    world: np.ndarray
    center_x: Callable[[float], float]  # world x of the window center at time t (seconds)
    seconds: float
    zone: tuple[float, float, float, float]
    zone_kind: str
    rules: str
    expected: str
    armed: int = 1
    is_night: bool = False
    tail_offline_seconds: float = 0.0
    notes: str = ""


def back_and_forth(out_x: float, in_x: float, hold_in: float, move: float, hold_out: float) -> Callable[[float], float]:
    """Window path that takes the people out of the frame and back, again and again."""
    period = hold_out + move + hold_in + move

    def path(t: float) -> float:
        p = t % period
        if p < hold_out:
            return out_x
        if p < hold_out + move:
            k = (p - hold_out) / move
            return out_x + (in_x - out_x) * (1 - math.cos(math.pi * k)) / 2
        if p < hold_out + move + hold_in:
            return in_x
        k = (p - hold_out - move - hold_in) / move
        return in_x + (out_x - in_x) * (1 - math.cos(math.pi * k)) / 2

    return path


def build_clips() -> list[Clip]:
    bus = cv2.imread(str(ultralytics_asset("bus.jpg")))  # 810x1080, 4 people
    zidane = cv2.imread(str(ultralytics_asset("zidane.jpg")))  # 1280x720, 2 people

    bus_world = padded_world(bus, 900)  # bus photo at x 900..1710
    bus_center = 900 + bus.shape[1] / 2
    zidane_world = padded_world(zidane, 1000)  # zidane photo at x 1000..2280
    zidane_center = 1000 + zidane.shape[1] / 2
    street = empty_street(720, 2000)

    door = (0.15, 0.6, 0.7, 0.35)  # around the feet of the bus passengers
    zidane_zone = (0.05, 0.55, 0.9, 0.45)

    return [
        Clip("static_zidane", zidane_world, lambda t: zidane_center, 20, zidane_zone, "forbidden",
             "loiter group repeated_entries", "loiter", notes="2 people standing still"),
        Clip("static_bus", bus_world, lambda t: bus_center, 20, door, "forbidden",
             "loiter group repeated_entries", "loiter group", notes="4 people standing still"),
        Clip("sway_bus", bus_world, lambda t: bus_center + 60 * math.sin(2 * math.pi * t / 6), 25, door,
             "forbidden", "loiter group", "loiter group", notes="4 people, camera sways +-4%"),
        Clip("night_zidane", zidane_world, lambda t: zidane_center, 20, zidane_zone, "forbidden",
             "loiter group", "loiter", is_night=True, notes="infrared-like, 2 people"),
        Clip("night_bus", bus_world, lambda t: bus_center, 20, door, "forbidden",
             "loiter group", "loiter group", is_night=True, notes="infrared-like, 4 people"),
        Clip("passby_bus", bus_world, lambda t: 720 + (1890 - 720) * t / 20, 20, (0.42, 0.6, 0.16, 0.35),
             "forbidden", "loiter group", "", notes="people cross a narrow zone in about 4 s"),
        Clip("passby_zidane", zidane_world, lambda t: 500 + (2780 - 500) * t / 12, 12, (0.3, 0.55, 0.4, 0.45),
             "forbidden", "loiter group", "", notes="2 people cross the frame in 12 s"),
        Clip("back_and_forth_zidane", zidane_world,
             back_and_forth(out_x=700, in_x=1640, hold_in=4, move=1.5, hold_out=2.5), 38,
             (0.3, 0.55, 0.65, 0.45), "forbidden", "loiter repeated_entries", "repeated_entries",
             notes="people leave the frame and come back 4 times"),
        Clip("intrusion_bus", bus_world, lambda t: bus_center, 10, (0.0, 0.0, 1.0, 1.0), "normal",
             "intrusion", "intrusion", notes="indoor zone, anybody inside is an intrusion"),
        Clip("disarmed_bus", bus_world, lambda t: bus_center, 20, door, "forbidden",
             "loiter group", "", armed=0, notes="same as static_bus, system disarmed"),
        Clip("empty_street", street, lambda t: 1000 + 30 * math.sin(t), 20, (0.2, 0.5, 0.6, 0.5), "forbidden",
             "loiter group repeated_entries", "", notes="no people, light sway and noise"),
        Clip("camera_offline", street, lambda t: 1000, 5, (0.2, 0.5, 0.6, 0.5), "forbidden",
             "loiter", "camera_offline", tail_offline_seconds=35, notes="5 s of video, then no frames"),
    ]


def write_clip(clip: Clip, path: Path) -> int:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise SystemExit(f"cannot write {path}")
    rng = np.random.default_rng(zlib.crc32(clip.name.encode()))  # same clips on every run
    frames = int(round(clip.seconds * FPS))
    for i in range(frames):
        frame = crop(clip.world, clip.center_x(i / FPS))
        frame = night(frame, rng) if clip.is_night else sensor_noise(frame, rng)
        writer.write(frame)
    writer.release()
    return frames


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=EVAL_DIR / "clips" / "synthetic")
    parser.add_argument("--labels", type=Path, default=EVAL_DIR / "labels_synthetic.csv")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for clip in build_clips():
        path = args.out / f"{clip.name}.mp4"
        frames = write_clip(clip, path)
        print(f"{path.relative_to(EVAL_DIR)}: {frames} frames, {clip.seconds:g} s")
        rows.append(
            {
                "clip": path.relative_to(args.labels.parent).as_posix(),
                "zone": " ".join(f"{v:g}" for v in clip.zone),
                "zone_kind": clip.zone_kind,
                "rules": clip.rules,
                "armed": clip.armed,
                "expected": clip.expected,
                "tail_offline_seconds": f"{clip.tail_offline_seconds:g}",
                "notes": clip.notes,
            }
        )
    with args.labels.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LABEL_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"labels: {args.labels.relative_to(EVAL_DIR.parent)}")


if __name__ == "__main__":
    main()
