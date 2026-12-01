from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from app.database import (
    get_planned_workout,
    list_activities,
    list_planned_workouts,
    mark_workout_synced,
    save_planned_workouts,
    upsert_activities,
)
from app.main import app
from app.services.garmin_service import garmin_service


def test_sync_deletes_local_workout_removed_from_garmin_but_keeps_drafts() -> None:
    saved = save_planned_workouts(
        [
            {
                "date": "2026-12-10",
                "name": "Treino Apagado no Garmin",
                "workout_type": "easy",
                "rationale": "Teste deleção",
                "control_summary": "FC Z2",
                "estimated_duration_min": 30,
                "estimated_distance_km": 5.0,
                "steps": [],
            },
            {
                "date": "2026-12-11",
                "name": "Rascunho Local",
                "workout_type": "tempo",
                "rationale": "Ainda não enviado",
                "control_summary": "Pace",
                "estimated_duration_min": 40,
                "estimated_distance_km": 7.0,
                "steps": [],
            },
        ],
        status="draft",
    )
    synced_id = saved[0]["id"]
    draft_id = saved[1]["id"]
    mark_workout_synced(synced_id, garmin_workout_id="777001", garmin_schedule_id="666001")

    class FakeGarminClient:
        def get_scheduled_workouts(self, yr: int, mo: int):
            return {"calendarItems": []}

    stats = garmin_service._sync_calendar_from_garmin(FakeGarminClient(), date(2026, 12, 1))
    assert stats["deleted"] == 1
    assert get_planned_workout(synced_id) is None
    assert get_planned_workout(draft_id) is not None


def test_sync_does_not_delete_workout_when_month_query_fails() -> None:
    saved = save_planned_workouts(
        [
            {
                "date": "2026-12-12",
                "name": "Treino Protegido",
                "workout_type": "easy",
                "rationale": "Erro de rede não deve apagar",
                "control_summary": "FC Z2",
                "estimated_duration_min": 30,
                "estimated_distance_km": 5.0,
                "steps": [],
            }
        ],
        status="draft",
    )
    wid = saved[0]["id"]
    mark_workout_synced(wid, garmin_workout_id="777002", garmin_schedule_id="666002")

    class FailingGarminClient:
        def get_scheduled_workouts(self, yr: int, mo: int):
            if yr == 2026 and mo == 12:
                raise RuntimeError("Timeout Garmin")
            return {"calendarItems": []}

    stats = garmin_service._sync_calendar_from_garmin(FailingGarminClient(), date(2026, 12, 1))
    assert stats["deleted"] == 0
    assert get_planned_workout(wid) is not None


def test_sync_imports_running_workout_created_on_garmin_and_skips_non_running() -> None:
    class FakeGarminClient:
        def get_scheduled_workouts(self, yr: int, mo: int):
            if yr == 2026 and mo == 12:
                return {
                    "calendarItems": [
                        {
                            "id": 555001,
                            "workoutId": 444001,
                            "itemType": "workout",
                            "date": "2026-12-18",
                            "title": "Fartlek Garmin",
                        },
                        {
                            "id": 555002,
                            "workoutId": 444002,
                            "itemType": "workout",
                            "date": "2026-12-19",
                            "title": "Pedal Z2",
                        },
                    ]
                }
            return {"calendarItems": []}

        def get_workout_by_id(self, workout_id: str):
            if str(workout_id) == "444001":
                return {
                    "workoutId": 444001,
                    "workoutName": "Fartlek Garmin",
                    "description": "Criado no site do Garmin",
                    "sportType": {"sportTypeKey": "running"},
                    "estimatedDurationInSecs": 2700,
                    "estimatedDistanceInMeters": 8500,
                    "workoutSegments": [
                        {
                            "workoutSteps": [
                                {
                                    "type": "ExecutableStepDTO",
                                    "stepType": {"stepTypeKey": "warmup"},
                                    "endCondition": {"conditionTypeKey": "time"},
                                    "endConditionValue": 600.0,
                                    "targetType": {"workoutTargetTypeKey": "heart.rate.zone"},
                                    "zoneNumber": 2,
                                },
                                {
                                    "type": "RepeatGroupDTO",
                                    "stepType": {"stepTypeKey": "repeat"},
                                    "numberOfIterations": 4,
                                    "workoutSteps": [
                                        {
                                            "type": "ExecutableStepDTO",
                                            "stepType": {"stepTypeKey": "interval"},
                                            "endCondition": {"conditionTypeKey": "distance"},
                                            "endConditionValue": 1000.0,
                                            "targetType": {"workoutTargetTypeKey": "speed.zone"},
                                            "targetValueOne": 3.7037,  # 4:30/km
                                            "targetValueTwo": 4.0,     # 4:10/km
                                        }
                                    ],
                                },
                            ]
                        }
                    ],
                }
            return {
                "workoutId": 444002,
                "workoutName": "Pedal Z2",
                "sportType": {"sportTypeKey": "cycling"},
            }

    stats = garmin_service._sync_calendar_from_garmin(FakeGarminClient(), date(2026, 12, 1))
    assert stats["imported"] == 1

    planned = list_planned_workouts()
    assert len(planned) == 1
    wk = planned[0]
    assert wk["status"] == "synced"
    assert wk["garmin_workout_id"] == "444001"
    assert wk["garmin_schedule_id"] == "555001"
    assert wk["name"] == "Fartlek Garmin"
    assert wk["estimated_duration_min"] == 45
    assert wk["estimated_distance_km"] == 8.5
    assert len(wk["steps"]) == 2
    assert wk["steps"][0]["target"] == {"type": "heart_rate_zone", "zone": 2}
    assert wk["steps"][1]["kind"] == "repeat"
    assert wk["steps"][1]["iterations"] == 4
    assert wk["steps"][1]["steps"][0]["target"]["type"] == "pace"


def test_sync_from_garmin_deletes_removed_activities(monkeypatch) -> None:
    upsert_activities(
        [
            {
                "activity_id": "act-keep",
                "start_time": "2026-12-01 07:00:00",
                "date": "2026-12-01",
                "name": "Corrida Mantida",
                "activity_type": "running",
                "distance_m": 5000.0,
                "duration_s": 1500.0,
                "raw": {},
            },
            {
                "activity_id": "act-deleted",
                "start_time": "2026-11-30 07:00:00",
                "date": "2026-11-30",
                "name": "Corrida Apagada",
                "activity_type": "running",
                "distance_m": 5000.0,
                "duration_s": 1500.0,
                "raw": {},
            },
        ]
    )

    class FakeGarminClient:
        def get_activities(self, start: int, limit: int):
            return [
                {
                    "activityId": "act-keep",
                    "startTimeLocal": "2026-12-01 07:00:00",
                    "activityName": "Corrida Mantida",
                    "activityType": {"typeKey": "running"},
                    "distance": 5000.0,
                    "duration": 1500.0,
                }
            ]

        def get_sleep_data(self, d: str):
            return {}

        def get_hrv_data(self, d: str):
            return {}

        def get_body_battery(self, d: str):
            return []

        def get_training_readiness(self, d: str):
            return {}

        def get_scheduled_workouts(self, yr: int, mo: int):
            return {"calendarItems": []}

    monkeypatch.setattr(garmin_service, "_require_client", lambda: FakeGarminClient())
    summary = garmin_service.sync_from_garmin(activity_limit=20, health_days=1)

    assert summary["activities_synced"] == 1
    assert summary["activities_deleted"] == 1
    remaining = list_activities(limit=10)
    assert [a["activity_id"] for a in remaining] == ["act-keep"]


def test_delete_planned_workout_endpoint_removes_from_garmin(monkeypatch) -> None:
    saved = save_planned_workouts(
        [
            {
                "date": "2026-12-20",
                "name": "Treino para Deletar",
                "workout_type": "easy",
                "rationale": "Teste App -> Garmin",
                "control_summary": "FC Z2",
                "estimated_duration_min": 30,
                "estimated_distance_km": 5.0,
                "steps": [],
            }
        ],
        status="draft",
    )
    wid = saved[0]["id"]
    mark_workout_synced(wid, garmin_workout_id="333001", garmin_schedule_id="222001")

    calls: list[tuple[str, str]] = []

    class FakeGarminClient:
        def unschedule_workout(self, sched_id: str):
            calls.append(("unschedule", str(sched_id)))

        def delete_workout(self, wk_id: str):
            calls.append(("delete", str(wk_id)))

    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})
    monkeypatch.setattr(garmin_service, "_require_client", lambda: FakeGarminClient())

    with TestClient(app) as client:
        res = client.delete(f"/api/workouts/{wid}")
        assert res.status_code == 200
        assert calls == [("unschedule", "222001"), ("delete", "333001")]
        assert get_planned_workout(wid) is None
