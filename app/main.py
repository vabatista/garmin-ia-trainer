from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import (
    add_chat_message,
    clear_chat_messages,
    delete_planned_workout,
    delete_setting,
    get_effective_gemini_api_key,
    get_planned_workout,
    get_planned_workouts_by_date,
    get_profile,
    init_db,
    list_activities,
    list_chat_messages,
    list_health_daily,
    list_planned_workouts,
    mask_api_key,
    save_planned_workouts,
    save_profile,
    set_setting,
)
from app.schemas import (
    AthleteProfile,
    ChatRequest,
    GarminLoginRequest,
    GarminMFARequest,
    ProfileAndSettingsUpdate,
    RescheduleWorkoutRequest,
    SyncWorkoutsRequest,
)
from app.services.coach_service import coach_service
from app.services.garmin_service import garmin_service

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title="Garmin AI Running Coach", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html")


@app.get("/api/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


def _gemini_status() -> dict[str, Any]:
    key = get_effective_gemini_api_key()
    return {
        "configured": bool(key),
        "masked": mask_api_key(key),
    }


@app.get("/api/state")
def get_app_state() -> dict[str, Any]:
    return {
        "garmin": garmin_service.status(),
        "gemini": _gemini_status(),
        "profile": get_profile().model_dump(),
        "activities": list_activities(limit=30),
        "health": list_health_daily(limit=14),
        "planned_workouts": list_planned_workouts(),
        "chat": list_chat_messages(limit=40),
    }


@app.put("/api/profile")
def update_profile(body: ProfileAndSettingsUpdate) -> dict[str, Any]:
    if body.gemini_api_key and body.gemini_api_key.strip():
        cleaned_key = body.gemini_api_key.strip()
        try:
            coach_service.validate_api_key(cleaned_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        set_setting("gemini_api_key", cleaned_key)
    profile_data = AthleteProfile(**body.model_dump(exclude={"gemini_api_key"}))
    saved = save_profile(profile_data)
    return {
        "profile": saved.model_dump(),
        "gemini": _gemini_status(),
    }


@app.delete("/api/settings/gemini")
def clear_gemini_key() -> dict[str, Any]:
    delete_setting("gemini_api_key")
    return {"gemini": _gemini_status()}


@app.post("/api/garmin/login")
def garmin_login(body: GarminLoginRequest) -> dict[str, Any]:
    try:
        res = garmin_service.login(body.email, body.password)
        return {"garmin": garmin_service.status(), **res}
    except Exception as exc:
        logger.exception("Falha no login Garmin")
        raise HTTPException(status_code=400, detail=f"Erro no login Garmin: {exc}") from exc


@app.post("/api/garmin/mfa")
def garmin_mfa(body: GarminMFARequest) -> dict[str, Any]:
    try:
        res = garmin_service.complete_mfa(body.mfa_code)
        return {"garmin": garmin_service.status(), **res}
    except Exception as exc:
        logger.exception("Falha ao validar MFA Garmin")
        raise HTTPException(status_code=400, detail=f"Erro ao validar código MFA: {exc}") from exc


@app.post("/api/garmin/logout")
def garmin_logout() -> dict[str, Any]:
    garmin_service.logout()
    return {"garmin": garmin_service.status()}


@app.post("/api/garmin/sync")
def garmin_sync() -> dict[str, Any]:
    try:
        summary = garmin_service.sync_from_garmin(activity_limit=20, health_days=7)
        return {
            "summary": summary,
            "activities": list_activities(limit=30),
            "health": list_health_daily(limit=14),
            "planned_workouts": list_planned_workouts(),
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Erro ao sincronizar Garmin: {exc}") from exc


@app.post("/api/coach/chat")
def coach_chat(body: ChatRequest) -> dict[str, Any]:
    msg = body.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Mensagem vazia.")

    user_msg = add_chat_message("user", msg)

    try:
        coach_resp, model_used = coach_service.generate_coach_response(msg)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    saved_workouts: list[dict[str, Any]] = []
    proposed_dates: set[str] = set()
    if coach_resp.proposed_workouts:
        proposed_dates = {w.date for w in coach_resp.proposed_workouts}
        saved_workouts = save_planned_workouts(
            [w.model_dump() for w in coach_resp.proposed_workouts],
            status="draft",
        )

    cancelled_count = 0
    for cancel_date in coach_resp.cancelled_dates or []:
        if not cancel_date or cancel_date in proposed_dates:
            continue
        for existing in get_planned_workouts_by_date(cancel_date):
            garmin_service.delete_workout_from_garmin(existing)
            delete_planned_workout(existing["id"])
            cancelled_count += 1

    assistant_msg = add_chat_message(
        "assistant",
        coach_resp.reply,
        proposed_workout_ids=[w["id"] for w in saved_workouts],
        model_used=model_used,
    )

    return {
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "proposed_workouts": saved_workouts,
        "cancelled_count": cancelled_count,
        "planned_workouts": list_planned_workouts(),
    }


@app.delete("/api/coach/chat")
def coach_clear_chat() -> dict[str, str]:
    clear_chat_messages()
    return {"status": "cleared"}


@app.post("/api/workouts/sync")
def sync_workouts_to_garmin(body: SyncWorkoutsRequest) -> dict[str, Any]:
    all_planned = list_planned_workouts()
    if body.workout_ids:
        targets = [w for w in all_planned if w["id"] in body.workout_ids]
    else:
        targets = [w for w in all_planned if w["status"] == "draft"]

    if not targets:
        raise HTTPException(status_code=400, detail="Nenhum treino pendente selecionado para sincronização.")

    synced_results = []
    errors = []
    for w in targets:
        try:
            res = garmin_service.push_and_schedule_workout(
                w,
                skip_if_already_synced=(w.get("status") == "draft"),
            )
            if not res.get("skipped"):
                synced_results.append(res)
        except Exception as exc:
            errors.append({"id": w["id"], "name": w["name"], "error": str(exc)})

    if errors and not synced_results:
        raise HTTPException(status_code=400, detail=f"Falha ao sincronizar: {errors[0]['error']}")

    return {
        "synced": synced_results,
        "errors": errors,
        "planned_workouts": list_planned_workouts(),
    }


@app.delete("/api/workouts/{workout_id}")
def remove_planned_workout(workout_id: int) -> dict[str, Any]:
    w = get_planned_workout(workout_id)
    if not w:
        raise HTTPException(status_code=404, detail="Treino não encontrado.")

    garmin_service.delete_workout_from_garmin(w)
    delete_planned_workout(workout_id)
    return {"planned_workouts": list_planned_workouts()}


@app.patch("/api/workouts/{workout_id}/reschedule")
def reschedule_planned_workout(workout_id: int, body: RescheduleWorkoutRequest) -> dict[str, Any]:
    w = get_planned_workout(workout_id)
    if not w:
        raise HTTPException(status_code=404, detail="Treino não encontrado.")

    try:
        res = garmin_service.reschedule_workout(w, body.new_date)
    except Exception as exc:
        logger.exception("Erro ao reagendar treino %s para %s", workout_id, body.new_date)
        raise HTTPException(status_code=400, detail=f"Erro ao reagendar treino: {exc}") from exc

    return {
        "rescheduled": res,
        "planned_workouts": list_planned_workouts(),
    }
