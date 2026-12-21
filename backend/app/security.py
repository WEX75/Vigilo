"""Security behavior engine: loitering, groups, repeated entries, intrusion,
body postures (crouching, hands high, lying still) and camera offline detection.

Pure Python. Receives tracked people (with keypoints when the pose analyzer looked at
them) and an injected timestamp; knows nothing about OpenCV, YOLO, or network I/O.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .postures import posture_observed
from .schemas import POSE_RULE_TYPES, Rule, Severity, Track, Zone
from .zones import anchor_point, assign

DEBOUNCE_SECONDS = 1.0
DEFAULT_CAMERA_OFFLINE_SECONDS = 30.0
# lying_still: the feet may move this much (normalized) and still count as still.
STILL_TOLERANCE = 0.04


@dataclass(frozen=True)
class RuleHit:
 """Signal emitted when a security rule triggers."""

 zone_id: str | None
 zone_name: str | None
 rule_id: str | None
 rule_type: str
 severity: Severity
 people_count: int
 detail: dict[str, Any] = field(default_factory=dict)


class DebouncedCondition:
 """A condition that starts when first seen and ends only after being absent
 for `grace` seconds continuously."""

 def __init__(self, grace: float = DEBOUNCE_SECONDS) -> None:
     self._grace = grace
     self._since: float | None = None
     self._last_seen: float | None = None

 def update(self, observed: bool, now: float) -> None:
     if observed:
         if self._since is None:
             self._since = now
         self._last_seen = now
     elif self._since is not None:
         assert self._last_seen is not None
         if now - self._last_seen >= self._grace:
             self._since = None
             self._last_seen = None

 @property
 def active(self) -> bool:
     return self._since is not None

 def held_for(self, now: float) -> float:
     if self._since is None or self._last_seen is None:
         return 0.0
     return self._last_seen - self._since


class _ContinuousRuleTracker:
 """Tracks `intrusion` (any person) or `group` (>= min_people distinct tracks)."""

 def __init__(self, rule: Rule, debounce: float = DEBOUNCE_SECONDS) -> None:
     self.rule = rule
     self._condition = DebouncedCondition(grace=debounce)
     self._triggered = False

 def update(self, zone: Zone, tracks: Sequence[Track], now: float) -> RuleHit | None:
     people_count = _distinct_people_count(tracks)
     if self.rule.type == "intrusion":
         observed = people_count >= 1
     else:
         min_people = self.rule.min_people or 3
         observed = people_count >= min_people

     self._condition.update(observed, now)
     if not self._condition.active:
         self._triggered = False
         return None

     if not self._triggered and self._condition.held_for(now) >= self.rule.seconds:
         self._triggered = True
         return RuleHit(
             zone_id=zone.id,
             zone_name=zone.name,
             rule_id=self.rule.id,
             rule_type=self.rule.type,
             severity=self.rule.severity,
             people_count=people_count,
             detail={"seconds": self.rule.seconds, "people_count": people_count},
         )
     return None


class _LoiterRuleTracker:
 """Tracks whether the same `track_id` stays inside a `forbidden` zone for `seconds`."""

 def __init__(self, rule: Rule, debounce: float = DEBOUNCE_SECONDS) -> None:
     self.rule = rule
     self._debounce = debounce
     self._per_track: dict[int, DebouncedCondition] = {}
     self._triggered_tracks: set[int] = set()

 def update(self, zone: Zone, tracks: Sequence[Track], now: float) -> list[RuleHit]:
     if zone.kind != "forbidden":
         return []

     present_ids = {t.track_id for t in tracks if t.track_id is not None}
     all_ids = set(self._per_track.keys()) | present_ids
     hits: list[RuleHit] = []
     people_count = _distinct_people_count(tracks)

     for tid in sorted(all_ids):
         cond = self._per_track.setdefault(tid, DebouncedCondition(grace=self._debounce))
         cond.update(tid in present_ids, now)
         if not cond.active:
             self._per_track.pop(tid, None)
             self._triggered_tracks.discard(tid)
             continue

         if tid not in self._triggered_tracks and cond.held_for(now) >= self.rule.seconds:
             self._triggered_tracks.add(tid)
             hits.append(
                 RuleHit(
                     zone_id=zone.id,
                     zone_name=zone.name,
                     rule_id=self.rule.id,
                     rule_type="loiter",
                     severity=self.rule.severity,
                     people_count=people_count,
                     detail={"seconds": self.rule.seconds, "track_id": tid},
                 )
             )
     return hits


class _RepeatedEntriesTracker:
 """Counts outside-to-inside transitions within `window_seconds`, regardless of track ID.

 Presence is followed while disarmed too, so whoever is already inside when the
 system becomes armed is not an entry.
 """

 def __init__(self, rule: Rule, debounce: float = DEBOUNCE_SECONDS) -> None:
     self.rule = rule
     self._debounce = debounce
     # Keyed by track ID; None stands for people the tracker has not given an ID yet.
     self._inside: dict[int | None, DebouncedCondition] | None = None
     self._entry_times: deque[float] = deque()
     self._triggered = False

 def _count_new_entries(self, tracks: Sequence[Track], now: float) -> int:
     first_look = self._inside is None
     inside = self._inside = self._inside or {}
     present = {t.track_id for t in tracks}

     for key, cond in list(inside.items()):
         cond.update(key in present, now)
         if not cond.active:
             del inside[key]

     # Someone who vanished less than `debounce` ago while a new ID showed up is the
     # same person with another ID, not a new entry.
     just_vanished = [key for key in inside if key not in present]
     entries = 0
     for key in present - inside.keys():
         if just_vanished:
             del inside[just_vanished.pop()]
         else:
             entries += 1
         inside[key] = DebouncedCondition(grace=self._debounce)
         inside[key].update(True, now)
     return 0 if first_look else entries

 def observe_disarmed(self, tracks: Sequence[Track], now: float) -> None:
     self._count_new_entries(tracks, now)
     self._entry_times.clear()
     self._triggered = False

 def update(self, zone: Zone, tracks: Sequence[Track], now: float) -> RuleHit | None:
     self._entry_times.extend([now] * self._count_new_entries(tracks, now))

     window = self.rule.window_seconds or 600.0
     while self._entry_times and now - self._entry_times[0] > window:
         self._entry_times.popleft()

     target_entries = self.rule.entries or 3
     if len(self._entry_times) >= target_entries:
         if not self._triggered:
             self._triggered = True
             return RuleHit(
                 zone_id=zone.id,
                 zone_name=zone.name,
                 rule_id=self.rule.id,
                 rule_type="repeated_entries",
                 severity=self.rule.severity,
                 people_count=_distinct_people_count(tracks),
                 detail={"entries": len(self._entry_times), "window_seconds": window},
             )
     else:
         self._triggered = False
     return None


class _PoseRuleTracker:
 """Same track showing a posture (crouching, hands_high, lying_still) in a forbidden zone for `seconds`.

 For lying_still the person must also stay in place: moving more than STILL_TOLERANCE
 starts the count again.
 """

 def __init__(self, rule: Rule, debounce: float = DEBOUNCE_SECONDS) -> None:
     self.rule = rule
     self._debounce = debounce
     self._per_track: dict[int, DebouncedCondition] = {}
     self._still_from: dict[int, tuple[float, float]] = {}
     self._triggered_tracks: set[int] = set()

 def _restart_if_moved(self, track: Track, now: float) -> None:
     tid = track.track_id
     assert tid is not None
     position = anchor_point(track.box)
     start = self._still_from.setdefault(tid, position)
     if math.dist(start, position) > STILL_TOLERANCE:
         self._per_track[tid] = DebouncedCondition(grace=self._debounce)
         self._per_track[tid].update(True, now)
         self._still_from[tid] = position

 def update(self, zone: Zone, tracks: Sequence[Track], now: float) -> list[RuleHit]:
     if zone.kind != "forbidden":
         return []

     showing = {
         t.track_id: t for t in tracks if t.track_id is not None and posture_observed(self.rule.type, t)
     }
     hits: list[RuleHit] = []
     for tid in sorted(set(self._per_track) | set(showing)):
         cond = self._per_track.setdefault(tid, DebouncedCondition(grace=self._debounce))
         cond.update(tid in showing, now)
         if not cond.active:
             self._per_track.pop(tid, None)
             self._still_from.pop(tid, None)
             self._triggered_tracks.discard(tid)
             continue
         if self.rule.type == "lying_still" and tid in showing:
             self._restart_if_moved(showing[tid], now)
             cond = self._per_track[tid]

         if tid not in self._triggered_tracks and cond.held_for(now) >= self.rule.seconds:
             self._triggered_tracks.add(tid)
             hits.append(
                 RuleHit(
                     zone_id=zone.id,
                     zone_name=zone.name,
                     rule_id=self.rule.id,
                     rule_type=self.rule.type,
                     severity=self.rule.severity,
                     people_count=_distinct_people_count(tracks),
                     detail={"seconds": self.rule.seconds, "track_id": tid},
                 )
             )
     return hits


_RuleTracker = _ContinuousRuleTracker | _LoiterRuleTracker | _RepeatedEntriesTracker | _PoseRuleTracker


def _distinct_people_count(tracks: Sequence[Track]) -> int:
 tracked = {t.track_id for t in tracks if t.track_id is not None}
 untracked = sum(1 for t in tracks if t.track_id is None)
 return len(tracked) + untracked


class SecurityEngine:
 """Evaluates security rules frame-by-frame when the system is armed."""

 def __init__(
     self,
     zones: Sequence[Zone] = (),
     rules: Sequence[Rule] = (),
     offline_seconds: float = DEFAULT_CAMERA_OFFLINE_SECONDS,
 ) -> None:
     self._lock = threading.Lock()
     self._offline_seconds = offline_seconds
     self._zones: dict[str, Zone] = {}
     self._rules: list[Rule] = []
     self._trackers: dict[str, _RuleTracker] = {}
     self._last_frame_at: float | None = None
     self._offline_triggered = False
     self.configure(zones, rules)

 def configure(self, zones: Sequence[Zone], rules: Sequence[Rule]) -> None:
     with self._lock:
         self._zones = {z.id: z for z in zones}
         self._rules = [r for r in rules if r.enabled and r.zone_id in self._zones]
         self._rebuild_trackers()

 def _rebuild_trackers(self) -> None:
     self._trackers = {rule.id: self._new_tracker(rule) for rule in self._rules}

 @staticmethod
 def _new_tracker(rule: Rule) -> _RuleTracker:
     if rule.type == "loiter":
         return _LoiterRuleTracker(rule)
     if rule.type in POSE_RULE_TYPES:
         return _PoseRuleTracker(rule)
     if rule.type == "repeated_entries":
         return _RepeatedEntriesTracker(rule)
     return _ContinuousRuleTracker(rule)

 def update(self, tracks: Sequence[Track], now: float, *, armed: bool) -> list[RuleHit]:
     """Process one frame of tracked people. Returns any rule hits triggered on this frame."""
     with self._lock:
         person_tracks = [t for t in tracks if t.label.strip().lower() == "person"]
         per_zone = assign(person_tracks, list(self._zones.values()))
         self._offline_triggered = False

         if not armed:
             self._last_frame_at = None
             for rule in self._rules:
                 tracker = self._trackers[rule.id]
                 if isinstance(tracker, _RepeatedEntriesTracker):
                     tracker.observe_disarmed(per_zone.get(rule.zone_id, []), now)
                 else:
                     self._trackers[rule.id] = self._new_tracker(rule)
             return []

         self._last_frame_at = now

         hits: list[RuleHit] = []
         for rule in self._rules:
             zone = self._zones[rule.zone_id]
             zone_tracks = per_zone.get(zone.id, [])
             tracker = self._trackers[rule.id]
             if isinstance(tracker, (_LoiterRuleTracker, _PoseRuleTracker)):
                 hits.extend(tracker.update(zone, zone_tracks, now))
             else:
                 hit = tracker.update(zone, zone_tracks, now)
                 if hit is not None:
                     hits.append(hit)
         return hits

 def pose_candidates(self, tracks: Sequence[Track], *, armed: bool) -> list[Track]:
     """People the pose analyzer should look at: armed, inside a forbidden zone with a pose rule.

     Everybody else is never sent to the second model, which keeps its cost near zero
     on a quiet night.
     """
     if not armed:
         return []
     with self._lock:
         zones = [
             self._zones[r.zone_id]
             for r in self._rules
             if r.type in POSE_RULE_TYPES and self._zones[r.zone_id].kind == "forbidden"
         ]
     if not zones:
         return []
     person_tracks = [t for t in tracks if t.label.strip().lower() == "person"]
     inside = {id(t) for zone_tracks in assign(person_tracks, zones).values() for t in zone_tracks}
     return [t for t in person_tracks if id(t) in inside]

 def check_camera_offline(self, now: float, *, armed: bool) -> RuleHit | None:
     """Check whether no frames have arrived for `offline_seconds` while armed."""
     with self._lock:
         if not armed:
             self._last_frame_at = None
             self._offline_triggered = False
             return None

         if self._last_frame_at is None:
             self._last_frame_at = now
             return None

         elapsed = now - self._last_frame_at
         if elapsed >= self._offline_seconds and not self._offline_triggered:
             self._offline_triggered = True
             return RuleHit(
                 zone_id=None,
                 zone_name=None,
                 rule_id=None,
                 rule_type="camera_offline",
                 severity="high",
                 people_count=0,
                 detail={"offline_seconds": round(elapsed, 1)},
             )
         return None
