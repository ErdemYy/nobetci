"""SQLite olay deposu. Zamanlar UTC (ISO-8601, 'Z' sonekli) saklanir.

Phase 1B: olaylar birden fazla video klibine (event_clips) sahip olabilir. Gecmise donuk
uyumlu migration: Phase 1A veritabani acilista otomatik yukseltilir, eski satirlar
`PHOTO_ONLY` durumuyla korunur.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

SCHEMA_VERSION = 4

# Kayit durumlari
RECORDING, FINALIZING = "RECORDING", "FINALIZING"
COMPLETED, FAILED, INTERRUPTED = "COMPLETED", "FAILED", "INTERRUPTED"
PHOTO_ONLY = "PHOTO_ONLY"  # Phase 1A kayitlari / video kaydi kapaliyken / manuel 3 MP
PLAYABLE_STATUSES = (COMPLETED, INTERRUPTED)
MANUAL_3MP = "manual_3mp"
PIR_MOTION = "pir_motion"

_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    detected_at   TEXT    NOT NULL,
    event_type    TEXT    NOT NULL,
    person_count  INTEGER NOT NULL,
    confidence    REAL    NOT NULL,
    photo_path    TEXT    NOT NULL,
    camera_source TEXT    NOT NULL,
    created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_detected_at ON events(detected_at DESC);
"""

_EVENT_COLUMNS = {
    "end_time": "TEXT",
    "duration_seconds": "REAL",
    "recording_status": f"TEXT NOT NULL DEFAULT '{PHOTO_ONLY}'",
    "video_size_bytes": "INTEGER NOT NULL DEFAULT 0",
    "updated_at": "TEXT",
    "error": "TEXT",
    "photo_width": "INTEGER",
    "photo_height": "INTEGER",
    "photo_size_bytes": "INTEGER NOT NULL DEFAULT 0",
    "raw_photo_path": "TEXT",
}

_CLIPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS event_clips (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id          INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    clip_index        INTEGER NOT NULL,
    video_path        TEXT,
    start_time        TEXT    NOT NULL,
    end_time          TEXT,
    duration_seconds  REAL,
    status            TEXT    NOT NULL,
    verified          INTEGER NOT NULL DEFAULT 0,
    file_size         INTEGER NOT NULL DEFAULT 0,
    fps               REAL,
    width             INTEGER,
    height            INTEGER,
    codec             TEXT,
    browser_playable  INTEGER NOT NULL DEFAULT 0,
    frames_written    INTEGER NOT NULL DEFAULT 0,
    frames_duplicated INTEGER NOT NULL DEFAULT 0,
    frames_dropped    INTEGER NOT NULL DEFAULT 0,
    error             TEXT,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clips_event ON event_clips(event_id, clip_index);
"""

_PIR_SCHEMA = """
CREATE TABLE IF NOT EXISTS pir_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at       TEXT    NOT NULL,
    ended_at         TEXT,
    duration_seconds REAL,
    device_event_id  INTEGER,
    gpio             INTEGER NOT NULL DEFAULT 13,
    source           TEXT    NOT NULL,
    yolo_person_seen INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pir_events_started ON pir_events(started_at DESC);
"""

_CLIP_UPDATABLE = {
    "video_path", "end_time", "duration_seconds", "status", "verified", "file_size", "fps", "width",
    "height", "codec", "browser_playable", "frames_written", "frames_duplicated", "frames_dropped",
    "error", "start_time",
}

# Olay durumu onceligi: en kotu/en acil durum kazanir.
_STATUS_PRIORITY = [RECORDING, FINALIZING, FAILED, INTERRUPTED, COMPLETED]


def to_utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("saat dilimsiz datetime kabul edilmez")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def from_utc_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def _now_iso() -> str:
    return to_utc_iso(datetime.now(timezone.utc))


def aggregate_status(clip_statuses: Iterable[str]) -> Optional[str]:
    present = set(clip_statuses)
    for st in _STATUS_PRIORITY:
        if st in present:
            return st
    return None


class EventStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(_BASE_SCHEMA)
            have = {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
            for col, decl in _EVENT_COLUMNS.items():
                if col not in have:
                    conn.execute(f"ALTER TABLE events ADD COLUMN {col} {decl}")
            conn.executescript(_CLIPS_SCHEMA)
            conn.executescript(_PIR_SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _connect(self) -> sqlite3.Connection:
        # Her cagri kendi baglantisini acar: thread'ler arasi paylasim sorunu olmaz.
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # ---------- olaylar ----------
    def add_event(self, *, detected_at: datetime, person_count: int, confidence: float,
                  photo_path: str, camera_source: str, event_type: str = "person") -> int:
        """Phase 1A uyumlu: yalniz fotograf olayi (video yok)."""
        return self.create_event(detected_at=detected_at, person_count=person_count,
                                 confidence=confidence, photo_path=photo_path,
                                 camera_source=camera_source, event_type=event_type,
                                 status=PHOTO_ONLY)

    def create_event(self, *, detected_at: datetime, person_count: int, confidence: float,
                     photo_path: str, camera_source: str, event_type: str = "person",
                     status: str = RECORDING, error: Optional[str] = None,
                     photo_width: Optional[int] = None, photo_height: Optional[int] = None,
                     photo_size_bytes: int = 0, raw_photo_path: Optional[str] = None) -> int:
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO events (detected_at, event_type, person_count, confidence, photo_path,"
                " camera_source, created_at, recording_status, updated_at, error,"
                " photo_width, photo_height, photo_size_bytes, raw_photo_path)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (to_utc_iso(detected_at), event_type, person_count, float(confidence), photo_path,
                 camera_source, now, status, now, error,
                 photo_width, photo_height, int(photo_size_bytes or 0), raw_photo_path),
            )
            return int(cur.lastrowid)

    def set_photo(self, event_id: int, photo_path: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE events SET photo_path=?, updated_at=? WHERE id=?",
                         (photo_path, _now_iso(), event_id))

    def bump_stats(self, event_id: int, person_count: int, confidence: float) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE events SET person_count=MAX(person_count,?), confidence=MAX(confidence,?),"
                " updated_at=? WHERE id=?", (person_count, float(confidence), _now_iso(), event_id))

    def set_event_status(self, event_id: int, status: str, error: Optional[str] = None) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE events SET recording_status=?, error=COALESCE(?, error),"
                         " updated_at=? WHERE id=?", (status, error, _now_iso(), event_id))

    _EVENT_SELECT = (
        "SELECT e.*, (SELECT COUNT(*) FROM event_clips c WHERE c.event_id = e.id) AS clip_count,"
        " (SELECT COUNT(*) FROM event_clips c WHERE c.event_id = e.id AND c.verified = 1"
        "  AND c.status IN ('COMPLETED','INTERRUPTED')) AS playable_clip_count FROM events e")

    def get_event(self, event_id: int) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            row = conn.execute(self._EVENT_SELECT + " WHERE e.id = ?", (event_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _filters(only_video: bool, since: Optional[datetime], until: Optional[datetime],
                 statuses: Optional[Iterable[str]], only_playable: bool = False, only_photo: bool = False):
        cond: List[str] = []
        args: List[Any] = []
        if only_photo:
            cond.append("e.photo_path != ''")
        if only_video:
            cond.append("EXISTS (SELECT 1 FROM event_clips c WHERE c.event_id = e.id)")
        if only_playable:
            cond.append("EXISTS (SELECT 1 FROM event_clips c WHERE c.event_id = e.id AND c.verified = 1"
                        " AND c.status IN ('COMPLETED','INTERRUPTED'))")
        if since is not None:
            cond.append("e.detected_at >= ?")
            args.append(to_utc_iso(since))
        if until is not None:
            cond.append("e.detected_at < ?")
            args.append(to_utc_iso(until))
        sts = [s for s in (statuses or [])]
        if sts:
            cond.append("e.recording_status IN (%s)" % ",".join("?" * len(sts)))
            args.extend(sts)
        return (" WHERE " + " AND ".join(cond)) if cond else "", args

    def list_events(self, limit: int = 50, offset: int = 0, only_video: bool = False,
                    since: Optional[datetime] = None, until: Optional[datetime] = None,
                    statuses: Optional[Iterable[str]] = None, oldest_first: bool = False,
                    only_playable: bool = False, only_photo: bool = False) -> List[Dict[str, Any]]:
        where, args = self._filters(only_video, since, until, statuses, only_playable, only_photo)
        order = "ASC" if oldest_first else "DESC"
        with closing(self._connect()) as conn:
            rows = conn.execute(
                self._EVENT_SELECT + where + f" ORDER BY e.detected_at {order}, e.id {order} LIMIT ? OFFSET ?",
                (*args, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def count_events(self, only_video: bool = False, since: Optional[datetime] = None,
                     until: Optional[datetime] = None, statuses: Optional[Iterable[str]] = None,
                     only_playable: bool = False, only_photo: bool = False) -> int:
        where, args = self._filters(only_video, since, until, statuses, only_playable, only_photo)
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM events e" + where, args).fetchone()[0])

    def timeline(self, now_utc: datetime, hours: int = 24, bucket_hours: int = 1) -> List[Dict[str, Any]]:
        """Son `hours` saati `bucket_hours`'luk kovalara boler (kova 0 = en eski). Gercek olay sayilari."""
        start = now_utc - timedelta(hours=hours)
        n = max(1, hours // bucket_hours)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT e.detected_at, e.recording_status, e.person_count FROM events e"
                " WHERE e.detected_at >= ? AND e.detected_at <= ?", (to_utc_iso(start), to_utc_iso(now_utc))
            ).fetchall()
        buckets = [{"start": to_utc_iso(start + timedelta(hours=i * bucket_hours)), "count": 0, "failed": 0, "max_persons": 0}
                   for i in range(n)]
        for r in rows:
            idx = int((from_utc_iso(r["detected_at"]) - start).total_seconds() // (3600 * bucket_hours))
            if 0 <= idx < n:
                b = buckets[idx]
                b["count"] += 1
                b["failed"] += 1 if r["recording_status"] == FAILED else 0
                b["max_persons"] = max(b["max_persons"], int(r["person_count"]))
        return buckets

    def last_event_time(self) -> Optional[str]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT MAX(detected_at) FROM events").fetchone()
        return row[0] if row and row[0] else None

    def count_total(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    def count_between(self, start_utc: datetime, end_utc: datetime) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute(
                "SELECT COUNT(*) FROM events WHERE detected_at >= ? AND detected_at < ?",
                (to_utc_iso(start_utc), to_utc_iso(end_utc)),
            ).fetchone()[0])

    def count_by_status(self) -> Dict[str, int]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT recording_status, COUNT(*) n FROM events GROUP BY recording_status").fetchall()
        return {r[0]: r[1] for r in rows}

    # ---------- klipler ----------
    def add_clip(self, *, event_id: int, clip_index: int, video_path: Optional[str],
                 start_time: datetime, fps: Optional[float] = None, width: Optional[int] = None,
                 height: Optional[int] = None, codec: Optional[str] = None,
                 status: str = RECORDING, error: Optional[str] = None) -> int:
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO event_clips (event_id, clip_index, video_path, start_time, status, fps,"
                " width, height, codec, error, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, clip_index, video_path, to_utc_iso(start_time), status, fps, width, height,
                 codec, error, now, now))
            return int(cur.lastrowid)

    def update_clip(self, clip_id: int, **fields: Any) -> None:
        bad = set(fields) - _CLIP_UPDATABLE
        if bad:
            raise ValueError(f"guncellenemez alan(lar): {sorted(bad)}")
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        with closing(self._connect()) as conn, conn:
            conn.execute(f"UPDATE event_clips SET {cols}, updated_at=? WHERE id=?",
                         (*fields.values(), _now_iso(), clip_id))

    def get_clip(self, clip_id: int) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM event_clips WHERE id = ?", (clip_id,)).fetchone()
        return dict(row) if row else None

    def get_clips(self, event_id: int) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM event_clips WHERE event_id = ? ORDER BY clip_index",
                                (event_id,)).fetchall()
        return [dict(r) for r in rows]

    def list_clips(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT c.*, e.person_count AS event_person_count, e.confidence AS event_confidence"
                " FROM event_clips c JOIN events e ON e.id = c.event_id"
                " ORDER BY c.start_time DESC, c.id DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def count_clips(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM event_clips").fetchone()[0])

    def refresh_event(self, event_id: int) -> Optional[str]:
        """Klip durumlarindan olayin durum/sure/boyut/bitis bilgisini yeniden hesaplar."""
        with closing(self._connect()) as conn, conn:
            ev = conn.execute("SELECT detected_at FROM events WHERE id=?", (event_id,)).fetchone()
            clips = conn.execute("SELECT * FROM event_clips WHERE event_id=?", (event_id,)).fetchall()
            if ev is None or not clips:
                return None
            status = aggregate_status(c["status"] for c in clips)
            ends = [c["end_time"] for c in clips if c["end_time"]]
            end = max(ends) if ends and status not in (RECORDING, FINALIZING) else None
            duration = None
            if end:
                duration = round((from_utc_iso(end) - from_utc_iso(ev["detected_at"])).total_seconds(), 3)
            size = sum(int(c["file_size"] or 0) for c in clips)
            err = next((c["error"] for c in clips if c["error"]), None)
            conn.execute(
                "UPDATE events SET recording_status=?, end_time=?, duration_seconds=?,"
                " video_size_bytes=?, error=?, updated_at=? WHERE id=?",
                (status, end, duration, size, err, _now_iso(), event_id))
            return status

    def unfinished_clips(self) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM event_clips WHERE status IN (?,?)",
                                (RECORDING, FINALIZING)).fetchall()
        return [dict(r) for r in rows]

    # ---------- PIR hareket olaylari (YOLO insan olaylarindan ayri tablo) ----------
    def add_pir_event(
        self,
        *,
        started_at: datetime,
        device_event_id: Optional[int],
        gpio: int,
        source: str,
        yolo_person_seen: bool = False,
    ) -> int:
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO pir_events (started_at, device_event_id, gpio, source, yolo_person_seen, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (to_utc_iso(started_at), device_event_id, int(gpio), source, 1 if yolo_person_seen else 0, now),
            )
            return int(cur.lastrowid)

    def finish_pir_event(self, pir_event_id: int, *, ended_at: datetime, duration_seconds: float) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE pir_events SET ended_at=?, duration_seconds=? WHERE id=?",
                (to_utc_iso(ended_at), max(0.0, float(duration_seconds)), int(pir_event_id)),
            )

    def list_pir_events(self, limit: int = 30, offset: int = 0) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM pir_events ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
                (int(limit), int(offset)),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["yolo_person_seen"] = bool(d.get("yolo_person_seen"))
            out.append(d)
        return out

    def count_pir_total(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM pir_events").fetchone()[0])

    def count_pir_between(self, start: datetime, end: datetime) -> int:
        with closing(self._connect()) as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM pir_events WHERE started_at >= ? AND started_at < ?",
                    (to_utc_iso(start), to_utc_iso(end)),
                ).fetchone()[0]
            )

    def last_pir_event_time(self) -> Optional[str]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT started_at FROM pir_events ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
        return row["started_at"] if row else None
