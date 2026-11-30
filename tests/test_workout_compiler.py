from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import delete_planned_workout, delete_setting, get_effective_gemini_api_key, get_planned_workout, get_setting, mark_workout_synced, save_planned_workouts
from app.main import app
from app.services.garmin_service import garmin_service
from app.schemas import (
    ExecutableStepDSL,
    PlannedWorkoutDSL,
    RepeatBlockDSL,
    StepDurationDSL,
    StepTargetDSL,
)
from app.services.workout_compiler import compile_workout_to_garmin_dict, pace_str_to_mps


def test_pace_str_to_mps() -> None:
    # 5:00/km -> 1000m / 300s = 3.3333 m/s
    assert abs(pace_str_to_mps("5:00") - 3.3333) < 0.001
    # 4:00/km -> 1000m / 240s = 4.1667 m/s
    assert abs(pace_str_to_mps("4:00") - 4.1667) < 0.001


def test_compile_mixed_workout_with_repeat_group() -> None:
    workout = PlannedWorkoutDSL(
        date="2026-12-01",
        name="Tiros VO2 6x800m",
        workout_type="intervals",
        rationale="Aquecimento por FC para controle metabólico e tiros por pace para precisão de estímulo.",
        control_summary="Misto (FC Z2 + Pace)",
        estimated_duration_min=50,
        estimated_distance_km=10.2,
        steps=[
            ExecutableStepDSL(
                step_type="warmup",
                duration=StepDurationDSL(type="time", value=600),
                target=StepTargetDSL(type="heart_rate_zone", zone=2),
                notes="Aquecimento leve",
            ),
            RepeatBlockDSL(
                iterations=6,
                steps=[
                    ExecutableStepDSL(
                        step_type="interval",
                        duration=StepDurationDSL(type="distance", value=800),
                        target=StepTargetDSL(type="pace", min_pace="4:15", max_pace="4:25"),
                    ),
                    ExecutableStepDSL(
                        step_type="recovery",
                        duration=StepDurationDSL(type="time", value=120),
                        target=StepTargetDSL(type="open"),
                    ),
                ],
            ),
            ExecutableStepDSL(
                step_type="cooldown",
                duration=StepDurationDSL(type="time", value=300),
                target=StepTargetDSL(type="heart_rate_bpm", min_value=115, max_value=135),
            ),
        ],
    )

    payload = compile_workout_to_garmin_dict(workout)
    assert payload["workoutName"] == "Tiros VO2 6x800m"
    assert payload["sportType"]["sportTypeKey"] == "running"
    assert payload["estimatedDurationInSecs"] == 3000

    steps = payload["workoutSegments"][0]["workoutSteps"]
    assert len(steps) == 3

    # Warmup (HR zone 2)
    assert steps[0]["stepType"]["stepTypeKey"] == "warmup"
    assert steps[0]["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone"
    assert steps[0]["zoneNumber"] == 2

    # Repeat group (6x)
    repeat = steps[1]
    assert repeat["type"] == "RepeatGroupDTO"
    assert repeat["numberOfIterations"] == 6
    assert len(repeat["workoutSteps"]) == 2

    interval_step = repeat["workoutSteps"][0]
    assert interval_step["endCondition"]["conditionTypeKey"] == "distance"
    assert interval_step["endConditionValue"] == 800.0
    assert interval_step["targetType"]["workoutTargetTypeKey"] == "speed.zone"
    assert interval_step["targetValueOne"] < interval_step["targetValueTwo"]

    # Cooldown (HR bpm range)
    cooldown = steps[2]
    assert cooldown["targetValueOne"] == 115.0
    assert cooldown["targetValueTwo"] == 135.0


def test_fastapi_smoke_endpoints() -> None:
    with TestClient(app) as client:
        r_home = client.get("/")
        assert r_home.status_code == 200
        assert "Garmin AI Running Coach" in r_home.text

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json() == {"status": "ok"}

        r_state = client.get("/api/state")
        assert r_state.status_code == 200
        data = r_state.json()
        assert "garmin" in data
        assert "profile" in data
        assert "planned_workouts" in data


def test_reschedule_draft_workout() -> None:
    with TestClient(app) as client:
        saved = save_planned_workouts(
            [
                {
                    "date": "2026-12-10",
                    "name": "Rodagem Teste Drag",
                    "workout_type": "easy",
                    "rationale": "Teste de reagendamento.",
                    "control_summary": "FC Z2",
                    "estimated_duration_min": 30,
                    "estimated_distance_km": 5.0,
                    "steps": [],
                }
            ],
            status="draft",
        )
        wid = saved[0]["id"]
        try:
            res = client.patch(f"/api/workouts/{wid}/reschedule", json={"new_date": "2026-12-12"})
            assert res.status_code == 200
            payload = res.json()
            assert payload["rescheduled"]["date"] == "2026-12-12"
            moved = [w for w in payload["planned_workouts"] if w["id"] == wid][0]
            assert moved["date"] == "2026-12-12"
        finally:
            delete_planned_workout(wid)


def test_sync_scheduled_workouts_from_garmin_updates_moved_date() -> None:
    from datetime import date

    saved = save_planned_workouts(
        [
            {
                "date": "2026-12-10",
                "name": "Treino Movido no Garmin",
                "workout_type": "tempo",
                "rationale": "Teste Garmin -> Local.",
                "control_summary": "Pace",
                "estimated_duration_min": 40,
                "estimated_distance_km": 8.0,
                "steps": [],
            }
        ],
        status="draft",
    )
    wid = saved[0]["id"]
    mark_workout_synced(wid, garmin_workout_id="999001", garmin_schedule_id="888001")

    class FakeGarminClient:
        def get_scheduled_workouts(self, yr: int, mo: int):
            if yr == 2026 and mo == 12:
                return {
                    "calendarItems": [
                        {
                            "id": 888999,  # Garmin created a new schedule id on move
                            "workoutId": 999001,
                            "itemType": "workout",
                            "date": "2026-12-14",
                        }
                    ]
                }
            return {"calendarItems": []}

    try:
        updated = garmin_service._sync_scheduled_workouts_from_garmin(FakeGarminClient(), date(2026, 12, 1))
        assert updated == 1
        refreshed = get_planned_workout(wid)
        assert refreshed is not None
        assert refreshed["date"] == "2026-12-14"
        assert refreshed["garmin_schedule_id"] == "888999"
    finally:
        delete_planned_workout(wid)


def test_gemini_api_key_saved_in_local_db(monkeypatch) -> None:
    from app.services.coach_service import coach_service

    prev_db_key = get_setting("gemini_api_key")
    with TestClient(app) as client:
        try:
            # Invalid key with spaces must fail with 400 before saving
            r_bad = client.put(
                "/api/profile",
                json={
                    "name": "Atleta Teste",
                    "goal": "10km",
                    "weekly_days_available": ["Terça", "Quinta"],
                    "experience_level": "intermediario",
                    "gemini_api_key": "AQ.TEST_KEY  E",
                },
            )
            assert r_bad.status_code == 400

            monkeypatch.setattr(coach_service, "validate_api_key", lambda k: None)
            r_put = client.put(
                "/api/profile",
                json={
                    "name": "Atleta Teste",
                    "goal": "10km",
                    "weekly_days_available": ["Terça", "Quinta"],
                    "experience_level": "intermediario",
                    "gemini_api_key": "AQ.TEST_KEY_1234567890_XYZ",
                },
            )
            assert r_put.status_code == 200
            data = r_put.json()
            assert data["gemini"]["configured"] is True
            assert "TEST_KEY" not in data["gemini"]["masked"]
            assert get_effective_gemini_api_key() == "AQ.TEST_KEY_1234567890_XYZ"

            r_state = client.get("/api/state")
            assert r_state.status_code == 200
            assert r_state.json()["gemini"]["configured"] is True
        finally:
            if prev_db_key is not None:
                from app.database import set_setting
                set_setting("gemini_api_key", prev_db_key)
            else:
                delete_setting("gemini_api_key")


def test_adjust_synced_workout_updates_in_place_without_duplicates() -> None:
    from app.database import list_planned_workouts

    initial = save_planned_workouts(
        [
            {
                "date": "2026-12-15",
                "name": "Treino Original",
                "workout_type": "easy",
                "rationale": "Original",
                "control_summary": "FC Z2",
                "estimated_duration_min": 30,
                "estimated_distance_km": 5.0,
                "steps": [],
            }
        ],
        status="draft",
    )
    wid = initial[0]["id"]
    mark_workout_synced(wid, garmin_workout_id="111", garmin_schedule_id="222")

    # Gemini proposes an adjustment for the same date
    adjusted = save_planned_workouts(
        [
            {
                "date": "2026-12-15",
                "name": "Treino Ajustado",
                "workout_type": "tempo",
                "rationale": "Ajustado pelo Gemini",
                "control_summary": "Pace",
                "estimated_duration_min": 40,
                "estimated_distance_km": 7.0,
                "steps": [],
            }
        ],
        status="draft",
    )

    same_day = [w for w in list_planned_workouts() if w["date"] == "2026-12-15"]
    assert len(same_day) == 1
    assert adjusted[0]["id"] == wid
    assert same_day[0]["name"] == "Treino Ajustado"
    assert same_day[0]["status"] == "draft"
    # Preserves old Garmin IDs so next push cleans them up
    assert same_day[0]["garmin_workout_id"] == "111"
    assert same_day[0]["garmin_schedule_id"] == "222"


def test_list_activities_extracts_run_only_pace_from_splits() -> None:
    from app.database import list_activities, upsert_activities

    upsert_activities(
        [
            {
                "activity_id": "act-rwd-1",
                "start_time": "2026-11-30 07:00:00",
                "date": "2026-11-30",
                "name": "Intervalado Teste",
                "activity_type": "running",
                "distance_m": 5000.0,
                "duration_s": 1800.0,  # overall 6:00/km = 360 s/km
                "avg_pace_sec_km": 360.0,
                "raw": {
                    "splitSummaries": [
                        {
                            "splitType": "RWD_RUN",
                            "distance": 4000.0,
                            "duration": 1200.0,
                            "averageSpeed": 3.3333,  # 5:00/km = 300 s/km
                        },
                        {
                            "splitType": "RWD_WALK",
                            "distance": 1000.0,
                            "duration": 600.0,
                            "averageSpeed": 1.6667,
                        },
                    ]
                },
            }
        ]
    )

    acts = list_activities(limit=5)
    assert len(acts) == 1
    assert abs(acts[0]["avg_pace_sec_km"] - 360.0) < 0.1
    assert abs(acts[0]["run_pace_sec_km"] - 300.0) < 0.1
