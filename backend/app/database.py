"""SQLite storage using the standard library `sqlite3` (Repository pattern)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .schemas import (
 ArmingConfig,
 Incident,
 IncidentStatus,
 Rule,
 RuleIn,
 Severity,
 SourceConfig,
 Zone,
 ZoneIn,
)


class UnknownZoneError(ValueError):
 """Raised when a rule references a zone_id that does not exist."""


class Database:
 """Thread-safe SQLite connection wrapper."""

 def __init__(self, path: str | Path = "vigilo.db") -> None:
     self.path = str(path)
     self.lock = threading.RLock()
     self.conn = sqlite3.connect(self.path, check_same_thread=False)
     self.conn.row_factory = sqlite3.Row
     self._init_schema()

 def _init_schema(self) -> None:
     with self.lock:
         self.conn.execute("PRAGMA foreign_keys = ON;")
         self.conn.executescript(
             """
             CREATE TABLE IF NOT EXISTS zones (
                 id TEXT PRIMARY KEY,
                 name TEXT NOT NULL,
                 kind TEXT NOT NULL,
                 rect TEXT NOT NULL,
                 polygon TEXT NOT NULL
             );

             CREATE TABLE IF NOT EXISTS rules (
                 id TEXT PRIMARY KEY,
                 zone_id TEXT NOT NULL REFERENCES zones(id) ON DELETE CASCADE,
                 type TEXT NOT NULL,
                 seconds REAL NOT NULL,
                 min_people INTEGER,
                 entries INTEGER,
                 window_seconds REAL,
                 severity TEXT NOT NULL,
                 enabled INTEGER NOT NULL
             );

             CREATE TABLE IF NOT EXISTS settings (
                 key TEXT PRIMARY KEY,
                 value TEXT NOT NULL
             );

             CREATE TABLE IF NOT EXISTS incidents (
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 opened_at TEXT NOT NULL,
                 zone_id TEXT,
                 zone_name TEXT,
                 rule_types TEXT NOT NULL,
                 severity TEXT NOT NULL,
                 status TEXT NOT NULL,
                 people_count INTEGER NOT NULL,
                 snapshot_path TEXT,
                 description TEXT
             );
             """
         )
         # Databases created before the description column get it here.
         columns = {row[1] for row in self.conn.execute("PRAGMA table_info(incidents)")}
         if "description" not in columns:
             self.conn.execute("ALTER TABLE incidents ADD COLUMN description TEXT")
         self.conn.commit()

 def close(self) -> None:
     with self.lock:
         self.conn.close()


class ZoneRepository:
 def __init__(self, db: Database) -> None:
     self._db = db

 @staticmethod
 def _row_to_zone(row: sqlite3.Row) -> Zone:
     rect_raw = json.loads(row["rect"])
     poly_raw = json.loads(row["polygon"])
     return Zone(
         id=row["id"],
         name=row["name"],
         kind=row["kind"],
         rect=(float(rect_raw[0]), float(rect_raw[1]), float(rect_raw[2]), float(rect_raw[3])),
         polygon=[(float(p[0]), float(p[1])) for p in poly_raw],
     )

 def list_all(self) -> list[Zone]:
     with self._db.lock:
         rows = self._db.conn.execute("SELECT * FROM zones ORDER BY rowid ASC").fetchall()
         return [self._row_to_zone(row) for row in rows]

 def get(self, zone_id: str) -> Zone | None:
     with self._db.lock:
         row = self._db.conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
         return self._row_to_zone(row) if row is not None else None

 def add(self, zone: ZoneIn) -> Zone:
     assert zone.rect is not None and zone.polygon is not None
     zone_id = f"z-{uuid.uuid4().hex[:8]}"
     with self._db.lock:
         self._db.conn.execute(
             "INSERT INTO zones (id, name, kind, rect, polygon) VALUES (?, ?, ?, ?, ?)",
             (zone_id, zone.name, zone.kind, json.dumps(list(zone.rect)), json.dumps(zone.polygon)),
         )
         self._db.conn.commit()
     return Zone(id=zone_id, name=zone.name, kind=zone.kind, rect=zone.rect, polygon=zone.polygon)

 def delete(self, zone_id: str) -> bool:
     with self._db.lock:
         self._db.conn.execute("PRAGMA foreign_keys = ON;")
         cur = self._db.conn.execute("DELETE FROM zones WHERE id = ?", (zone_id,))
         self._db.conn.commit()
         return cur.rowcount > 0


class RuleRepository:
 def __init__(self, db: Database) -> None:
     self._db = db

 @staticmethod
 def _row_to_rule(row: sqlite3.Row) -> Rule:
     return Rule(
         id=row["id"],
         zone_id=row["zone_id"],
         type=row["type"],
         seconds=float(row["seconds"]),
         min_people=row["min_people"],
         entries=row["entries"],
         window_seconds=row["window_seconds"],
         severity=row["severity"],
         enabled=bool(row["enabled"]),
     )

 def _ensure_zone_exists(self, zone_id: str) -> None:
     row = self._db.conn.execute("SELECT 1 FROM zones WHERE id = ?", (zone_id,)).fetchone()
     if row is None:
         raise UnknownZoneError(zone_id)

 def list_all(self) -> list[Rule]:
     with self._db.lock:
         rows = self._db.conn.execute("SELECT * FROM rules ORDER BY rowid ASC").fetchall()
         return [self._row_to_rule(row) for row in rows]

 def get(self, rule_id: str) -> Rule | None:
     with self._db.lock:
         row = self._db.conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
         return self._row_to_rule(row) if row is not None else None

 def add(self, rule: RuleIn) -> Rule:
     with self._db.lock:
         self._ensure_zone_exists(rule.zone_id)
         rule_id = f"r-{uuid.uuid4().hex[:8]}"
         self._db.conn.execute(
             """
             INSERT INTO rules (id, zone_id, type, seconds, min_people, entries, window_seconds, severity, enabled)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
             """,
             (
                 rule_id,
                 rule.zone_id,
                 rule.type,
                 rule.seconds,
                 rule.min_people,
                 rule.entries,
                 rule.window_seconds,
                 rule.severity,
                 int(rule.enabled),
             ),
         )
         self._db.conn.commit()
     return Rule(id=rule_id, **rule.model_dump())

 def update(self, rule_id: str, patch: dict[str, Any]) -> Rule | None:
     with self._db.lock:
         existing = self.get(rule_id)
         if existing is None:
             return None
         merged_data = existing.model_dump(exclude={"id"})
         merged_data.update(patch)
         validated = RuleIn.model_validate(merged_data)
         self._ensure_zone_exists(validated.zone_id)
         self._db.conn.execute(
             """
             UPDATE rules
             SET zone_id = ?, type = ?, seconds = ?, min_people = ?, entries = ?,
                 window_seconds = ?, severity = ?, enabled = ?
             WHERE id = ?
             """,
             (
                 validated.zone_id,
                 validated.type,
                 validated.seconds,
                 validated.min_people,
                 validated.entries,
                 validated.window_seconds,
                 validated.severity,
                 int(validated.enabled),
                 rule_id,
             ),
         )
         self._db.conn.commit()
         return Rule(id=rule_id, **validated.model_dump())

 def delete(self, rule_id: str) -> bool:
     with self._db.lock:
         cur = self._db.conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
         self._db.conn.commit()
         return cur.rowcount > 0


class SettingsRepository:
 def __init__(self, db: Database) -> None:
     self._db = db

 def _get_raw(self, key: str) -> str | None:
     with self._db.lock:
         row = self._db.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
         return str(row["value"]) if row is not None else None

 def _set_raw(self, key: str, value: str) -> None:
     with self._db.lock:
         self._db.conn.execute(
             "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
             (key, value),
         )
         self._db.conn.commit()

 def get_arming(self) -> ArmingConfig:
     raw = self._get_raw("arming")
     if raw is None:
         return ArmingConfig()
     return ArmingConfig.model_validate_json(raw)

 def set_arming(self, config: ArmingConfig) -> ArmingConfig:
     self._set_raw("arming", config.model_dump_json())
     return config

 def get_source(self) -> SourceConfig | None:
     raw = self._get_raw("source")
     if raw is None:
         return None
     return SourceConfig.model_validate_json(raw)

 def set_source(self, config: SourceConfig) -> SourceConfig:
     self._set_raw("source", config.model_dump_json())
     return config


class IncidentRepository:
 def __init__(self, db: Database) -> None:
     self._db = db

 @staticmethod
 def _row_to_incident(row: sqlite3.Row) -> Incident:
     incident_id = int(row["id"])
     snap_path = row["snapshot_path"]
     return Incident(
         id=incident_id,
         opened_at=datetime.fromisoformat(row["opened_at"]),
         zone_id=row["zone_id"],
         zone_name=row["zone_name"],
         rule_types=list(json.loads(row["rule_types"])),
         severity=row["severity"],
         status=row["status"],
         people_count=int(row["people_count"]),
         snapshot_url=f"/api/incidents/{incident_id}/snapshot" if snap_path else None,
         description=row["description"],
     )

 def create(
     self,
     *,
     opened_at: datetime,
     zone_id: str | None,
     zone_name: str | None,
     rule_types: list[str],
     severity: Severity,
     status: IncidentStatus,
     people_count: int,
     snapshot_path: str | None = None,
 ) -> Incident:
     with self._db.lock:
         cur = self._db.conn.execute(
             """
             INSERT INTO incidents (opened_at, zone_id, zone_name, rule_types, severity, status, people_count, snapshot_path)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?)
             """,
             (
                 opened_at.isoformat(),
                 zone_id,
                 zone_name,
                 json.dumps(rule_types),
                 severity,
                 status,
                 people_count,
                 snapshot_path,
             ),
         )
         self._db.conn.commit()
         assert cur.lastrowid is not None
         created = self.get(int(cur.lastrowid))
         assert created is not None
         return created

 def get(self, incident_id: int) -> Incident | None:
     with self._db.lock:
         row = self._db.conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
         return self._row_to_incident(row) if row is not None else None

 def get_snapshot_path(self, incident_id: int) -> str | None:
     with self._db.lock:
         row = self._db.conn.execute(
             "SELECT snapshot_path FROM incidents WHERE id = ?", (incident_id,)
         ).fetchone()
         if row is None or row["snapshot_path"] is None:
             return None
         return str(row["snapshot_path"])

 def set_snapshot_path(self, incident_id: int, snapshot_path: str | None) -> Incident | None:
     with self._db.lock:
         self._db.conn.execute(
             "UPDATE incidents SET snapshot_path = ? WHERE id = ?",
             (snapshot_path, incident_id),
         )
         self._db.conn.commit()
         return self.get(incident_id)

 def set_description(self, incident_id: int, description: str) -> Incident | None:
     with self._db.lock:
         self._db.conn.execute("UPDATE incidents SET description = ? WHERE id = ?", (description, incident_id))
         self._db.conn.commit()
         return self.get(incident_id)

 def update(
     self,
     incident_id: int,
     *,
     rule_types: list[str] | None = None,
     severity: Severity | None = None,
     status: IncidentStatus | None = None,
     people_count: int | None = None,
 ) -> Incident | None:
     with self._db.lock:
         row = self._db.conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
         if row is None:
             return None

         new_rules = json.dumps(rule_types) if rule_types is not None else row["rule_types"]
         new_severity = severity if severity is not None else row["severity"]
         new_status = status if status is not None else row["status"]
         new_people = people_count if people_count is not None else row["people_count"]

         self._db.conn.execute(
             """
             UPDATE incidents
             SET rule_types = ?, severity = ?, status = ?, people_count = ?
             WHERE id = ?
             """,
             (new_rules, new_severity, new_status, new_people, incident_id),
         )
         self._db.conn.commit()
         return self.get(incident_id)

 def recent(self, limit: int = 50) -> list[Incident]:
     with self._db.lock:
         rows = self._db.conn.execute(
             "SELECT * FROM incidents ORDER BY id DESC LIMIT ?",
             (limit,),
         ).fetchall()
         return [self._row_to_incident(row) for row in rows]
