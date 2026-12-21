"""Pydantic v2 data models and validation rules for Vigilo."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Point = tuple[float, float]
Box = tuple[float, float, float, float]

ZoneKind = Literal["normal", "forbidden"]
RuleType = Literal["loiter", "group", "repeated_entries", "intrusion", "crouching", "hands_high", "lying_still"]
# Rules that need body keypoints from the pose analyzer. Always low severity: no siren.
POSE_RULE_TYPES: frozenset[str] = frozenset({"crouching", "hands_high", "lying_still"})
# One COCO keypoint, normalized like boxes: (x, y, confidence).
Keypoint = tuple[float, float, float]
Severity = Literal["low", "high"]
IncidentStatus = Literal["open", "acknowledged", "false_alarm", "escalated", "closed"]
ArmingMode = Literal["schedule", "armed", "disarmed"]
SourceKind = Literal["rtsp", "file", "device"]


def normalize_label(label: str) -> str:
 return label.strip().lower()


def _rect_to_polygon(rect: Box) -> list[Point]:
 x, y, w, h = rect
 return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def _polygon_to_rect(polygon: list[Point]) -> Box:
 xs = [p[0] for p in polygon]
 ys = [p[1] for p in polygon]
 min_x, max_x = min(xs), max(xs)
 min_y, max_y = min(ys), max(ys)
 return (min_x, min_y, max_x - min_x, max_y - min_y)


class Detection(BaseModel):
 label: str = "person"
 confidence: float = Field(ge=0.0, le=1.0)
 box: Box
 track_id: int | None = None
 # 17 COCO keypoints, only for people the pose analyzer looked at; never stored.
 keypoints: list[Keypoint] | None = None


Track = Detection


class ZoneIn(BaseModel):
 name: str = Field(min_length=1)
 kind: ZoneKind = "normal"
 rect: Box | None = None
 polygon: list[Point] | None = None

 @model_validator(mode="after")
 def _validate_geometry(self) -> ZoneIn:
     if self.rect is None and self.polygon is None:
         raise ValueError("either rect or polygon must be provided")

     if self.rect is not None:
         x, y, w, h = self.rect
         if w <= 0 or h <= 0:
             raise ValueError("rect width and height must be positive")
         if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and x + w <= 1.0001 and y + h <= 1.0001):
             raise ValueError("rect coordinates must be normalized in [0, 1]")
         if self.polygon is None:
             self.polygon = _rect_to_polygon(self.rect)

     if self.polygon is not None:
         if len(self.polygon) < 3:
             raise ValueError("polygon must have at least 3 points")
         for px, py in self.polygon:
             if not (0.0 <= px <= 1.0 and 0.0 <= py <= 1.0):
                 raise ValueError("polygon coordinates must be normalized in [0, 1]")
         if self.rect is None:
             self.rect = _polygon_to_rect(self.polygon)

     return self


class Zone(ZoneIn):
 id: str


class RuleIn(BaseModel):
 zone_id: str
 type: RuleType
 seconds: float = Field(default=0.0, ge=0.0)
 min_people: int | None = Field(default=None, ge=2)
 entries: int | None = Field(default=None, ge=2)
 window_seconds: float | None = Field(default=None, gt=0.0)
 severity: Severity = "high"
 enabled: bool = True

 @model_validator(mode="after")
 def _validate_rule_params(self) -> RuleIn:
     if self.type == "group" and self.min_people is None:
         raise ValueError("min_people is required for group rules")
     if self.type == "repeated_entries" and (self.entries is None or self.window_seconds is None):
         raise ValueError("entries and window_seconds are required for repeated_entries rules")
     if self.type in POSE_RULE_TYPES and self.severity == "high":
         if "severity" in self.model_fields_set:
             raise ValueError(f"{self.type} rules are always low severity")
         self.severity = "low"
     return self


class Rule(RuleIn):
 id: str


class Incident(BaseModel):
 id: int
 opened_at: datetime
 zone_id: str | None
 zone_name: str | None
 rule_types: list[str]
 severity: Severity
 status: IncidentStatus
 people_count: int
 snapshot_url: str | None = None
 # Optional one-sentence Romanian description of what people do (VIGILO_DESCRIBE=1), never who they are.
 description: str | None = None


class SourceConfig(BaseModel):
 kind: SourceKind
 uri: str


class ArmingSchedule(BaseModel):
 start: str = "22:00"
 end: str = "07:00"


class ArmingConfig(BaseModel):
 mode: ArmingMode = "schedule"
 schedule: ArmingSchedule = Field(default_factory=ArmingSchedule)


class ArmingState(ArmingConfig):
 armed_now: bool
