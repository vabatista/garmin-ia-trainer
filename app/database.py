from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from app.config import settings
from app.schemas import AthleteProfile


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with row_factory enabled."""
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create database tables if they do not exist."""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS athlete_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS activities (
                activity_id TEXT PRIMARY KEY,
                start_time TEXT NOT NULL,
                date TEXT NOT NULL,
                name TEXT,
                activity_type TEXT,
                distance_m REAL,
                duration_s REAL,
                avg_hr REAL,
                max_hr REAL,
                avg_pace_sec_km REAL,
                avg_cadence REAL,
                elevation_gain REAL,
                aerobic_te REAL,
                anaerobic_te REAL,
                raw_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS health_daily (
                date TEXT PRIMARY KEY,
                sleep_seconds REAL,
                sleep_score REAL,
                hrv_last_night REAL,
                hrv_status TEXT,
                resting_hr REAL,
                body_battery_high REAL,
                body_battery_low REAL,
                training_readiness REAL,
                vo2_max REAL,
                raw_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS planned_workouts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                name TEXT NOT NULL,
                workout_type TEXT NOT NULL,
                rationale TEXT NOT NULL,
                control_summary TEXT NOT NULL,
                estimated_duration_min INTEGER NOT NULL,
                estimated_distance_km REAL NOT NULL,
                steps_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                garmin_workout_id TEXT,
                garmin_schedule_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                proposed_workout_ids_json TEXT,
                model_used TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_garmin_deletions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                garmin_workout_id TEXT,
                garmin_schedule_id TEXT,
                created_at TEXT NOT NULL
            );
            """
        )

        # Ensure default profile exists
        row = conn.execute("SELECT id FROM athlete_profile WHERE id = 1").fetchone()
        if not row:
            now = datetime.utcnow().isoformat()
            conn.execute(
                "INSERT INTO athlete_profile (id, data_json, updated_at) VALUES (1, ?, ?)",
                (AthleteProfile().model_dump_json(), now),
            )


def get_profile() -> AthleteProfile:
    with get_conn() as conn:
        row = conn.execute("SELECT data_json FROM athlete_profile WHERE id = 1").fetchone()
        if not row:
            return AthleteProfile()
        return AthleteProfile.model_validate_json(row["data_json"])


def save_profile(profile: AthleteProfile) -> AthleteProfile:
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO athlete_profile (id, data_json, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at
            """,
            (profile.model_dump_json(), now),
        )
    return profile


def upsert_activities(items: list[dict[str, Any]]) -> int:
    count = 0
    with get_conn() as conn:
        for act in items:
            conn.execute(
                """
                INSERT INTO activities (
                    activity_id, start_time, date, name, activity_type,
                    distance_m, duration_s, avg_hr, max_hr, avg_pace_sec_km,
                    avg_cadence, elevation_gain, aerobic_te, anaerobic_te, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(activity_id) DO UPDATE SET
                    name = excluded.name,
                    distance_m = excluded.distance_m,
                    duration_s = excluded.duration_s,
                    avg_hr = excluded.avg_hr,
                    max_hr = excluded.max_hr,
                    avg_pace_sec_km = excluded.avg_pace_sec_km,
                    avg_cadence = excluded.avg_cadence,
                    elevation_gain = excluded.elevation_gain,
                    aerobic_te = excluded.aerobic_te,
                    anaerobic_te = excluded.anaerobic_te,
                    raw_json = excluded.raw_json
                """,
                (
                    str(act["activity_id"]),
                    act["start_time"],
                    act["date"],
                    act.get("name"),
                    act.get("activity_type"),
                    act.get("distance_m"),
                    act.get("duration_s"),
                    act.get("avg_hr"),
                    act.get("max_hr"),
                    act.get("avg_pace_sec_km"),
                    act.get("avg_cadence"),
                    act.get("elevation_gain"),
                    act.get("aerobic_te"),
                    act.get("anaerobic_te"),
                    json.dumps(act.get("raw", {})),
                ),
            )
            count += 1
    return count


def delete_activities_removed_from_garmin(
    fetched_ids: set[str],
    oldest_date: str | None,
    full_history_fetched: bool,
) -> int:
    """Remove local activities that were deleted on Garmin within the fetched window."""
    with get_conn() as conn:
        if full_history_fetched:
            if not fetched_ids:
                cur = conn.execute("DELETE FROM activities")
                return cur.rowcount
            placeholders = ",".join("?" for _ in fetched_ids)
            cur = conn.execute(
                f"DELETE FROM activities WHERE activity_id NOT IN ({placeholders})",
                tuple(fetched_ids),
            )
            return cur.rowcount

        if not oldest_date:
            return 0

        if not fetched_ids:
            cur = conn.execute("DELETE FROM activities WHERE date > ?", (oldest_date,))
            return cur.rowcount

        placeholders = ",".join("?" for _ in fetched_ids)
        cur = conn.execute(
            f"DELETE FROM activities WHERE date > ? AND activity_id NOT IN ({placeholders})",
            (oldest_date, *fetched_ids),
        )
        return cur.rowcount


def upsert_health_daily(metrics: dict[str, Any]) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO health_daily (
                date, sleep_seconds, sleep_score, hrv_last_night, hrv_status,
                resting_hr, body_battery_high, body_battery_low,
                training_readiness, vo2_max, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                sleep_seconds = COALESCE(excluded.sleep_seconds, sleep_seconds),
                sleep_score = COALESCE(excluded.sleep_score, sleep_score),
                hrv_last_night = COALESCE(excluded.hrv_last_night, hrv_last_night),
                hrv_status = COALESCE(excluded.hrv_status, hrv_status),
                resting_hr = COALESCE(excluded.resting_hr, resting_hr),
                body_battery_high = COALESCE(excluded.body_battery_high, body_battery_high),
                body_battery_low = COALESCE(excluded.body_battery_low, body_battery_low),
                training_readiness = COALESCE(excluded.training_readiness, training_readiness),
                vo2_max = COALESCE(excluded.vo2_max, vo2_max),
                raw_json = excluded.raw_json
            """,
            (
                metrics["date"],
                metrics.get("sleep_seconds"),
                metrics.get("sleep_score"),
                metrics.get("hrv_last_night"),
                metrics.get("hrv_status"),
                metrics.get("resting_hr"),
                metrics.get("body_battery_high"),
                metrics.get("body_battery_low"),
                metrics.get("training_readiness"),
                metrics.get("vo2_max"),
                json.dumps(metrics.get("raw", {})),
            ),
        )


def _extract_run_only_metrics(raw_json_str: str | None, fallback_dist: float | None, fallback_dur: float | None, fallback_pace: float | None) -> dict[str, float | None]:
    """Extract running-only metrics from Garmin splitSummaries (RWD_RUN, falling back to INTERVAL_ACTIVE)."""
    if raw_json_str:
        try:
            raw = json.loads(raw_json_str)
            summaries = raw.get("splitSummaries") or []
            for target_type in ("RWD_RUN", "INTERVAL_ACTIVE"):
                for s in summaries:
                    if isinstance(s, dict) and s.get("splitType") == target_type:
                        dist = float(s.get("distance") or 0.0)
                        dur = float(s.get("duration") or 0.0)
                        avg_speed = float(s.get("averageSpeed") or 0.0)
                        pace = (1000.0 / avg_speed) if avg_speed > 0 else ((dur / (dist / 1000.0)) if dist > 10 and dur > 0 else fallback_pace)
                        if dist > 0 and dur > 0:
                            return {
                                "run_distance_m": dist,
                                "run_duration_s": dur,
                                "run_pace_sec_km": pace,
                            }
        except Exception:
            pass

    return {
        "run_distance_m": fallback_dist,
        "run_duration_s": fallback_dur,
        "run_pace_sec_km": fallback_pace,
    }


def list_activities(limit: int = 30) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT activity_id, start_time, date, name, activity_type,
                   distance_m, duration_s, avg_hr, max_hr, avg_pace_sec_km,
                   avg_cadence, elevation_gain, aerobic_te, anaerobic_te, raw_json
            FROM activities
            ORDER BY start_time DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            raw_str = d.pop("raw_json", None)
            d.update(
                _extract_run_only_metrics(
                    raw_str,
                    d.get("distance_m"),
                    d.get("duration_s"),
                    d.get("avg_pace_sec_km"),
                )
            )
            result.append(d)
        return result


def list_health_daily(limit: int = 14) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT date, sleep_seconds, sleep_score, hrv_last_night, hrv_status,
                   resting_hr, body_battery_high, body_battery_low,
                   training_readiness, vo2_max
            FROM health_daily
            ORDER BY date DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def save_planned_workouts(workouts: list[dict[str, Any]], status: str = "draft") -> list[dict[str, Any]]:
    """Save proposed workouts, updating/replacing any existing workout on the same date to avoid duplicates."""
    now = datetime.utcnow().isoformat()
    saved: list[dict[str, Any]] = []
    with get_conn() as conn:
        for w in workouts:
            existing_rows = conn.execute(
                "SELECT * FROM planned_workouts WHERE date = ? ORDER BY id ASC",
                (w["date"],),
            ).fetchall()

            if existing_rows:
                # Prefer keeping a row that already has Garmin IDs (synced or previously synced draft)
                # so its Garmin workout/schedule is properly cleaned up on the next push.
                synced_rows = [r for r in existing_rows if r["status"] == "synced"]
                garmin_linked_rows = [
                    r for r in existing_rows
                    if r["garmin_workout_id"] or r["garmin_schedule_id"]
                ]
                if synced_rows:
                    target_row = synced_rows[0]
                elif garmin_linked_rows:
                    target_row = garmin_linked_rows[0]
                else:
                    target_row = existing_rows[0]
                target_id = target_row["id"]

                # Remove any other duplicate rows on this date, queueing their Garmin IDs for cleanup
                for r in existing_rows:
                    if r["id"] != target_id:
                        if r["garmin_workout_id"] or r["garmin_schedule_id"]:
                            _enqueue_garmin_deletion_conn(
                                conn,
                                r["garmin_workout_id"],
                                r["garmin_schedule_id"],
                                now,
                            )
                        conn.execute("DELETE FROM planned_workouts WHERE id = ?", (r["id"],))

                conn.execute(
                    """
                    UPDATE planned_workouts
                    SET name = ?,
                        workout_type = ?,
                        rationale = ?,
                        control_summary = ?,
                        estimated_duration_min = ?,
                        estimated_distance_km = ?,
                        steps_json = ?,
                        status = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        w["name"],
                        w["workout_type"],
                        w["rationale"],
                        w["control_summary"],
                        w["estimated_duration_min"],
                        w["estimated_distance_km"],
                        json.dumps(w["steps"]),
                        status,
                        now,
                        target_id,
                    ),
                )
                row = conn.execute("SELECT * FROM planned_workouts WHERE id = ?", (target_id,)).fetchone()
                saved.append(_hydrate_planned_row(row))
            else:
                cur = conn.execute(
                    """
                    INSERT INTO planned_workouts (
                        date, name, workout_type, rationale, control_summary,
                        estimated_duration_min, estimated_distance_km, steps_json,
                        status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        w["date"],
                        w["name"],
                        w["workout_type"],
                        w["rationale"],
                        w["control_summary"],
                        w["estimated_duration_min"],
                        w["estimated_distance_km"],
                        json.dumps(w["steps"]),
                        status,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM planned_workouts WHERE id = ?", (cur.lastrowid,)).fetchone()
                saved.append(_hydrate_planned_row(row))
    return saved


def _hydrate_planned_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["steps"] = json.loads(d.pop("steps_json"))
    return d


def list_planned_workouts() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM planned_workouts ORDER BY date ASC, id ASC"
        ).fetchall()
        return [_hydrate_planned_row(r) for r in rows]


def get_planned_workout(workout_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM planned_workouts WHERE id = ?", (workout_id,)).fetchone()
        return _hydrate_planned_row(row) if row else None


def get_synced_workouts_on_date(date_str: str, exclude_id: int | None = None) -> list[dict[str, Any]]:
    with get_conn() as conn:
        if exclude_id is not None:
            rows = conn.execute(
                "SELECT * FROM planned_workouts WHERE date = ? AND status = 'synced' AND id != ?",
                (date_str, exclude_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM planned_workouts WHERE date = ? AND status = 'synced'",
                (date_str,),
            ).fetchall()
        return [_hydrate_planned_row(r) for r in rows]


def mark_workout_synced(workout_id: int, garmin_workout_id: str, garmin_schedule_id: str | None) -> None:
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE planned_workouts
            SET status = 'synced',
                garmin_workout_id = ?,
                garmin_schedule_id = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (garmin_workout_id, garmin_schedule_id, now, workout_id),
        )


def delete_planned_workout(workout_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM planned_workouts WHERE id = ?", (workout_id,))


def update_planned_workout_date(
    workout_id: int,
    new_date: str,
    garmin_schedule_id: str | None = None,
    keep_existing_schedule_id: bool = True,
) -> None:
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        if keep_existing_schedule_id:
            conn.execute(
                "UPDATE planned_workouts SET date = ?, updated_at = ? WHERE id = ?",
                (new_date, now, workout_id),
            )
        else:
            conn.execute(
                """
                UPDATE planned_workouts
                SET date = ?, garmin_schedule_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_date, garmin_schedule_id, now, workout_id),
            )


def insert_synced_workout(
    workout: dict[str, Any],
    garmin_workout_id: str,
    garmin_schedule_id: str | None,
) -> dict[str, Any]:
    """Insert a workout imported from Garmin Connect without overwriting local drafts."""
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO planned_workouts (
                date, name, workout_type, rationale, control_summary,
                estimated_duration_min, estimated_distance_km, steps_json,
                status, garmin_workout_id, garmin_schedule_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'synced', ?, ?, ?, ?)
            """,
            (
                workout["date"],
                workout["name"],
                workout.get("workout_type", "easy"),
                workout.get("rationale", "Importado do Garmin Connect."),
                workout.get("control_summary", "Garmin Connect"),
                int(workout.get("estimated_duration_min", 30)),
                float(workout.get("estimated_distance_km", 0.0)),
                json.dumps(workout.get("steps", [])),
                garmin_workout_id,
                garmin_schedule_id,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM planned_workouts WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _hydrate_planned_row(row)


def _enqueue_garmin_deletion_conn(
    conn: sqlite3.Connection,
    garmin_workout_id: str | None,
    garmin_schedule_id: str | None,
    now: str | None = None,
) -> None:
    wk_id = str(garmin_workout_id).strip() if garmin_workout_id else None
    sched_id = str(garmin_schedule_id).strip() if garmin_schedule_id else None
    if not wk_id and not sched_id:
        return
    existing = conn.execute(
        """
        SELECT id FROM pending_garmin_deletions
        WHERE COALESCE(garmin_workout_id, '') = COALESCE(?, '')
          AND COALESCE(garmin_schedule_id, '') = COALESCE(?, '')
        """,
        (wk_id, sched_id),
    ).fetchone()
    if existing:
        return
    conn.execute(
        """
        INSERT INTO pending_garmin_deletions (garmin_workout_id, garmin_schedule_id, created_at)
        VALUES (?, ?, ?)
        """,
        (wk_id, sched_id, now or datetime.utcnow().isoformat()),
    )


def enqueue_garmin_deletion(
    garmin_workout_id: str | None,
    garmin_schedule_id: str | None,
) -> None:
    """Queue a Garmin workout/schedule ID pair for cleanup on next Garmin connection/sync."""
    with get_conn() as conn:
        _enqueue_garmin_deletion_conn(conn, garmin_workout_id, garmin_schedule_id)


def list_pending_garmin_deletions() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, garmin_workout_id, garmin_schedule_id, created_at FROM pending_garmin_deletions ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def remove_pending_garmin_deletion(deletion_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM pending_garmin_deletions WHERE id = ?", (deletion_id,))


def get_planned_workouts_by_date(date_str: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM planned_workouts WHERE date = ? ORDER BY id ASC",
            (date_str,),
        ).fetchall()
        return [_hydrate_planned_row(r) for r in rows]


def count_planned_workouts_by_garmin_workout_id(
    garmin_workout_id: str,
    exclude_id: int | None = None,
) -> int:
    with get_conn() as conn:
        if exclude_id is not None:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM planned_workouts WHERE garmin_workout_id = ? AND id != ?",
                (str(garmin_workout_id), exclude_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM planned_workouts WHERE garmin_workout_id = ?",
                (str(garmin_workout_id),),
            ).fetchone()
        return int(row["cnt"]) if row else 0


def update_synced_workout_from_garmin(
    workout_id: int,
    new_date: str,
    garmin_schedule_id: str | None,
    name: str | None = None,
    steps: list[dict[str, Any]] | None = None,
    estimated_duration_min: int | None = None,
    estimated_distance_km: float | None = None,
) -> None:
    """Update fields of a synced workout from Garmin Connect without duplicating records."""
    now = datetime.utcnow().isoformat()
    set_clauses = ["date = ?", "garmin_schedule_id = ?", "updated_at = ?"]
    params: list[Any] = [new_date, garmin_schedule_id, now]

    if name is not None:
        set_clauses.append("name = ?")
        params.append(name)
    if steps is not None:
        set_clauses.append("steps_json = ?")
        params.append(json.dumps(steps))
    if estimated_duration_min is not None:
        set_clauses.append("estimated_duration_min = ?")
        params.append(int(estimated_duration_min))
    if estimated_distance_km is not None:
        set_clauses.append("estimated_distance_km = ?")
        params.append(float(estimated_distance_km))

    params.append(workout_id)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE planned_workouts SET {', '.join(set_clauses)} WHERE id = ?",
            tuple(params),
        )


def add_chat_message(
    role: str,
    content: str,
    proposed_workout_ids: list[int] | None = None,
    model_used: str | None = None,
) -> dict[str, Any]:
    now = datetime.utcnow().isoformat()
    ids_json = json.dumps(proposed_workout_ids or [])
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO chat_messages (role, content, proposed_workout_ids_json, model_used, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (role, content, ids_json, model_used, now),
        )
        row = conn.execute("SELECT * FROM chat_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        d = dict(row)
        d["proposed_workout_ids"] = json.loads(d.pop("proposed_workout_ids_json") or "[]")
        return d


def list_chat_messages(limit: int = 40) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM chat_messages ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        result = []
        for r in reversed(rows):
            d = dict(r)
            d["proposed_workout_ids"] = json.loads(d.pop("proposed_workout_ids_json") or "[]")
            result.append(d)
        return result


def clear_chat_messages() -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM chat_messages")


def get_setting(key: str) -> str | None:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None


def set_setting(key: str, value: str) -> None:
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, now),
        )


def delete_setting(key: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))


def get_effective_gemini_api_key() -> str:
    """Return Gemini API key from local SQLite DB, falling back to .env if not set in DB."""
    db_key = get_setting("gemini_api_key")
    if db_key and db_key.strip():
        return db_key.strip()
    return (settings.gemini_api_key or "").strip()


def mask_api_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "•" * len(key)
    return f"{key[:5]}••••••{key[-5:]}"
