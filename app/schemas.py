from __future__ import annotations

from typing import Literal, Union
from pydantic import BaseModel, Field


# ============================================================================
# Workout DSL (Generated autonomously by Gemini -> Compiled to Garmin DTO)
# ============================================================================


class StepDurationDSL(BaseModel):
    """How a workout step ends."""

    type: Literal["time", "distance", "lap_button"] = Field(
        description="Tipo de término da etapa: 'time' (segundos), 'distance' (metros) ou 'lap_button' (livre até apertar lap)."
    )
    value: float | None = Field(
        default=None,
        description="Valor numérico: segundos para 'time', metros para 'distance'. Nulo para 'lap_button'.",
    )


class StepTargetDSL(BaseModel):
    """Intensity target chosen autonomously by the LLM for each step."""

    type: Literal["pace", "heart_rate_bpm", "heart_rate_zone", "cadence", "open"] = Field(
        default="open",
        description=(
            "Controle escolhido pela IA: 'pace' (min/km), 'heart_rate_bpm' (BPM exato), "
            "'heart_rate_zone' (zona 1-5), 'cadence' (ppm) ou 'open' (livre)."
        ),
    )
    min_pace: str | None = Field(
        default=None,
        description="Ritmo mais rápido do intervalo em 'MM:SS' (ex: '4:20'). Obrigatório se type='pace'.",
    )
    max_pace: str | None = Field(
        default=None,
        description="Ritmo mais lento do intervalo em 'MM:SS' (ex: '4:35'). Obrigatório se type='pace'.",
    )
    min_value: float | None = Field(
        default=None,
        description="Valor mínimo (BPM para heart_rate_bpm ou ppm para cadence).",
    )
    max_value: float | None = Field(
        default=None,
        description="Valor máximo (BPM para heart_rate_bpm ou ppm para cadence).",
    )
    zone: int | None = Field(
        default=None,
        ge=1,
        le=5,
        description="Zona de FC (1 a 5) quando type='heart_rate_zone'.",
    )


class ExecutableStepDSL(BaseModel):
    """A single workout step."""

    kind: Literal["step"] = "step"
    step_type: Literal["warmup", "interval", "recovery", "rest", "cooldown"]
    duration: StepDurationDSL
    target: StepTargetDSL = Field(default_factory=StepTargetDSL)
    notes: str | None = Field(
        default=None,
        description="Instrução curta para exibir no card e nas notas do relógio.",
    )


class RepeatBlockDSL(BaseModel):
    """A repeat loop of workout steps (e.g., 6x [800m fast + 2min jog])."""

    kind: Literal["repeat"] = "repeat"
    iterations: int = Field(ge=1, le=50)
    steps: list[ExecutableStepDSL] = Field(min_length=1)


WorkoutStepItem = Union[ExecutableStepDSL, RepeatBlockDSL]


class PlannedWorkoutDSL(BaseModel):
    """Complete structured workout for a specific date."""

    date: str = Field(description="Data agendada no formato YYYY-MM-DD.")
    name: str = Field(description="Nome curto do treino (ex: 'Tiros VO2 6x800m').")
    workout_type: Literal["easy", "recovery", "long", "tempo", "intervals", "fartlek", "race", "rest"] = "easy"
    rationale: str = Field(
        description="Explicação fisiológica de por que este treino e este tipo de alvo (FC vs Pace) foram escolhidos."
    )
    control_summary: str = Field(
        description="Resumo curto do controle usado (ex: 'Por FC (Z2)', 'Por Pace (4:20-4:35)', 'Misto (FC + Pace)')."
    )
    estimated_duration_min: int = Field(ge=5, le=360)
    estimated_distance_km: float = Field(ge=0.0, le=100.0)
    steps: list[WorkoutStepItem] = Field(default_factory=list)


class CoachStructuredResponse(BaseModel):
    """Structured output returned by Gemini when proposing or adapting workouts."""

    reply: str = Field(description="Resposta em português conversando com o atleta sobre a análise e o plano.")
    proposed_workouts: list[PlannedWorkoutDSL] = Field(
        default_factory=list,
        description="Lista de treinos estruturados propostos para aprovação e sincronização no Garmin.",
    )
    cancelled_dates: list[str] = Field(
        default_factory=list,
        description=(
            "Lista de datas (YYYY-MM-DD) cujos treinos planejados devem ser removidos/cancelados "
            "(ex: quando o atleta pede para cancelar um treino ou mover um treino de um dia para outro)."
        ),
    )


# ============================================================================
# Athlete Profile & API Schemas
# ============================================================================


class AthleteProfile(BaseModel):
    name: str = "Corredor"
    goal: str = "Melhorar condicionamento e evoluir nos 10 km"
    target_race_date: str | None = None
    weekly_days_available: list[str] = Field(
        default_factory=lambda: ["Terça", "Quinta", "Sábado", "Domingo"]
    )
    max_hr: int | None = None
    resting_hr: int | None = None
    threshold_pace: str | None = None
    injuries_or_notes: str = ""
    experience_level: Literal["iniciante", "intermediario", "avancado"] = "intermediario"


class GarminLoginRequest(BaseModel):
    email: str
    password: str


class GarminMFARequest(BaseModel):
    mfa_code: str


class ChatRequest(BaseModel):
    message: str
    include_plan_proposal: bool = True


class SyncWorkoutsRequest(BaseModel):
    workout_ids: list[int] | None = None


class RescheduleWorkoutRequest(BaseModel):
    new_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class ProfileAndSettingsUpdate(AthleteProfile):
    gemini_api_key: str | None = None
