from __future__ import annotations

from typing import Any
from garminconnect.workout import (
    ConditionType,
    ExecutableStep,
    RepeatGroup,
    RunningWorkout,
    StepType,
    TargetType,
    WorkoutSegment,
)

from app.schemas import (
    ExecutableStepDSL,
    PlannedWorkoutDSL,
    RepeatBlockDSL,
    StepTargetDSL,
)

STEP_TYPE_MAP = {
    "warmup": (StepType.WARMUP, "warmup", 1),
    "cooldown": (StepType.COOLDOWN, "cooldown", 2),
    "interval": (StepType.INTERVAL, "interval", 3),
    "recovery": (StepType.RECOVERY, "recovery", 4),
    "rest": (StepType.REST, "rest", 5),
}


def pace_str_to_mps(pace_str: str) -> float:
    """Convert 'MM:SS' min/km pace string into meters per second (m/s) for Garmin API."""
    cleaned = pace_str.strip()
    parts = cleaned.split(":")
    if len(parts) != 2:
        raise ValueError(f"Formato de pace inválido '{pace_str}'. Use MM:SS (ex: 4:30).")
    minutes = int(parts[0])
    seconds = int(parts[1])
    total_sec = minutes * 60 + seconds
    if total_sec <= 0:
        raise ValueError("Pace deve ser maior que zero.")
    return round(1000.0 / total_sec, 4)


def _build_target(target: StepTargetDSL) -> dict[str, Any]:
    """Build Garmin targetType and target value fields."""
    if target.type == "pace" and target.min_pace and target.max_pace:
        # In Garmin speed.zone: targetValueOne = slower speed (m/s), targetValueTwo = faster speed (m/s)
        v_fast = pace_str_to_mps(target.min_pace)
        v_slow = pace_str_to_mps(target.max_pace)
        low = min(v_slow, v_fast)
        high = max(v_slow, v_fast)
        return {
            "targetType": {
                "workoutTargetTypeId": TargetType.SPEED,
                "workoutTargetTypeKey": "speed.zone",
                "displayOrder": 5,
            },
            "targetValueOne": low,
            "targetValueTwo": high,
        }

    if target.type == "heart_rate_bpm" and target.min_value is not None and target.max_value is not None:
        low = min(float(target.min_value), float(target.max_value))
        high = max(float(target.min_value), float(target.max_value))
        return {
            "targetType": {
                "workoutTargetTypeId": TargetType.HEART_RATE,
                "workoutTargetTypeKey": "heart.rate.zone",
                "displayOrder": 4,
            },
            "targetValueOne": low,
            "targetValueTwo": high,
        }

    if target.type == "heart_rate_zone" and target.zone is not None:
        return {
            "targetType": {
                "workoutTargetTypeId": TargetType.HEART_RATE,
                "workoutTargetTypeKey": "heart.rate.zone",
                "displayOrder": 4,
            },
            "zoneNumber": int(target.zone),
        }

    if target.type == "cadence" and target.min_value is not None and target.max_value is not None:
        low = min(float(target.min_value), float(target.max_value))
        high = max(float(target.min_value), float(target.max_value))
        return {
            "targetType": {
                "workoutTargetTypeId": TargetType.CADENCE,
                "workoutTargetTypeKey": "cadence",
                "displayOrder": 3,
            },
            "targetValueOne": low,
            "targetValueTwo": high,
        }

    return {
        "targetType": {
            "workoutTargetTypeId": TargetType.NO_TARGET,
            "workoutTargetTypeKey": "no.target",
            "displayOrder": 1,
        }
    }


def _build_end_condition(step: ExecutableStepDSL) -> tuple[dict[str, Any], float | None]:
    dur = step.duration
    if dur.type == "distance":
        return (
            {
                "conditionTypeId": ConditionType.DISTANCE,
                "conditionTypeKey": "distance",
                "displayOrder": 1,
                "displayable": True,
            },
            float(dur.value or 1000.0),
        )
    if dur.type == "lap_button":
        return (
            {
                "conditionTypeId": 1,
                "conditionTypeKey": "lap.button",
                "displayOrder": 1,
                "displayable": True,
            },
            None,
        )
    # Default: time in seconds
    return (
        {
            "conditionTypeId": ConditionType.TIME,
            "conditionTypeKey": "time",
            "displayOrder": 2,
            "displayable": True,
        },
        float(dur.value or 300.0),
    )


def _compile_executable_step(step: ExecutableStepDSL, step_order: int, child_step_id: int | None = None) -> ExecutableStep:
    step_id, step_key, display_order = STEP_TYPE_MAP[step.step_type]
    end_cond, end_val = _build_end_condition(step)
    target_kwargs = _build_target(step.target)

    extra_kwargs: dict[str, Any] = {}
    if step.notes:
        extra_kwargs["description"] = step.notes[:200]

    return ExecutableStep(
        stepOrder=step_order,
        childStepId=child_step_id,
        stepType={
            "stepTypeId": step_id,
            "stepTypeKey": step_key,
            "displayOrder": display_order,
        },
        endCondition=end_cond,
        endConditionValue=end_val,
        **target_kwargs,
        **extra_kwargs,
    )


def compile_workout_to_garmin_dict(workout: PlannedWorkoutDSL) -> dict[str, Any]:
    """Compile a PlannedWorkoutDSL into a Garmin Connect RunningWorkout JSON payload."""
    compiled_steps: list[ExecutableStep | RepeatGroup] = []
    order = 1

    for item in workout.steps:
        if isinstance(item, RepeatBlockDSL):
            inner_steps: list[ExecutableStep | RepeatGroup] = []
            for idx, sub in enumerate(item.steps, start=1):
                inner_steps.append(_compile_executable_step(sub, step_order=idx, child_step_id=order))
            compiled_steps.append(
                RepeatGroup(
                    stepOrder=order,
                    stepType={
                        "stepTypeId": StepType.REPEAT,
                        "stepTypeKey": "repeat",
                        "displayOrder": 6,
                    },
                    numberOfIterations=item.iterations,
                    workoutSteps=inner_steps,
                    endCondition={
                        "conditionTypeId": ConditionType.ITERATIONS,
                        "conditionTypeKey": "iterations",
                        "displayOrder": 7,
                        "displayable": False,
                    },
                    endConditionValue=float(item.iterations),
                )
            )
        else:
            compiled_steps.append(_compile_executable_step(item, step_order=order))
        order += 1

    running_workout = RunningWorkout(
        workoutName=workout.name[:80],
        description=f"[{workout.control_summary}] {workout.rationale}"[:500],
        estimatedDurationInSecs=max(60, int(workout.estimated_duration_min * 60)),
        workoutSegments=[
            WorkoutSegment(
                segmentOrder=1,
                sportType={
                    "sportTypeId": 1,
                    "sportTypeKey": "running",
                    "displayOrder": 1,
                },
                workoutSteps=compiled_steps,
            )
        ],
    )
    return running_workout.to_dict()


_GARMIN_STEP_TYPE_REVERSE = {
    "warmup": "warmup",
    "cooldown": "cooldown",
    "interval": "interval",
    "recovery": "recovery",
    "rest": "rest",
}


def mps_to_pace_str(mps: float) -> str:
    """Convert meters per second (m/s) from Garmin API into 'MM:SS' min/km pace string."""
    if mps <= 0:
        return "0:00"
    total_sec = int(round(1000.0 / mps))
    mins, secs = divmod(total_sec, 60)
    return f"{mins}:{secs:02d}"


def _parse_garmin_step(raw_step: dict[str, Any]) -> dict[str, Any] | None:
    """Convert a single Garmin ExecutableStepDTO dict into an ExecutableStepDSL dict."""
    step_key = ((raw_step.get("stepType") or {}).get("stepTypeKey") or "interval").lower()
    step_type = _GARMIN_STEP_TYPE_REVERSE.get(step_key, "interval")

    end_cond_key = ((raw_step.get("endCondition") or {}).get("conditionTypeKey") or "lap.button").lower()
    end_val = raw_step.get("endConditionValue")
    if end_cond_key == "distance" and end_val is not None:
        duration = {"type": "distance", "value": float(end_val)}
    elif end_cond_key == "time" and end_val is not None:
        duration = {"type": "time", "value": float(end_val)}
    else:
        duration = {"type": "lap_button", "value": None}

    target_key = ((raw_step.get("targetType") or {}).get("workoutTargetTypeKey") or "no.target").lower()
    v1 = raw_step.get("targetValueOne")
    v2 = raw_step.get("targetValueTwo")
    zone = raw_step.get("zoneNumber")

    if target_key == "speed.zone" and v1 and v2:
        # Higher m/s = faster pace (smaller MM:SS)
        fast_mps = max(float(v1), float(v2))
        slow_mps = min(float(v1), float(v2))
        target: dict[str, Any] = {
            "type": "pace",
            "min_pace": mps_to_pace_str(fast_mps),
            "max_pace": mps_to_pace_str(slow_mps),
        }
    elif target_key == "heart.rate.zone":
        if zone is not None:
            target = {"type": "heart_rate_zone", "zone": max(1, min(5, int(zone)))}
        elif v1 is not None and v2 is not None:
            target = {
                "type": "heart_rate_bpm",
                "min_value": min(float(v1), float(v2)),
                "max_value": max(float(v1), float(v2)),
            }
        else:
            target = {"type": "open"}
    elif target_key == "cadence" and v1 is not None and v2 is not None:
        target = {
            "type": "cadence",
            "min_value": min(float(v1), float(v2)),
            "max_value": max(float(v1), float(v2)),
        }
    else:
        target = {"type": "open"}

    return {
        "kind": "step",
        "step_type": step_type,
        "duration": duration,
        "target": target,
        "notes": raw_step.get("description") or None,
    }


def parse_garmin_workout_to_dsl_fields(
    garmin_workout: dict[str, Any],
    date_str: str,
    fallback_title: str = "Treino Garmin",
) -> dict[str, Any]:
    """Convert a Garmin Connect workout JSON payload into planned_workouts fields."""
    name = str(garmin_workout.get("workoutName") or fallback_title or "Treino Garmin").strip()[:80]
    description = str(garmin_workout.get("description") or "").strip()

    est_dur_secs = float(garmin_workout.get("estimatedDurationInSecs") or 0)
    est_dur_min = max(5, min(360, int(round(est_dur_secs / 60.0)))) if est_dur_secs > 0 else 30

    est_dist_m = float(garmin_workout.get("estimatedDistanceInMeters") or 0)
    est_dist_km = round(est_dist_m / 1000.0, 2) if est_dist_m > 0 else 0.0

    parsed_steps: list[dict[str, Any]] = []
    segments = garmin_workout.get("workoutSegments") or []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        for raw_item in seg.get("workoutSteps") or []:
            if not isinstance(raw_item, dict):
                continue
            item_type = raw_item.get("type")
            step_key = ((raw_item.get("stepType") or {}).get("stepTypeKey") or "").lower()
            if item_type == "RepeatGroupDTO" or step_key == "repeat":
                inner = []
                for sub in raw_item.get("workoutSteps") or []:
                    if isinstance(sub, dict):
                        parsed_sub = _parse_garmin_step(sub)
                        if parsed_sub:
                            inner.append(parsed_sub)
                if inner:
                    iters = int(raw_item.get("numberOfIterations") or raw_item.get("endConditionValue") or 1)
                    parsed_steps.append(
                        {
                            "kind": "repeat",
                            "iterations": max(1, min(50, iters)),
                            "steps": inner,
                        }
                    )
            else:
                parsed_step = _parse_garmin_step(raw_item)
                if parsed_step:
                    parsed_steps.append(parsed_step)

    return {
        "date": date_str,
        "name": name,
        "workout_type": "easy",
        "rationale": description or "Importado do calendário do Garmin Connect.",
        "control_summary": "Garmin Connect",
        "estimated_duration_min": est_dur_min,
        "estimated_distance_km": est_dist_km,
        "steps": parsed_steps,
    }
