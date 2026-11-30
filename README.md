# Garmin AI Running Coach

Aplicação web local unificada (**FastAPI + SQLite + Gemini + Garmin Connect**) para planejamento adaptativo de treinos de corrida.

## Funcionalidades

- **Sincronização bidirecional com o Garmin Connect:** Importa corridas recentes, métricas de sono, VFC/HRV, Body Battery, FC de repouso e prontidão, além de enviar e sincronizar o calendário de treinos estruturados.
- **Treinador Autônomo com Gemini:** Analisa seu histórico real e decide automaticamente a melhor estrutura e controle de intensidade para cada sessão (Pace, Zona/BPM de FC, Cadência ou Livre).
- **Calendário Interativo (Lista & Mensal):** Alterne entre visão em lista e calendário mensal com **arrastar e soltar (drag-and-drop)** para reagendar treinos entre dias (atualizando o Garmin Connect automaticamente).
- **100% Local:** Banco SQLite (`./data/coach.db`) e tokens Garmin (`./data/garmin_tokens/`) armazenados apenas localmente. A chave de API do Gemini é configurada diretamente pela interface web.

## Como rodar localmente

### Opção 1 — Local com `uv`
```bash
./run.sh
```

### Opção 2 — Container único com Docker
```bash
docker compose up -d --build
```

Acesse **http://127.0.0.1:8000** no navegador, conecte sua conta Garmin e informe sua `GEMINI_API_KEY` em **Configurações**.

## Testes
```bash
uv run pytest -v
```
