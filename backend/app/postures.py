"""Body posture signals from 17 COCO keypoints: crouching, hands high, lying.

Pure Python and deliberately simple geometry, so every threshold is visible and tested
with hand-made keypoints. Signals about what a body does, never who it is.

Coordinates are normalized like boxes (x by frame width, y by frame height, y grows
downwards); x is stretched by the 4:3 frame aspect so that angles are real angles.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from .schemas import Keypoint, Track

MIN_KEYPOINT_CONF = 0.5
FRAME_ASPECT = 640 / 480

NOSE = 0
LEFT_SHOULDER, RIGHT_SHOULDER = 5, 6
LEFT_WRIST, RIGHT_WRIST = 9, 10
LEFT_HIP, RIGHT_HIP = 11, 12
LEFT_KNEE, RIGHT_KNEE = 13, 14
LEFT_ANKLE, RIGHT_ANKLE = 15, 16

# A torso closer than this to horizontal is lying. Standing is near 90 degrees.
LYING_MAX_TORSO_ANGLE = 30.0
# Wrist above the shoulders by this share of the torso length.
HANDS_HIGH_MARGIN = 0.3
# Standing, the ankles are about 1.6 torso lengths below the hips, the knees about 0.8.
CROUCH_MAX_ANKLE_DROP = 0.8
CROUCH_MAX_KNEE_DROP = 0.4
# Without usable keypoints, a box this much wider than tall is a lying person.
# (Two people side by side, or one cut by the frame edge, easily reach 1.4.)
LYING_BOX_RATIO = 2.0

Point = tuple[float, float]


def _point(keypoints: Sequence[Keypoint], index: int) -> Point | None:
    if index >= len(keypoints):
        return None
    x, y, conf = keypoints[index]
    if conf < MIN_KEYPOINT_CONF:
        return None
    return (x * FRAME_ASPECT, y)


def _mid(keypoints: Sequence[Keypoint], left: int, right: int) -> Point | None:
    """Middle of a left/right pair, or the one side that is visible."""
    points = [p for p in (_point(keypoints, left), _point(keypoints, right)) if p is not None]
    if not points:
        return None
    return (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))


def _torso(keypoints: Sequence[Keypoint]) -> tuple[Point, Point, float] | None:
    """(shoulders, hips, length) or None when either is not visible."""
    shoulders = _mid(keypoints, LEFT_SHOULDER, RIGHT_SHOULDER)
    hips = _mid(keypoints, LEFT_HIP, RIGHT_HIP)
    if shoulders is None or hips is None:
        return None
    length = math.dist(shoulders, hips)
    if length <= 1e-6:
        return None
    return shoulders, hips, length


def torso_angle(keypoints: Sequence[Keypoint]) -> float | None:
    """Angle of the shoulders-to-hips line above the horizontal, 0..90 degrees."""
    torso = _torso(keypoints)
    if torso is None:
        return None
    (sx, sy), (hx, hy), _ = torso
    return math.degrees(math.atan2(abs(hy - sy), abs(hx - sx)))


def _upright(keypoints: Sequence[Keypoint]) -> tuple[Point, Point, float] | None:
    torso = _torso(keypoints)
    if torso is None:
        return None
    shoulders, hips, length = torso
    angle = torso_angle(keypoints)
    if angle is None or angle <= LYING_MAX_TORSO_ANGLE or hips[1] <= shoulders[1]:
        return None  # lying or upside down: "above" and "below" mean nothing
    return torso


def is_hands_high(keypoints: Sequence[Keypoint]) -> bool:
    """A wrist clearly above the shoulders (reaching for the camera, the shutter, the sign)."""
    torso = _upright(keypoints)
    if torso is None:
        return False
    shoulders, _, length = torso
    wrists = [p for p in (_point(keypoints, LEFT_WRIST), _point(keypoints, RIGHT_WRIST)) if p is not None]
    return any(wrist[1] < shoulders[1] - HANDS_HIGH_MARGIN * length for wrist in wrists)


def is_crouching(keypoints: Sequence[Keypoint]) -> bool:
    """Hips down near the heels or knees (working at a lock, hiding below a window)."""
    torso = _upright(keypoints)
    if torso is None:
        return False
    _, hips, length = torso
    ankles = _mid(keypoints, LEFT_ANKLE, RIGHT_ANKLE)
    if ankles is not None:
        return ankles[1] - hips[1] < CROUCH_MAX_ANKLE_DROP * length
    knees = _mid(keypoints, LEFT_KNEE, RIGHT_KNEE)
    if knees is not None:
        return knees[1] - hips[1] < CROUCH_MAX_KNEE_DROP * length
    return False  # legs not visible: no opinion


def is_lying(track: Track) -> bool:
    """Torso near horizontal; without a torso, a box much wider than tall."""
    if track.keypoints:
        angle = torso_angle(track.keypoints)
        if angle is not None:
            return angle <= LYING_MAX_TORSO_ANGLE
    x1, y1, x2, y2 = track.box
    width, height = (x2 - x1) * FRAME_ASPECT, y2 - y1
    return height > 0 and width >= LYING_BOX_RATIO * height


def posture_observed(rule_type: str, track: Track) -> bool:
    """Whether `track` shows the posture a pose rule looks for."""
    if rule_type == "lying_still":
        return is_lying(track)
    if not track.keypoints:
        return False
    if rule_type == "crouching":
        return is_crouching(track.keypoints)
    if rule_type == "hands_high":
        return is_hands_high(track.keypoints)
    raise ValueError(f"not a pose rule: {rule_type}")
