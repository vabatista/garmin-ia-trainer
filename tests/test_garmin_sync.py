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


class StatefulFakeGarminClient:
    """In-memory Garmin Connect simulator for end-to-end two-way sync tests."""

    def __init__(self) -> None:
        self._next_wk_id = 1000
        self._next_sched_id = 5000
        self.workouts: dict[str, dict] = {}
        self.schedules: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []

    def upload_workout(self, payload: dict) -> dict:
        self._next_wk_id += 1
        wk_id = str(self._next_wk_id)
        stored = dict(payload)
        stored["workoutId"] = int(wk_id)
        stored.setdefault("sportType", {"sportTypeKey": "running"})
        self.workouts[wk_id] = stored
        self.calls.append(("upload", wk_id))
        return {"workoutId": int(wk_id)}

    def schedule_workout(self, workout_id: str, date_str: str) -> dict:
        self._next_sched_id += 1
        sched_id = str(self._next_sched_id)
        wk = self.workouts.get(str(workout_id), {})
        self.schedules[sched_id] = {
            "id": int(sched_id),
            "workoutId": int(workout_id),
            "date": date_str,
            "title": wk.get("workoutName", "Treino"),
            "itemType": "workout",
            "sportTypeKey": "running",
        }
        self.calls.append(("schedule", sched_id))
        return {"workoutScheduleId": int(sched_id)}

    def unschedule_workout(self, sched_id: str) -> None:
        self.calls.append(("unschedule", str(sched_id)))
        self.schedules.pop(str(sched_id), None)

    def delete_workout(self, wk_id: str) -> None:
        self.calls.append(("delete", str(wk_id)))
        self.workouts.pop(str(wk_id), None)
        for sid in [k for k, v in self.schedules.items() if str(v["workoutId"]) == str(wk_id)]:
            self.schedules.pop(sid, None)

    def get_scheduled_workouts(self, yr: int, mo: int) -> dict:
        prefix = f"{yr:04d}-{mo:02d}"
        items = [dict(v) for v in self.schedules.values() if v["date"].startswith(prefix)]
        return {"calendarItems": items}

    def get_workout_by_id(self, wk_id: str) -> dict:
        return dict(self.workouts.get(str(wk_id), {}))


def _sample_workout(date_str: str, name: str, dur_min: int = 35, dist_km: float = 6.0) -> dict:
    return {
        "date": date_str,
        "name": name,
        "workout_type": "easy",
        "rationale": f"Racional para {name}",
        "control_summary": "FC Z2",
        "estimated_duration_min": dur_min,
        "estimated_distance_km": dist_km,
        "steps": [
            {
                "kind": "step",
                "step_type": "warmup",
                "duration": {"type": "time", "value": 600.0},
                "target": {"type": "heart_rate_zone", "zone": 2},
                "notes": None,
            }
        ],
    }


def test_agent_update_push_and_sync_never_duplicates(monkeypatch) -> None:
    fake = StatefulFakeGarminClient()
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})

    # 1. Agent creates initial workouts -> push -> sync
    initial = save_planned_workouts(
        [
            _sample_workout("2026-12-03", "Rodagem Leve"),
            _sample_workout("2026-12-05", "Longo Base"),
        ],
        status="draft",
    )
    for w in initial:
        garmin_service.push_and_schedule_workout(w)

    stats1 = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats1 == {"updated": 0, "deleted": 0, "imported": 0}
    assert len(list_planned_workouts()) == 2
    assert len(fake.schedules) == 2

    # 2. Agent updates both workouts -> push -> sync
    updated = save_planned_workouts(
        [
            _sample_workout("2026-12-03", "Regenerativo Curto", dur_min=25, dist_km=4.0),
            _sample_workout("2026-12-05", "Progressivo 10k", dur_min=55, dist_km=10.0),
        ],
        status="draft",
    )
    for w in updated:
        garmin_service.push_and_schedule_workout(w)

    stats2 = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats2 == {"updated": 0, "deleted": 0, "imported": 0}
    planned = list_planned_workouts()
    assert len(planned) == 2
    assert [p["name"] for p in planned] == ["Regenerativo Curto", "Progressivo 10k"]
    assert len(fake.schedules) == 2
    assert len(fake.workouts) == 2


def test_concurrent_workout_sync_does_not_duplicate(monkeypatch) -> None:
    import threading
    import time

    fake = StatefulFakeGarminClient()
    orig_upload = fake.upload_workout

    def slow_upload(payload: dict) -> dict:
        time.sleep(0.05)
        return orig_upload(payload)

    fake.upload_workout = slow_upload  # type: ignore[method-assign]
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)

    saved = save_planned_workouts([_sample_workout("2026-12-07", "Treino Concorrente")], status="draft")
    row = saved[0]

    results: list[dict] = []

    def worker() -> None:
        results.append(garmin_service.push_and_schedule_workout(row, skip_if_already_synced=True))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(fake.schedules) == 1
    assert len(fake.workouts) == 1
    assert sum(1 for r in results if r.get("skipped")) == 1

    stats = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats == {"updated": 0, "deleted": 0, "imported": 0}
    assert len(list_planned_workouts()) == 1


def test_agent_replaces_date_with_existing_duplicates_cleans_all_in_garmin(monkeypatch) -> None:
    from app.database import insert_synced_workout

    fake = StatefulFakeGarminClient()
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)

    # Pre-seed 2 synced workouts on the same date in both Garmin and local DB
    wk1 = fake.upload_workout({"workoutName": "Antigo 1"})["workoutId"]
    sc1 = fake.schedule_workout(str(wk1), "2026-12-08")["workoutScheduleId"]
    wk2 = fake.upload_workout({"workoutName": "Antigo 2"})["workoutId"]
    sc2 = fake.schedule_workout(str(wk2), "2026-12-08")["workoutScheduleId"]

    insert_synced_workout(_sample_workout("2026-12-08", "Antigo 1"), str(wk1), str(sc1))
    insert_synced_workout(_sample_workout("2026-12-08", "Antigo 2"), str(wk2), str(sc2))

    # Agent updates 2026-12-08 -> replaces one in-place and queues the other for Garmin deletion
    saved = save_planned_workouts([_sample_workout("2026-12-08", "Novo Unico")], status="draft")
    garmin_service.push_and_schedule_workout(saved[0])

    # Sync back -> both old ones must be gone, zero duplicates!
    stats = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats == {"updated": 0, "deleted": 0, "imported": 0}
    planned = list_planned_workouts()
    assert len(planned) == 1
    assert planned[0]["name"] == "Novo Unico"
    assert len(fake.schedules) == 1
    assert len(fake.workouts) == 1


def test_delete_draft_that_replaced_synced_workout_removes_from_garmin(monkeypatch) -> None:
    fake = StatefulFakeGarminClient()
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})

    saved = save_planned_workouts([_sample_workout("2026-12-09", "Original")], status="draft")
    garmin_service.push_and_schedule_workout(saved[0])

    # Agent updates workout -> becomes draft, keeping old Garmin IDs
    updated = save_planned_workouts([_sample_workout("2026-12-09", "Editado Draft")], status="draft")
    assert updated[0]["status"] == "draft"
    assert updated[0]["garmin_workout_id"] is not None

    with TestClient(app) as client:
        res = client.delete(f"/api/workouts/{updated[0]['id']}")
        assert res.status_code == 200

    assert len(fake.schedules) == 0
    assert len(fake.workouts) == 0
    stats = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats == {"updated": 0, "deleted": 0, "imported": 0}
    assert list_planned_workouts() == []


def test_offline_delete_is_flushed_on_next_sync_without_resurrecting(monkeypatch) -> None:
    fake = StatefulFakeGarminClient()
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})

    saved = save_planned_workouts([_sample_workout("2026-12-10", "Offline Delete")], status="draft")
    garmin_service.push_and_schedule_workout(saved[0])
    assert len(fake.schedules) == 1

    # Simulate Garmin disconnected when user deletes workout locally
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": False, "mfa_pending": False, "display_name": None})
    with TestClient(app) as client:
        res = client.delete(f"/api/workouts/{saved[0]['id']}")
        assert res.status_code == 200

    # Reconnect and sync -> pending deletion is flushed on Garmin, workout does not resurrect
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})
    stats = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats == {"updated": 0, "deleted": 0, "imported": 0}
    assert len(fake.schedules) == 0
    assert list_planned_workouts() == []


def test_garmin_side_edit_updates_steps_and_duration_without_duplicating(monkeypatch) -> None:
    fake = StatefulFakeGarminClient()
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)

    saved = save_planned_workouts([_sample_workout("2026-12-14", "Rodagem Original", dur_min=30, dist_km=5.0)], status="draft")
    pushed = garmin_service.push_and_schedule_workout(saved[0])

    # User edits workout directly on Garmin Connect (new title, duration, and step)
    wk_id = pushed["garmin_workout_id"]
    sched_id = pushed["garmin_schedule_id"]
    fake.schedules[sched_id]["title"] = "Rodagem Editada no Garmin"
    fake.workouts[wk_id]["workoutName"] = "Rodagem Editada no Garmin"
    fake.workouts[wk_id]["estimatedDurationInSecs"] = 2700
    fake.workouts[wk_id]["workoutSegments"] = [
        {
            "workoutSteps": [
                {
                    "type": "ExecutableStepDTO",
                    "stepType": {"stepTypeKey": "interval"},
                    "endCondition": {"conditionTypeKey": "distance"},
                    "endConditionValue": 5000.0,
                    "targetType": {"workoutTargetTypeKey": "heart.rate.zone"},
                    "zoneNumber": 3,
                }
            ]
        }
    ]

    stats = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats == {"updated": 1, "deleted": 0, "imported": 0}
    planned = list_planned_workouts()
    assert len(planned) == 1
    assert planned[0]["name"] == "Rodagem Editada no Garmin"
    assert planned[0]["estimated_duration_min"] == 45
    assert planned[0]["estimated_distance_km"] == 5.0  # preserved since Garmin returned 0
    assert planned[0]["steps"][0]["duration"] == {"type": "distance", "value": 5000.0}
    assert planned[0]["steps"][0]["target"] == {"type": "heart_rate_zone", "zone": 3}


def test_same_workout_template_scheduled_twice_and_overlapping_months_no_duplicates(monkeypatch) -> None:
    class OverlappingGarminClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def get_scheduled_workouts(self, yr: int, mo: int):
            # Both Nov and Dec return the same two overlapping items
            if (yr, mo) in {(2026, 11), (2026, 12)}:
                return {
                    "calendarItems": [
                        {
                            "id": 9001,
                            "workoutId": 8001,
                            "itemType": "workout",
                            "date": "2026-11-24",
                            "title": "6 x 1 min",
                            "sportTypeKey": "running",
                        },
                        {
                            "id": 9002,
                            "workoutId": 8001,
                            "itemType": "workout",
                            "date": "2026-11-29",
                            "title": "6 x 1 min",
                            "sportTypeKey": "running",
                        },
                    ]
                }
            return {"calendarItems": []}

        def get_workout_by_id(self, wk_id: str):
            return {
                "workoutId": 8001,
                "workoutName": "6 x 1 min",
                "sportType": {"sportTypeKey": "running"},
                "estimatedDurationInSecs": 1800,
                "workoutSegments": [],
            }

        def unschedule_workout(self, sched_id: str):
            self.calls.append(("unschedule", str(sched_id)))

        def delete_workout(self, wk_id: str):
            self.calls.append(("delete", str(wk_id)))

    fake = OverlappingGarminClient()
    stats = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats == {"updated": 0, "deleted": 0, "imported": 2}

    # Re-syncing must not duplicate either occurrence
    stats2 = garmin_service._sync_calendar_from_garmin(fake, date(2026, 12, 2))
    assert stats2 == {"updated": 0, "deleted": 0, "imported": 0}
    planned = list_planned_workouts()
    assert len(planned) == 2

    # Deleting one occurrence must ONLY unschedule it, keeping the shared template for the other date
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})
    with TestClient(app) as client:
        res = client.delete(f"/api/workouts/{planned[0]['id']}")
        assert res.status_code == 200
    assert fake.calls == [("unschedule", "9001")]


def test_coach_cancelled_dates_deletes_local_and_garmin(monkeypatch) -> None:
    from app.schemas import CoachStructuredResponse
    from app.services.coach_service import coach_service

    fake = StatefulFakeGarminClient()
    monkeypatch.setattr(garmin_service, "_require_client", lambda: fake)
    monkeypatch.setattr(garmin_service, "status", lambda: {"connected": True, "mfa_pending": False, "display_name": "Teste"})

    saved = save_planned_workouts([_sample_workout("2026-12-15", "Treino Cancelavel")], status="draft")
    garmin_service.push_and_schedule_workout(saved[0])
    assert len(fake.schedules) == 1

    monkeypatch.setattr(
        coach_service,
        "generate_coach_response",
        lambda msg: (
            CoachStructuredResponse(
                reply="Treino do dia 15/12 cancelado conforme pedido.",
                proposed_workouts=[],
                cancelled_dates=["2026-12-15"],
            ),
            "gemini-test",
        ),
    )

    with TestClient(app) as client:
        res = client.post("/api/coach/chat", json={"message": "Cancele o treino do dia 15/12"})
        assert res.status_code == 200
        body = res.json()
        assert body["cancelled_count"] == 1
        assert body["planned_workouts"] == []

    assert len(fake.schedules) == 0
    assert len(fake.workouts) == 0
