# Garmin AI Running Coach

Aplicação web local unificada (**FastAPI + SQLite + Gemini + Garmin Connect**) para gerenciar treinamentos de corrida de forma adaptativa, analisando seus dados reais de desempenho e recuperação e agendando os treinos estruturados diretamente no calendário do seu relógio Garmin.

---

## O que é o projeto?

Os planos padrão do Garmin Connect são engessados e não se adaptam ao seu estado fisiológico diário, enquanto planejar com IAs genéricas exige cadastrar manualmente cada bloco de aquecimento, tiro e recuperação no relógio.

O **Garmin AI Running Coach** resolve isso fechando o ciclo automaticamente:

1. **Lê seus dados reais do Garmin Connect:** corridas recentes (distância, pace, FC média/máxima, cadência, Training Effect) e métricas fisiológicas diárias (Sono, VFC/HRV, Body Battery, FC de repouso e Training Readiness).
2. **Planeja e adapta com o Gemini:** a IA atua como treinador fisiologista e decide de forma autônoma a melhor estratégia de controle para cada sessão e etapa (**Pace**, **Zona/BPM de Frequência Cardíaca**, **Cadência** ou **Livre**).
3. **Sincroniza com o relógio:** traduz os treinos para o formato nativo da Garmin (`RunningWorkout` / `RepeatGroupDTO`) e agenda diretamente nas datas do seu calendário. No dia do treino, basta apertar **Start** no relógio.

---

## Arquitetura

Projeto monolítico em **processo/container único** — o FastAPI serve tanto a API REST quanto a interface web interativa na mesma porta (`8000`), sem necessidade de Node.js ou deploy em nuvem:

```text
Navegador (http://127.0.0.1:8000)
        │
        ▼
┌─────────────────────────────────────────────┐
│        FastAPI Monólito (app/main.py)       │
│  • Interface Web (templates/ + static/)     │
│  • CoachService (google-genai + fallback)   │
│  • WorkoutCompiler (DSL -> Garmin DTO)      │
│  • GarminService (Auth/MFA + Sync In/Out)   │
└───────────────┬──────────────┬──────────────┘
                │              │
                ▼              ▼
        ./data/coach.db   Garmin Connect Cloud
        ./data/garmin_tokens/   (Relógio Garmin)
```

### Estrutura de arquivos

- `app/main.py` — Servidor FastAPI, rotas REST e entrega da interface web.
- `app/services/coach_service.py` — Motor Gemini com contexto fisiológico do atleta e fallback automático entre modelos no tier gratuito.
- `app/services/workout_compiler.py` — Compilador que converte a prescrição estruturada da IA para o JSON exigido pelo Garmin Connect (`m/s`, zonas/BPM de FC, `RepeatGroupDTO`).
- `app/services/garmin_service.py` — Autenticação Garmin (com suporte a MFA/2FA), importação de corridas/saúde e sincronização bidirecional de treinos agendados.
- `app/database.py` — Persistência local em SQLite (`./data/coach.db`).
- `app/templates/index.html` e `app/static/` — Dashboard, gráfico de evolução, calendário com drag-and-drop, chat e modais de configuração.

---

## Como conseguir uma chave de API gratuita do Gemini

1. Acesse o **Google AI Studio**: https://aistudio.google.com/
2. Faça login com sua conta Google.
3. No menu lateral, clique em **Get API key** (ou **API keys**) $\rightarrow$ **Create API key**.
4. Copie a chave gerada (não é necessário cartão de crédito para usar a camada gratuita).

> **Dica:** O projeto já inclui fallback automático entre modelos (`gemini-3.8-flash`, `gemini-3-flash-preview`, `gemini-3.5-flash-lite`, etc.) para contornar eventuais picos momentâneos de demanda (`503`) no tier gratuito.

---

## Como instalar e executar localmente

### Pré-requisitos

- **Opção 1 (Local direto):** Python 3.10+ e [`uv`](https://docs.astral.sh/uv/)
- **Opção 2 (Container único):** Docker + Docker Compose

### Opção 1 — Rodar direto com `uv` (Linux/macOS)

```bash
git clone https://github.com/vabatista/garmin-ia-trainer.git
cd garmin-ia-trainer
./run.sh
```

### Opção 2 — Rodar em container único com Docker

```bash
git clone https://github.com/vabatista/garmin-ia-trainer.git
cd garmin-ia-trainer
docker compose up -d --build
```

Todos os seus dados (banco SQLite e tokens de sessão do Garmin) ficam persistidos localmente na pasta `./data`.

---

## Como usar

1. Abra **http://127.0.0.1:8000** no navegador.
2. Clique em **Configurações** (topo direito):
   - Cole sua **Chave de API do Gemini** (salva localmente no SQLite; ela é validada antes de salvar).
   - Preencha seu **Perfil do Corredor** (objetivo, nível, dias disponíveis na semana, data de prova alvo, FC/limiar se souber).
3. Clique em **Conectar Garmin**, informe seu e-mail e senha do Garmin Connect (se sua conta usar verificação em 2 etapas, o modal solicitará o código MFA) e clique em **Sincronizar**.
4. No painel **Gemini Coach**, converse com o treinador ou use os atalhos (*"Montar minha semana"*, *"Analisar último treino"*, *"Estou cansado hoje"*).
5. Revise os treinos propostos no **Calendário** (você pode alternar entre visão **Lista** e **Calendário**, além de **arrastar os treinos entre dias** para reagendar) e clique em **Enviar Pendentes para o Garmin**.
6. Se você mover um treino diretamente pelo app do Garmin Connect, basta clicar em **Sincronizar** para atualizar o calendário local.

---

## Testes automatizados

Os testes usam um diretório temporário isolado (`tests/conftest.py`) e nunca alteram seus dados reais em `./data`:

```bash
uv run pytest -v
```
