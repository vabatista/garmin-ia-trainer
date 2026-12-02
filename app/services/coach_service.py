from __future__ import annotations

import logging
from datetime import date
from typing import Any

from google import genai
from google.genai import types

from app.config import settings
from app.database import (
    get_effective_gemini_api_key,
    get_profile,
    list_activities,
    list_chat_messages,
    list_health_daily,
    list_planned_workouts,
)
from app.schemas import CoachStructuredResponse

logger = logging.getLogger(__name__)

WEEKDAYS_PT = [
    "Segunda-feira",
    "Terça-feira",
    "Quarta-feira",
    "Quinta-feira",
    "Sexta-feira",
    "Sábado",
    "Domingo",
]


def _fmt_pace(sec_per_km: float | None) -> str:
    if not sec_per_km or sec_per_km <= 0:
        return "-"
    total = int(round(sec_per_km))
    return f"{total // 60}:{total % 60:02d}/km"


def _build_athlete_context() -> str:
    today = date.today()
    weekday = WEEKDAYS_PT[today.weekday()]
    profile = get_profile()
    activities = list_activities(limit=12)
    health = list_health_daily(limit=7)
    planned = list_planned_workouts()

    lines: list[str] = [
        f"DATA DE HOJE: {today.isoformat()} ({weekday})",
        "",
        "=== PERFIL DO ATLETA ===",
        f"Nome: {profile.name}",
        f"Nível: {profile.experience_level}",
        f"Objetivo: {profile.goal}",
        f"Data da prova alvo: {profile.target_race_date or 'Não definida'}",
        f"Dias disponíveis na semana: {', '.join(profile.weekly_days_available)}",
        f"FC Máxima estimada: {profile.max_hr or 'Desconhecida'} | FC Repouso: {profile.resting_hr or 'Desconhecida'}",
        f"Pace de Limiar estimado: {profile.threshold_pace or 'Desconhecido'}",
        f"Observações/Lesões: {profile.injuries_or_notes or 'Nenhuma'}",
        "",
        "=== MÉTRICAS FISIOLÓGICAS RECENTES (GARMIN) ===",
    ]

    if not health:
        lines.append("Nenhuma métrica de saúde sincronizada ainda.")
    else:
        for h in health:
            sleep_h = f"{h['sleep_seconds'] / 3600:.1f}h" if h.get("sleep_seconds") else "-"
            lines.append(
                f"- {h['date']}: Sono {sleep_h} (score {h.get('sleep_score') or '-'}), "
                f"HRV {h.get('hrv_last_night') or '-'} ({h.get('hrv_status') or '-'}), "
                f"FC Repouso {h.get('resting_hr') or '-'}, "
                f"Body Battery {h.get('body_battery_low') or '-'}-{h.get('body_battery_high') or '-'}, "
                f"Readiness {h.get('training_readiness') or '-'}"
            )

    lines.append("")
    lines.append("=== ÚLTIMAS CORRIDAS REALIZADAS (GARMIN) ===")
    if not activities:
        lines.append("Nenhuma corrida sincronizada ainda.")
    else:
        for a in activities:
            dist_km = (a.get("distance_m") or 0) / 1000.0
            dur_min = (a.get("duration_s") or 0) / 60.0
            lines.append(
                f"- {a['date']} | {a.get('name')}: {dist_km:.2f} km em {dur_min:.1f} min | "
                f"Pace {_fmt_pace(a.get('avg_pace_sec_km'))} | "
                f"FC méd/máx {a.get('avg_hr') or '-'}/{a.get('max_hr') or '-'} bpm | "
                f"Cadência {a.get('avg_cadence') or '-'} | "
                f"TE Aer/Anaer {a.get('aerobic_te') or '-'}/{a.get('anaerobic_te') or '-'}"
            )

    lines.append("")
    lines.append("=== TREINOS PLANEJADOS ATUAIS ===")
    upcoming = [p for p in planned if p["date"] >= today.isoformat()]
    if not upcoming:
        lines.append("Nenhum treino futuro planejado no momento.")
    else:
        for p in upcoming[:10]:
            lines.append(
                f"- {p['date']} [{p['status']}]: {p['name']} ({p['workout_type']}, "
                f"{p['estimated_distance_km']} km, ~{p['estimated_duration_min']} min, controle: {p['control_summary']})"
            )

    return "\n".join(lines)


SYSTEM_INSTRUCTION = """Você é um Treinador de Corrida e Fisiologista do Exercício de elite, integrando dados do Garmin Connect ao planejamento adaptativo do atleta.

REGRAS DE DECISÃO AUTÔNOMA (MUITO IMPORTANTE):
1. VOCÊ decide o melhor tipo de controle de intensidade para cada treino e para cada etapa do treino. Nunca peça para o atleta escolher entre Pace ou FC — prescreva você mesmo a melhor estratégia fisiológica:
   - Use 'heart_rate_zone' (zonas 1 ou 2) ou 'heart_rate_bpm' para rodagens leves, regenerativos, base aeróbica e longões em dias quentes/fadiga, protegendo o atleta contra deriva cardíaca.
   - Use 'pace' (faixa realista em MM:SS baseada no histórico recente do atleta) para tiros de VO2máx, intervalados, limiar de lactato (tempo run) e ritmo de prova, onde a FC demora a responder.
   - Use 'open' para aquecimento curto, recuperação parada ou trote muito leve quando apropriado, ou misture controles na mesma sessão (ex: aquecimento por FC Z1-Z2 -> tiros por Pace -> desaquecimento por FC Z1).
2. Se não houver histórico recente do Garmin sincronizado, baseie-se no perfil do atleta e seja conservador na primeira semana, usando preferencialmente FC ou percepção/pace moderado, e mencione isso na resposta.
3. Analise sempre carga, recuperação (Sono, HRV, Body Battery, FC repouso) e progressão de volume (não aumente volume semanal bruscamente >10-15%).
4. Sempre que o usuário pedir treinos, ajustes, semana de treinos ou adaptação por cansaço/agenda, preencha 'proposed_workouts' com os treinos completos e estruturados prontos para irem para o relógio Garmin. Se o usuário fizer apenas uma pergunta teórica ou pedir só análise sem alteração de agenda, deixe 'proposed_workouts' vazio ([]).
5. Se o usuário pedir para CANCELAR/REMOVER um treino de uma data específica, ou MOVER um treino de um dia para outro, inclua a data antiga (YYYY-MM-DD) em 'cancelled_dates' (sem incluir datas que já estejam em 'proposed_workouts'). Caso contrário, deixe 'cancelled_dates' vazio ([]).
6. Em 'steps', use durações em 'time' (segundos, ex: 600 para 10 min) ou 'distance' (metros, ex: 800 para 800m). Para tiros repetidos, use o bloco 'repeat' com 'iterations' e 'steps' internos.
7. Responda sempre em português do Brasil, de forma clara, objetiva e motivadora, explicando o raciocínio fisiológico por trás das decisões."""


class CoachService:
    """Gemini coach engine with automatic model fallback for free-tier stability."""

    def _get_client(self) -> genai.Client:
        api_key = get_effective_gemini_api_key()
        if not api_key:
            raise RuntimeError(
                "Chave de API do Gemini não configurada. Abra 'Configurações' no topo da página e informe sua chave."
            )
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )

    def validate_api_key(self, api_key: str) -> None:
        """Verify that a Gemini API key is accepted by the API."""
        cleaned = api_key.strip()
        if not cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("A chave de API do Gemini não pode estar vazia nem conter espaços.")
        client = genai.Client(
            api_key=cleaned,
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )
        try:
            # Fast metadata call to confirm authentication
            next(iter(client.models.list()), None)
        except Exception as exc:
            raise ValueError(f"Chave de API do Gemini inválida ou recusada: {exc}") from exc

    def generate_coach_response(self, user_message: str) -> tuple[CoachStructuredResponse, str]:
        client = self._get_client()
        context_block = _build_athlete_context()

        history_msgs = list_chat_messages(limit=8)
        history_text = ""
        if history_msgs:
            formatted = [
                f"{'ATLETA' if m['role'] == 'user' else 'TREINADOR'}: {m['content']}"
                for m in history_msgs
            ]
            history_text = "\n=== HISTÓRICO RECENTE DO CHAT ===\n" + "\n".join(formatted) + "\n"

        full_prompt = (
            f"{context_block}\n"
            f"{history_text}\n"
            f"=== MENSAGEM ATUAL DO ATLETA ===\n{user_message}"
        )

        last_error: Exception | None = None
        for model_name in settings.gemini_models:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=full_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                        response_schema=CoachStructuredResponse,
                        temperature=0.4,
                    ),
                )
                parsed = CoachStructuredResponse.model_validate_json(response.text)
                return parsed, model_name
            except Exception as exc:
                err_str = str(exc)
                if "401" in err_str or "UNAUTHENTICATED" in err_str or "API key not valid" in err_str:
                    raise RuntimeError(
                        "Chave de API do Gemini inválida (401 UNAUTHENTICATED). Abra 'Configurações' e informe uma chave válida."
                    ) from exc
                logger.warning("Modelo %s falhou (%s): %s", model_name, type(exc).__name__, err_str[:200])
                last_error = exc
                continue

        raise RuntimeError(
            f"Todos os modelos Gemini configurados falharam no momento. Último erro: {last_error}"
        )


coach_service = CoachService()
