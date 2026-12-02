from __future__ import annotations

import logging
import threading
from datetime import date, timedelta
from typing import Any

from garminconnect import Garmin

from app.config import settings
from app.database import (
    count_planned_workouts_by_garmin_workout_id,
    delete_activities_removed_from_garmin,
    delete_planned_workout,
    enqueue_garmin_deletion,
    get_planned_workout,
    get_synced_workouts_on_date,
    insert_synced_workout,
    list_pending_garmin_deletions,
    list_planned_workouts,
    mark_workout_synced,
    remove_pending_garmin_deletion,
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
        self._sync_lock = threading.RLock()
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

    @staticmethod
    def _normalize_steps_for_compare(steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """Normalize step dicts (e.g. stripping None notes/default fields) for accurate equality checks."""
        normalized: list[dict[str, Any]] = []
        for item in steps or []:
            if not isinstance(item, dict):
                continue
            if item.get("kind") == "repeat":
                normalized.append(
                    {
                        "kind": "repeat",
                        "iterations": int(item.get("iterations") or 1),
                        "steps": GarminService._normalize_steps_for_compare(item.get("steps")),
                    }
                )
            else:
                dur = item.get("duration") or {}
                dur_type = dur.get("type") or "time"
                dur_val = float(dur["value"]) if dur.get("value") is not None else None
                tgt = item.get("target") or {"type": "open"}
                tgt_type = tgt.get("type") or "open"
                clean_tgt: dict[str, Any] = {"type": tgt_type}
                if tgt_type == "pace":
                    clean_tgt["min_pace"] = tgt.get("min_pace")
                    clean_tgt["max_pace"] = tgt.get("max_pace")
                elif tgt_type in ("heart_rate_bpm", "cadence"):
                    clean_tgt["min_value"] = float(tgt["min_value"]) if tgt.get("min_value") is not None else None
                    clean_tgt["max_value"] = float(tgt["max_value"]) if tgt.get("max_value") is not None else None
                elif tgt_type == "heart_rate_zone":
                    clean_tgt["zone"] = int(tgt["zone"]) if tgt.get("zone") is not None else None
                normalized.append(
                    {
                        "kind": "step",
                        "step_type": item.get("step_type") or "interval",
                        "duration": {"type": dur_type, "value": dur_val},
                        "target": clean_tgt,
                        "notes": (item.get("notes") or "").strip() or None,
                    }
                )
        return normalized

    def _sync_calendar_from_garmin(self, client: Garmin, today: date) -> dict[str, int]:
        """Two-way calendar sync: flush pending deletions, update moved/edited workouts, delete removed ones, and import new ones."""
        with self._sync_lock:
            self._flush_pending_deletions(client)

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
            seen_calendar_keys: set[tuple[str, str, str]] = set()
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

                        # Garmin's monthly calendar grid overlaps into adjacent months; deduplicate entries
                        dedup_key = (sched_id, wk_id, item_date)
                        if dedup_key in seen_calendar_keys:
                            continue
                        if sched_id and sched_id in by_schedule_id:
                            continue
                        seen_calendar_keys.add(dedup_key)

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

            workout_detail_cache: dict[str, dict[str, Any] | None] = {}

            def _get_raw_workout(wk_id: str) -> dict[str, Any] | None:
                if not wk_id or not hasattr(client, "get_workout_by_id"):
                    return None
                if wk_id not in workout_detail_cache:
                    try:
                        workout_detail_cache[wk_id] = client.get_workout_by_id(wk_id) or {}
                    except Exception as exc:
                        logger.warning("Falha ao buscar detalhes do treino Garmin %s: %s", wk_id, exc)
                        workout_detail_cache[wk_id] = None
                return workout_detail_cache[wk_id]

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

                if match:
                    matched_entries.add((match["schedule_id"], match["workout_id"], match["date"]))
                    new_date = match["date"]
                    new_sched_id = match["schedule_id"] or None
                    new_title = match["title"] or None
                    new_steps: list[dict[str, Any]] | None = None
                    new_dur_min: int | None = None
                    new_dist_km: float | None = None

                    raw_wk = _get_raw_workout(match["workout_id"])
                    if raw_wk:
                        parsed = parse_garmin_workout_to_dsl_fields(
                            raw_wk,
                            new_date,
                            fallback_title=new_title or w["name"],
                        )
                        if parsed["name"] and parsed["name"] != w["name"]:
                            new_title = parsed["name"]
                        if raw_wk.get("workoutSegments") is not None:
                            local_norm = self._normalize_steps_for_compare(w.get("steps"))
                            remote_norm = self._normalize_steps_for_compare(parsed["steps"])
                            if remote_norm != local_norm:
                                new_steps = parsed["steps"]
                        if float(raw_wk.get("estimatedDurationInSecs") or 0) > 0:
                            if parsed["estimated_duration_min"] != w.get("estimated_duration_min"):
                                new_dur_min = parsed["estimated_duration_min"]
                        if float(raw_wk.get("estimatedDistanceInMeters") or 0) > 0:
                            if parsed["estimated_distance_km"] != w.get("estimated_distance_km"):
                                new_dist_km = parsed["estimated_distance_km"]

                    title_changed = bool(new_title and new_title != w["name"])
                    if (
                        new_date != w["date"]
                        or (new_sched_id and new_sched_id != sched_id)
                        or title_changed
                        or new_steps is not None
                        or new_dur_min is not None
                        or new_dist_km is not None
                    ):
                        update_synced_workout_from_garmin(
                            w["id"],
                            new_date,
                            garmin_schedule_id=new_sched_id,
                            name=new_title if title_changed else None,
                            steps=new_steps,
                            estimated_duration_min=new_dur_min,
                            estimated_distance_km=new_dist_km,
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
            known_schedule_ids = {
                str(w.get("garmin_schedule_id") or "")
                for w in all_planned
                if w.get("garmin_schedule_id")
            }
            # Drafts that replaced a previously synced workout still hold the old garmin_workout_id
            # until pushed; do not re-import the old Garmin version as a duplicate!
            draft_workout_ids = {
                str(w.get("garmin_workout_id") or "")
                for w in all_planned
                if w.get("status") != "synced" and w.get("garmin_workout_id")
            }
            known_workout_dates = {
                (str(w.get("garmin_workout_id") or ""), w["date"])
                for w in all_planned
                if w.get("garmin_workout_id")
            }
            pending_dels = list_pending_garmin_deletions()
            pending_del_schedule_ids = {
                str(d["garmin_schedule_id"]) for d in pending_dels if d.get("garmin_schedule_id")
            }
            pending_del_workout_ids = {
                str(d["garmin_workout_id"]) for d in pending_dels if d.get("garmin_workout_id")
            }

            for entry in calendar_entries:
                key = (entry["schedule_id"], entry["workout_id"], entry["date"])
                if key in matched_entries:
                    continue
                if entry["schedule_id"] and entry["schedule_id"] in known_schedule_ids:
                    continue
                if entry["schedule_id"] and entry["schedule_id"] in pending_del_schedule_ids:
                    continue
                if entry["workout_id"] and entry["workout_id"] in draft_workout_ids:
                    continue
                if entry["workout_id"] and entry["workout_id"] in pending_del_workout_ids:
                    continue
                if not entry["workout_id"]:
                    continue
                if not entry["schedule_id"] and (entry["workout_id"], entry["date"]) in known_workout_dates:
                    continue
                if not self._is_running_sport(entry.get("sport_type")):
                    continue

                workout_fields: dict[str, Any] | None = None
                raw_wk = _get_raw_workout(entry["workout_id"])
                if raw_wk:
                    sport_key = ((raw_wk.get("sportType") or {}).get("sportTypeKey") or "").strip()
                    if not self._is_running_sport(sport_key):
                        continue
                    workout_fields = parse_garmin_workout_to_dsl_fields(
                        raw_wk,
                        entry["date"],
                        fallback_title=entry["title"] or "Treino Garmin",
                    )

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
                known_workout_dates.add((entry["workout_id"], entry["date"]))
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

    @staticmethod
    def _is_not_found_error(exc: Exception) -> bool:
        msg = str(exc)
        return "404" in msg or "No workout found" in msg or "NotFoundException" in msg

    def _cleanup_garmin_workout(
        self,
        client: Garmin,
        garmin_schedule_id: str | None,
        garmin_workout_id: str | None,
        delete_template: bool = True,
    ) -> bool:
        """Unschedule and optionally delete a workout from Garmin Connect, ignoring 404 if already removed.

        Returns True if cleanup succeeded (or resources were already gone), False if a transient error occurred.
        """
        ok = True
        if garmin_schedule_id and hasattr(client, "unschedule_workout"):
            try:
                client.unschedule_workout(garmin_schedule_id)
            except Exception as exc:
                if not self._is_not_found_error(exc):
                    logger.warning("Falha ao desagendar treino antigo %s: %s", garmin_schedule_id, exc)
                    ok = False
        if delete_template and garmin_workout_id and hasattr(client, "delete_workout"):
            try:
                client.delete_workout(garmin_workout_id)
            except Exception as exc:
                if not self._is_not_found_error(exc):
                    logger.warning("Falha ao remover treino antigo %s: %s", garmin_workout_id, exc)
                    ok = False
        return ok

    def _flush_pending_deletions(self, client: Garmin) -> int:
        """Process queued Garmin deletions from replaced duplicates or offline deletes."""
        pending = list_pending_garmin_deletions()
        if not pending:
            return 0
        if not hasattr(client, "unschedule_workout") and not hasattr(client, "delete_workout"):
            return 0

        flushed = 0
        for item in pending:
            wk_id = item.get("garmin_workout_id")
            sched_id = item.get("garmin_schedule_id")
            shared = bool(wk_id and count_planned_workouts_by_garmin_workout_id(wk_id) > 0)
            if self._cleanup_garmin_workout(client, sched_id, wk_id, delete_template=not shared):
                remove_pending_garmin_deletion(item["id"])
                flushed += 1
        return flushed

    def delete_workout_from_garmin(self, workout_row: dict[str, Any]) -> None:
        """Unschedule and delete a Garmin-linked workout (synced or draft replacing a synced one).

        If Garmin is disconnected or cleanup fails, queues the IDs so they are cleaned on next sync.
        """
        wk_id = workout_row.get("garmin_workout_id")
        sched_id = workout_row.get("garmin_schedule_id")
        if not wk_id and not sched_id:
            return

        with self._sync_lock:
            if not self.status()["connected"]:
                enqueue_garmin_deletion(wk_id, sched_id)
                return

            shared = bool(
                wk_id
                and count_planned_workouts_by_garmin_workout_id(wk_id, exclude_id=workout_row["id"]) > 0
            )
            try:
                client = self._require_client()
                ok = self._cleanup_garmin_workout(client, sched_id, wk_id, delete_template=not shared)
                if not ok:
                    enqueue_garmin_deletion(None if shared else wk_id, sched_id)
            except Exception as exc:
                logger.warning("Erro ao deletar treino no Garmin; enfileirando limpeza: %s", exc)
                enqueue_garmin_deletion(None if shared else wk_id, sched_id)

    def push_and_schedule_workout(
        self,
        workout_row: dict[str, Any],
        skip_if_already_synced: bool = False,
    ) -> dict[str, Any]:
        """Compile a planned workout, replace any old synced workout on that date, upload & schedule."""
        with self._sync_lock:
            client = self._require_client()
            self._flush_pending_deletions(client)

            # Re-read latest row state inside lock to avoid duplicate pushes under concurrent requests
            fresh_row = get_planned_workout(workout_row["id"]) or workout_row
            if skip_if_already_synced and fresh_row.get("status") == "synced":
                return {
                    "local_id": fresh_row["id"],
                    "garmin_workout_id": fresh_row.get("garmin_workout_id"),
                    "garmin_schedule_id": fresh_row.get("garmin_schedule_id"),
                    "date": fresh_row["date"],
                    "skipped": True,
                }

            dsl = PlannedWorkoutDSL(
                date=fresh_row["date"],
                name=fresh_row["name"],
                workout_type=fresh_row["workout_type"],
                rationale=fresh_row["rationale"],
                control_summary=fresh_row["control_summary"],
                estimated_duration_min=fresh_row["estimated_duration_min"],
                estimated_distance_km=fresh_row["estimated_distance_km"],
                steps=fresh_row["steps"],
            )

            # Clean up previous Garmin IDs if this workout row replaced a previously synced workout
            old_sched = fresh_row.get("garmin_schedule_id")
            old_wk = fresh_row.get("garmin_workout_id")
            if old_sched or old_wk:
                shared = bool(
                    old_wk
                    and count_planned_workouts_by_garmin_workout_id(old_wk, exclude_id=fresh_row["id"]) > 0
                )
                if not self._cleanup_garmin_workout(client, old_sched, old_wk, delete_template=not shared):
                    enqueue_garmin_deletion(None if shared else old_wk, old_sched)

            # Clean up any other synced workouts on the same date in local DB & Garmin
            old_synced = get_synced_workouts_on_date(dsl.date, exclude_id=fresh_row["id"])
            for old in old_synced:
                o_sched = old.get("garmin_schedule_id")
                o_wk = old.get("garmin_workout_id")
                shared = bool(
                    o_wk
                    and count_planned_workouts_by_garmin_workout_id(o_wk, exclude_id=old["id"]) > 0
                )
                if not self._cleanup_garmin_workout(client, o_sched, o_wk, delete_template=not shared):
                    enqueue_garmin_deletion(None if shared else o_wk, o_sched)
                delete_planned_workout(old["id"])

            payload = compile_workout_to_garmin_dict(dsl)
            uploaded = client.upload_workout(payload)
            garmin_workout_id = str(uploaded.get("workoutId"))
            scheduled = client.schedule_workout(garmin_workout_id, dsl.date)
            garmin_schedule_id = str(
                scheduled.get("workoutScheduleId") or scheduled.get("id") or ""
            )

            mark_workout_synced(fresh_row["id"], garmin_workout_id, garmin_schedule_id or None)
            return {
                "local_id": fresh_row["id"],
                "garmin_workout_id": garmin_workout_id,
                "garmin_schedule_id": garmin_schedule_id,
                "date": dsl.date,
            }

    def reschedule_workout(self, workout_row: dict[str, Any], new_date: str) -> dict[str, Any]:
        """Move a planned workout to a new date, updating Garmin Connect schedule if already synced."""
        with self._sync_lock:
            fresh_row = get_planned_workout(workout_row["id"]) or workout_row
            if fresh_row["date"] == new_date:
                return {"local_id": fresh_row["id"], "date": new_date, "garmin_updated": False}

            if fresh_row.get("status") == "synced" and fresh_row.get("garmin_workout_id"):
                client = self._require_client()
                if fresh_row.get("garmin_schedule_id"):
                    try:
                        client.unschedule_workout(fresh_row["garmin_schedule_id"])
                    except Exception as exc:
                        logger.warning("Falha ao desagendar treino %s: %s", fresh_row["garmin_schedule_id"], exc)

                scheduled = client.schedule_workout(fresh_row["garmin_workout_id"], new_date)
                new_schedule_id = str(scheduled.get("workoutScheduleId") or scheduled.get("id") or "") or None
                update_planned_workout_date(
                    fresh_row["id"],
                    new_date,
                    garmin_schedule_id=new_schedule_id,
                    keep_existing_schedule_id=False,
                )
                return {
                    "local_id": fresh_row["id"],
                    "date": new_date,
                    "garmin_updated": True,
                    "garmin_schedule_id": new_schedule_id,
                }

            update_planned_workout_date(fresh_row["id"], new_date, keep_existing_schedule_id=True)
            return {"local_id": fresh_row["id"], "date": new_date, "garmin_updated": False}


garmin_service = GarminService()
