from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from garminconnect import Garmin

from app.config import settings
from app.database import (
    delete_activities_removed_from_garmin,
    delete_planned_workout,
    get_synced_workouts_on_date,
    insert_synced_workout,
    list_planned_workouts,
    mark_workout_synced,
    update_planned_workout_date,
    update_synced_workout_from_garmin,
    upsert_activities,
    upsert_health_daily,
)
from app.schemas import PlannedWorkoutDSL
from app.services.workout_compiler import compile_workout_to_garmin_dict, parse_garmin_workout_to_dsl_fields

logger = logging.getLogger(__name__)


class GarminService:
    """Manages Garmin Connect authentication (including MFA), data sync, and workout scheduling."""

    def __init__(self) -> None:
        self._client: Garmin | None = None
        self._pending_mfa_client: Garmin | None = None
        self._pending_mfa_state: Any = None
        self._try_restore_session()

    def _tokens_exist(self) -> bool:
        tdir = settings.garmin_tokens_dir
        return tdir.exists() and any(tdir.iterdir())

    def _try_restore_session(self) -> None:
        if not self._tokens_exist():
            return
        try:
            client = Garmin()
            client.login(tokenstore=str(settings.garmin_tokens_dir))
            self._client = client
            logger.info("Sessão Garmin restaurada com sucesso.")
        except Exception as exc:
            logger.warning("Não foi possível restaurar sessão Garmin salva: %s", exc)
            self._client = None

    def status(self) -> dict[str, Any]:
        return {
            "connected": self._client is not None,
            "mfa_pending": self._pending_mfa_client is not None,
            "display_name": getattr(self._client, "full_name", None) or getattr(self._client, "display_name", None),
        }

    def login(self, email: str, password: str) -> dict[str, Any]:
        client = Garmin(email=email, password=password, return_on_mfa=True)
        res_status, client_state = client.login()

        if res_status == "needs_mfa":
            self._pending_mfa_client = client
            self._pending_mfa_state = client_state
            return {"status": "needs_mfa", "message": "Código MFA enviado. Insira o código para concluir."}

        # In return_on_mfa=True mode, profile/settings may not be populated yet
        if not getattr(client, "full_name", None) and not getattr(client, "display_name", None):
            try:
                prof = client.client.connectapi("/userprofile-service/socialProfile")
                if isinstance(prof, dict):
                    client.display_name = prof.get("displayName", email)
                    client.full_name = prof.get("fullName", "")
            except Exception as exc:
                logger.warning("Perfil Garmin não carregado no login inicial: %s", exc)

        self._save_client_tokens(client)
        self._client = client
        self._pending_mfa_client = None
        self._pending_mfa_state = None
        return {
            "status": "connected",
            "display_name": getattr(client, "full_name", None) or getattr(client, "display_name", None) or email,
        }

    def complete_mfa(self, mfa_code: str) -> dict[str, Any]:
        if not self._pending_mfa_client:
            raise ValueError("Nenhuma autenticação MFA pendente.")

        client = self._pending_mfa_client
        client.resume_login(self._pending_mfa_state, mfa_code.strip())
        self._save_client_tokens(client)
        self._client = client
        self._pending_mfa_client = None
        self._pending_mfa_state = None
        return {
            "status": "connected",
            "display_name": getattr(client, "full_name", None) or getattr(client, "display_name", None),
        }

    def _save_client_tokens(self, client: Garmin) -> None:
        settings.garmin_tokens_dir.mkdir(parents=True, exist_ok=True)
        # garminconnect uses garth internally or tokenstore dump
        if hasattr(client, "garth") and hasattr(client.garth, "dump"):
            client.garth.dump(str(settings.garmin_tokens_dir))
        elif hasattr(client, "client") and hasattr(client.client, "dump"):
            client.client.dump(str(settings.garmin_tokens_dir))

    def logout(self) -> None:
        self._client = None
        self._pending_mfa_client = None
        self._pending_mfa_state = None
        if settings.garmin_tokens_dir.exists():
            for p in settings.garmin_tokens_dir.iterdir():
                if p.is_file():
                    p.unlink()

    def _require_client(self) -> Garmin:
        if self._client is None:
            self._try_restore_session()
        if self._client is None:
            raise RuntimeError("Garmin Connect não está conectado. Faça login primeiro.")
        return self._client

    def sync_from_garmin(self, activity_limit: int = 20, health_days: int = 7) -> dict[str, Any]:
        """Pull recent running activities and daily physiological metrics from Garmin Connect."""
        client = self._require_client()

        raw_activities = client.get_activities(0, activity_limit) or []
        parsed_activities: list[dict[str, Any]] = []
        all_raw_ids: set[str] = set()
        oldest_raw_date: str | None = None

        for act in raw_activities:
            raw_id = act.get("activityId")
            if raw_id is not None:
                all_raw_ids.add(str(raw_id))
            start_local = str(act.get("startTimeLocal") or act.get("startTimeGMT") or "")
            act_date = start_local[:10] if len(start_local) >= 10 else date.today().isoformat()
            if oldest_raw_date is None or act_date < oldest_raw_date:
                oldest_raw_date = act_date

            atype = (act.get("activityType") or {}).get("typeKey", "")
            if "running" not in atype.lower() and "trail" not in atype.lower() and "treadmill" not in atype.lower():
                continue

            dist_m = float(act.get("distance") or 0.0)
            dur_s = float(act.get("duration") or 0.0)
            avg_pace = (dur_s / (dist_m / 1000.0)) if dist_m > 10 and dur_s > 0 else None

            parsed_activities.append(
                {
                    "activity_id": raw_id,
                    "start_time": start_local,
                    "date": act_date,
                    "name": act.get("activityName") or "Corrida",
                    "activity_type": atype,
                    "distance_m": dist_m,
                    "duration_s": dur_s,
                    "avg_hr": act.get("averageHR"),
                    "max_hr": act.get("maxHR"),
                    "avg_pace_sec_km": avg_pace,
                    "avg_cadence": act.get("averageRunningCadenceInStepsPerMinute"),
                    "elevation_gain": act.get("elevationGain"),
                    "aerobic_te": act.get("aerobicTrainingEffect"),
                    "anaerobic_te": act.get("anaerobicTrainingEffect"),
                    "raw": act,
                }
            )

        activities_saved = upsert_activities(parsed_activities)
        activities_deleted = delete_activities_removed_from_garmin(
            all_raw_ids,
            oldest_raw_date,
            full_history_fetched=len(raw_activities) < activity_limit,
        )

        today = date.today()
        health_days_synced = 0
        for offset in range(health_days):
            d_str = (today - timedelta(days=offset)).isoformat()
            metrics = self._fetch_daily_health(client, d_str)
            upsert_health_daily(metrics)
            health_days_synced += 1

        cal_stats = self._sync_calendar_from_garmin(client, today)

        return {
            "activities_synced": activities_saved,
            "activities_deleted": activities_deleted,
            "health_days_synced": health_days_synced,
            "schedule_updated": cal_stats["updated"],
            "schedule_deleted": cal_stats["deleted"],
            "schedule_imported": cal_stats["imported"],
        }

    def _sync_scheduled_workouts_from_garmin(self, client: Garmin, today: date) -> int:
        """Backward-compatible wrapper returning updated workout count."""
        return self._sync_calendar_from_garmin(client, today)["updated"]

    @staticmethod
    def _is_running_sport(sport_key: str | None) -> bool:
        if not sport_key:
            return True
        sk = sport_key.lower()
        return "running" in sk or "trail" in sk or "treadmill" in sk or "track" in sk

    def _sync_calendar_from_garmin(self, client: Garmin, today: date) -> dict[str, int]:
        """Two-way calendar sync: update moved/renamed workouts, delete removed ones, and import new ones."""
        all_planned = list_planned_workouts()
        local_synced = [w for w in all_planned if w.get("status") == "synced"]

        prev_month_day = today.replace(day=1) - timedelta(days=1)
        next_month_day = today.replace(day=28) + timedelta(days=5)
        month_plus_2_day = next_month_day.replace(day=28) + timedelta(days=5)

        months_to_query: set[tuple[int, int]] = {
            (prev_month_day.year, prev_month_day.month),
            (today.year, today.month),
            (next_month_day.year, next_month_day.month),
            (month_plus_2_day.year, month_plus_2_day.month),
        }
        for w in local_synced:
            try:
                parts = w["date"].split("-")
                months_to_query.add((int(parts[0]), int(parts[1])))
            except Exception:
                pass

        by_schedule_id: dict[str, dict[str, Any]] = {}
        by_workout_id: dict[str, list[dict[str, Any]]] = {}
        calendar_entries: list[dict[str, Any]] = []
        queried_months_ok: set[tuple[int, int]] = set()

        for yr, mo in sorted(months_to_query):
            try:
                cal = client.get_scheduled_workouts(yr, mo) or {}
                queried_months_ok.add((yr, mo))
                items = cal.get("calendarItems") or []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if item.get("itemType") != "workout" and not item.get("workoutId"):
                        continue
                    item_date = str(item.get("date") or "")[:10]
                    sched_id = str(item.get("id") or "")
                    wk_id = str(item.get("workoutId") or "")
                    if not item_date:
                        continue
                    entry = {
                        "date": item_date,
                        "schedule_id": sched_id,
                        "workout_id": wk_id,
                        "title": str(item.get("title") or item.get("workoutName") or "").strip(),
                        "sport_type": str(item.get("sportTypeKey") or "").strip(),
                    }
                    calendar_entries.append(entry)
                    if sched_id:
                        by_schedule_id[sched_id] = entry
                    if wk_id:
                        by_workout_id.setdefault(wk_id, []).append(entry)
            except Exception as exc:
                logger.warning("Falha ao consultar calendário Garmin %s-%02d: %s", yr, mo, exc)

        updated_count = 0
        deleted_count = 0
        imported_count = 0
        matched_entries: set[tuple[str, str, str]] = set()

        for w in local_synced:
            sched_id = str(w.get("garmin_schedule_id") or "")
            wk_id = str(w.get("garmin_workout_id") or "")

            match = by_schedule_id.get(sched_id) if sched_id else None
            if not match and wk_id and wk_id in by_workout_id:
                # Garmin mobile/web often creates a new schedule_id when dragging/rescheduling an event
                for candidate in by_workout_id[wk_id]:
                    key = (candidate["schedule_id"], candidate["workout_id"], candidate["date"])
                    if key not in matched_entries:
                        match = candidate
                        break
                if not match:
                    match = by_workout_id[wk_id][0]

            if match:
                matched_entries.add((match["schedule_id"], match["workout_id"], match["date"]))
                new_date = match["date"]
                new_sched_id = match["schedule_id"] or None
                new_title = match["title"] or None
                title_changed = bool(new_title and new_title != w["name"])
                if new_date != w["date"] or (new_sched_id and new_sched_id != sched_id) or title_changed:
                    update_synced_workout_from_garmin(
                        w["id"],
                        new_date,
                        garmin_schedule_id=new_sched_id,
                        name=new_title if title_changed else None,
                    )
                    updated_count += 1
            else:
                # If the workout's month was queried without errors and it is gone from Garmin, delete locally
                try:
                    parts = w["date"].split("-")
                    w_ym = (int(parts[0]), int(parts[1]))
                except Exception:
                    w_ym = None
                if w_ym and w_ym in queried_months_ok:
                    delete_planned_workout(w["id"])
                    deleted_count += 1

        # Import workouts created/scheduled directly on Garmin Connect
        known_schedule_ids = {str(w.get("garmin_schedule_id") or "") for w in all_planned if w.get("garmin_schedule_id")}
        known_workout_ids = {str(w.get("garmin_workout_id") or "") for w in all_planned if w.get("garmin_workout_id")}

        for entry in calendar_entries:
            key = (entry["schedule_id"], entry["workout_id"], entry["date"])
            if key in matched_entries:
                continue
            if entry["schedule_id"] and entry["schedule_id"] in known_schedule_ids:
                continue
            if entry["workout_id"] and entry["workout_id"] in known_workout_ids:
                continue
            if not entry["workout_id"]:
                continue
            if not self._is_running_sport(entry.get("sport_type")):
                continue

            workout_fields: dict[str, Any] | None = None
            if hasattr(client, "get_workout_by_id"):
                try:
                    raw_wk = client.get_workout_by_id(entry["workout_id"]) or {}
                    sport_key = ((raw_wk.get("sportType") or {}).get("sportTypeKey") or "").strip()
                    if not self._is_running_sport(sport_key):
                        continue
                    workout_fields = parse_garmin_workout_to_dsl_fields(
                        raw_wk,
                        entry["date"],
                        fallback_title=entry["title"] or "Treino Garmin",
                    )
                except Exception as exc:
                    logger.warning("Falha ao buscar detalhes do treino Garmin %s: %s", entry["workout_id"], exc)

            if workout_fields is None:
                workout_fields = {
                    "date": entry["date"],
                    "name": entry["title"] or "Treino Garmin",
                    "workout_type": "easy",
                    "rationale": "Importado do calendário do Garmin Connect.",
                    "control_summary": "Garmin Connect",
                    "estimated_duration_min": 30,
                    "estimated_distance_km": 0.0,
                    "steps": [],
                }

            insert_synced_workout(
                workout_fields,
                garmin_workout_id=entry["workout_id"],
                garmin_schedule_id=entry["schedule_id"] or None,
            )
            if entry["schedule_id"]:
                known_schedule_ids.add(entry["schedule_id"])
            known_workout_ids.add(entry["workout_id"])
            imported_count += 1

        return {
            "updated": updated_count,
            "deleted": deleted_count,
            "imported": imported_count,
        }

    def _fetch_daily_health(self, client: Garmin, d_str: str) -> dict[str, Any]:
        metrics: dict[str, Any] = {"date": d_str, "raw": {}}

        try:
            sleep = client.get_sleep_data(d_str) or {}
            daily_sleep = sleep.get("dailySleepDTO") or {}
            metrics["sleep_seconds"] = daily_sleep.get("sleepTimeSeconds")
            scores = daily_sleep.get("sleepScores") or {}
            overall = scores.get("overall") or {}
            metrics["sleep_score"] = overall.get("value")
            metrics["resting_hr"] = sleep.get("restingHeartRate")
        except Exception:
            pass

        try:
            hrv = client.get_hrv_data(d_str) or {}
            summary = hrv.get("hrvSummary") or {}
            metrics["hrv_last_night"] = summary.get("lastNightAvg")
            metrics["hrv_status"] = summary.get("status")
        except Exception:
            pass

        try:
            bb = client.get_body_battery(d_str) or []
            if isinstance(bb, list) and bb:
                vals = [
                    item.get("charged") or item.get("bodyBatteryLevel")
                    for item in bb
                    if isinstance(item, dict)
                ]
                # Some responses have bodyBatteryValuesArray
                arr = bb[0].get("bodyBatteryValuesArray") if isinstance(bb[0], dict) else None
                if arr:
                    levels = [pt[1] for pt in arr if isinstance(pt, list) and len(pt) > 1 and pt[1] is not None]
                    if levels:
                        metrics["body_battery_high"] = max(levels)
                        metrics["body_battery_low"] = min(levels)
        except Exception:
            pass

        try:
            readiness = client.get_training_readiness(d_str) or {}
            if isinstance(readiness, list) and readiness:
                readiness = readiness[0]
            if isinstance(readiness, dict):
                metrics["training_readiness"] = readiness.get("score")
        except Exception:
            pass

        return metrics

    def _cleanup_garmin_workout(self, client: Garmin, garmin_schedule_id: str | None, garmin_workout_id: str | None) -> None:
        """Unschedule and delete a workout from Garmin Connect, ignoring 404 if already removed."""
        if garmin_schedule_id:
            try:
                client.unschedule_workout(garmin_schedule_id)
            except Exception as exc:
                msg = str(exc)
                if "404" not in msg and "No workout found" not in msg and "NotFoundException" not in msg:
                    logger.warning("Falha ao desagendar treino antigo %s: %s", garmin_schedule_id, exc)
        if garmin_workout_id:
            try:
                client.delete_workout(garmin_workout_id)
            except Exception as exc:
                msg = str(exc)
                if "404" not in msg and "NotFoundException" not in msg:
                    logger.warning("Falha ao remover treino antigo %s: %s", garmin_workout_id, exc)

    def delete_workout_from_garmin(self, workout_row: dict[str, Any]) -> None:
        """Unschedule and delete a synced workout from Garmin Connect if connected."""
        if workout_row.get("status") != "synced" or not self.status()["connected"]:
            return
        client = self._require_client()
        self._cleanup_garmin_workout(
            client,
            workout_row.get("garmin_schedule_id"),
            workout_row.get("garmin_workout_id"),
        )

    def push_and_schedule_workout(self, workout_row: dict[str, Any]) -> dict[str, Any]:
        """Compile a planned workout, replace any old synced workout on that date, upload & schedule."""
        client = self._require_client()

        dsl = PlannedWorkoutDSL(
            date=workout_row["date"],
            name=workout_row["name"],
            workout_type=workout_row["workout_type"],
            rationale=workout_row["rationale"],
            control_summary=workout_row["control_summary"],
            estimated_duration_min=workout_row["estimated_duration_min"],
            estimated_distance_km=workout_row["estimated_distance_km"],
            steps=workout_row["steps"],
        )

        # Clean up previous Garmin IDs if this workout row replaced a previously synced workout
        if workout_row.get("garmin_schedule_id") or workout_row.get("garmin_workout_id"):
            self._cleanup_garmin_workout(
                client,
                workout_row.get("garmin_schedule_id"),
                workout_row.get("garmin_workout_id"),
            )

        # Clean up any other synced workouts on the same date in local DB & Garmin
        old_synced = get_synced_workouts_on_date(dsl.date, exclude_id=workout_row["id"])
        for old in old_synced:
            self._cleanup_garmin_workout(
                client,
                old.get("garmin_schedule_id"),
                old.get("garmin_workout_id"),
            )
            delete_planned_workout(old["id"])

        payload = compile_workout_to_garmin_dict(dsl)
        uploaded = client.upload_workout(payload)
        garmin_workout_id = str(uploaded.get("workoutId"))
        scheduled = client.schedule_workout(garmin_workout_id, dsl.date)
        garmin_schedule_id = str(
            scheduled.get("workoutScheduleId") or scheduled.get("id") or ""
        )

        mark_workout_synced(workout_row["id"], garmin_workout_id, garmin_schedule_id or None)
        return {
            "local_id": workout_row["id"],
            "garmin_workout_id": garmin_workout_id,
            "garmin_schedule_id": garmin_schedule_id,
            "date": dsl.date,
        }

    def reschedule_workout(self, workout_row: dict[str, Any], new_date: str) -> dict[str, Any]:
        """Move a planned workout to a new date, updating Garmin Connect schedule if already synced."""
        if workout_row["date"] == new_date:
            return {"local_id": workout_row["id"], "date": new_date, "garmin_updated": False}

        if workout_row.get("status") == "synced" and workout_row.get("garmin_workout_id"):
            client = self._require_client()
            if workout_row.get("garmin_schedule_id"):
                try:
                    client.unschedule_workout(workout_row["garmin_schedule_id"])
                except Exception as exc:
                    logger.warning("Falha ao desagendar treino %s: %s", workout_row["garmin_schedule_id"], exc)

            scheduled = client.schedule_workout(workout_row["garmin_workout_id"], new_date)
            new_schedule_id = str(scheduled.get("workoutScheduleId") or scheduled.get("id") or "") or None
            update_planned_workout_date(
                workout_row["id"],
                new_date,
                garmin_schedule_id=new_schedule_id,
                keep_existing_schedule_id=False,
            )
            return {
                "local_id": workout_row["id"],
                "date": new_date,
                "garmin_updated": True,
                "garmin_schedule_id": new_schedule_id,
            }

        update_planned_workout_date(workout_row["id"], new_date, keep_existing_schedule_id=True)
        return {"local_id": workout_row["id"], "date": new_date, "garmin_updated": False}


garmin_service = GarminService()
