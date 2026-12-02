const DAYS_OF_WEEK = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo'];

let appState = {
  garmin: { connected: false, mfa_pending: false, display_name: null },
  gemini: { configured: false, masked: '' },
  profile: null,
  activities: [],
  health: [],
  planned_workouts: [],
  chat: [],
};

let runsChartInstance = null;
let plannedViewMode = localStorage.getItem('plannedViewMode') || 'calendar';
let paceOnlyRunMode = localStorage.getItem('paceOnlyRunMode') === 'true';
let calendarCursor = new Date();
let draggedWorkoutId = null;
let isGarminBusy = false;

// ============================================================================
// Bootstrap & API Helpers
// ============================================================================

document.addEventListener('DOMContentLoaded', () => {
  const paceToggle = document.getElementById('toggle-run-only-pace');
  if (paceToggle) paceToggle.checked = paceOnlyRunMode;
  lucide.createIcons();
  loadState();
});

function togglePaceMode(enabled) {
  paceOnlyRunMode = Boolean(enabled);
  localStorage.setItem('paceOnlyRunMode', String(paceOnlyRunMode));
  renderChart();
  renderActivities();
  lucide.createIcons();
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Erro HTTP ${res.status}`);
  }
  return data;
}

function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  const colors = {
    info: 'bg-sky-900/90 border-sky-500/40 text-sky-100',
    success: 'bg-emerald-900/90 border-emerald-500/40 text-emerald-100',
    error: 'bg-rose-900/90 border-rose-500/40 text-rose-100',
  };
  const el = document.createElement('div');
  el.className = `px-4 py-3 rounded-xl border text-xs font-medium shadow-xl backdrop-blur ${colors[type] || colors.info}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

async function loadState() {
  try {
    appState = await api('/api/state');
    renderAll();
  } catch (err) {
    showToast(`Erro ao carregar estado: ${err.message}`, 'error');
  }
}

function renderAll() {
  renderGarminStatus();
  renderKPIs();
  renderChart();
  renderPlannedWorkouts();
  renderActivities();
  renderChat();
  lucide.createIcons();
}

// ============================================================================
// Garmin Status & Auth Modal
// ============================================================================

function renderGarminStatus() {
  const dot = document.getElementById('garmin-status-dot');
  const text = document.getElementById('garmin-status-text');
  const syncBtn = document.getElementById('btn-sync-garmin');
  const modalBtnLabel = document.getElementById('btn-open-garmin-label');

  if (appState.garmin.connected) {
    dot.className = 'w-2 h-2 rounded-full bg-emerald-400 shadow-sm shadow-emerald-400';
    text.textContent = appState.garmin.display_name || 'Garmin Conectado';
    syncBtn.classList.remove('hidden');
    syncBtn.classList.add('flex');
    modalBtnLabel.textContent = 'Conta Garmin';
  } else {
    dot.className = 'w-2 h-2 rounded-full bg-slate-500';
    text.textContent = 'Garmin desconectado';
    syncBtn.classList.add('hidden');
    syncBtn.classList.remove('flex');
    modalBtnLabel.textContent = 'Conectar Garmin';
  }
}

function openGarminModal() {
  const modal = document.getElementById('garmin-modal');
  const connectedView = document.getElementById('garmin-connected-view');
  const loginForm = document.getElementById('garmin-login-form');
  const mfaForm = document.getElementById('garmin-mfa-form');
  const errBox = document.getElementById('garmin-modal-error');
  errBox.classList.add('hidden');
  errBox.textContent = '';

  modal.classList.remove('hidden');
  if (appState.garmin.connected) {
    connectedView.classList.remove('hidden');
    connectedView.classList.add('flex');
    loginForm.classList.add('hidden');
    mfaForm.classList.add('hidden');
    document.getElementById('garmin-modal-user').textContent = appState.garmin.display_name || 'Atleta';
  } else if (appState.garmin.mfa_pending) {
    connectedView.classList.add('hidden');
    loginForm.classList.add('hidden');
    mfaForm.classList.remove('hidden');
    mfaForm.classList.add('flex');
  } else {
    connectedView.classList.add('hidden');
    mfaForm.classList.add('hidden');
    loginForm.classList.remove('hidden');
    loginForm.classList.add('flex');
  }
}

function closeGarminModal() {
  document.getElementById('garmin-modal').classList.add('hidden');
}

async function handleGarminLogin(e) {
  e.preventDefault();
  const btn = document.getElementById('btn-garmin-login');
  const errBox = document.getElementById('garmin-modal-error');
  errBox.classList.add('hidden');
  errBox.textContent = '';
  btn.disabled = true;
  btn.textContent = 'Conectando...';
  try {
    const email = document.getElementById('garmin-email').value;
    const password = document.getElementById('garmin-password').value;
    const res = await api('/api/garmin/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    });
    appState.garmin = res.garmin;
    renderGarminStatus();

    if (res.status === 'needs_mfa') {
      showToast('Digite o código MFA enviado pela Garmin.', 'info');
      openGarminModal();
    } else {
      showToast('Garmin Connect conectado com sucesso!', 'success');
      closeGarminModal();
      await syncFromGarmin();
    }
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove('hidden');
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = 'Conectar';
  }
}

async function handleGarminMFA(e) {
  e.preventDefault();
  const btn = document.getElementById('btn-garmin-mfa');
  const errBox = document.getElementById('garmin-modal-error');
  errBox.classList.add('hidden');
  errBox.textContent = '';
  btn.disabled = true;
  btn.textContent = 'Validando...';
  try {
    const mfa_code = document.getElementById('garmin-mfa-code').value;
    const res = await api('/api/garmin/mfa', {
      method: 'POST',
      body: JSON.stringify({ mfa_code }),
    });
    appState.garmin = res.garmin;
    renderGarminStatus();
    showToast('MFA validado! Garmin conectado.', 'success');
    closeGarminModal();
    await syncFromGarmin();
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove('hidden');
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = 'Validar Código';
  }
}

async function logoutGarmin() {
  try {
    const res = await api('/api/garmin/logout', { method: 'POST' });
    appState.garmin = res.garmin;
    renderGarminStatus();
    closeGarminModal();
    showToast('Garmin desconectado.', 'info');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function syncFromGarmin() {
  if (isGarminBusy) return;
  isGarminBusy = true;
  const btn = document.getElementById('btn-sync-garmin');
  const syncAllBtn = document.getElementById('btn-sync-all-workouts');
  btn.disabled = true;
  if (syncAllBtn) syncAllBtn.disabled = true;
  const origHtml = btn.innerHTML;
  btn.innerHTML = '<span>Sincronizando...</span>';
  try {
    const res = await api('/api/garmin/sync', { method: 'POST' });
    appState.activities = res.activities;
    appState.health = res.health;
    if (res.planned_workouts) {
      appState.planned_workouts = res.planned_workouts;
    }
    renderKPIs();
    renderChart();
    renderPlannedWorkouts();
    renderActivities();
    lucide.createIcons();
    const extras = [];
    if (res.summary.activities_deleted) extras.push(`${res.summary.activities_deleted} corrida(s) removida(s)`);
    if (res.summary.schedule_imported) extras.push(`${res.summary.schedule_imported} treino(s) importado(s)`);
    if (res.summary.schedule_updated) extras.push(`${res.summary.schedule_updated} agendamento(s) atualizado(s)`);
    if (res.summary.schedule_deleted) extras.push(`${res.summary.schedule_deleted} treino(s) removido(s)`);
    const extraMsg = extras.length ? `, ${extras.join(', ')}` : '';
    showToast(`Sincronizado: ${res.summary.activities_synced} corridas, ${res.summary.health_days_synced} dias de saúde${extraMsg}.`, 'success');
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    isGarminBusy = false;
    btn.disabled = false;
    if (syncAllBtn) syncAllBtn.disabled = false;
    btn.innerHTML = origHtml;
    lucide.createIcons();
  }
}

// ============================================================================
// KPIs & Chart
// ============================================================================

function formatPace(secPerKm) {
  if (!secPerKm || secPerKm <= 0) return '--';
  const total = Math.round(secPerKm);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}/km`;
}

function renderKPIs() {
  const cutoff = new Date();
  cutoff.setDate(cutoff.getDate() - 7);
  const cutoffStr = cutoff.toISOString().slice(0, 10);

  const recentRuns = appState.activities.filter(a => a.date >= cutoffStr);
  const totalKm = recentRuns.reduce((acc, a) => acc + (a.distance_m || 0) / 1000, 0);
  document.getElementById('kpi-volume').textContent = `${totalKm.toFixed(1)} km`;
  document.getElementById('kpi-runs-count').textContent = `${recentRuns.length} corrida(s)`;

  const latestHealth = appState.health[0] || {};
  document.getElementById('kpi-sleep').textContent = latestHealth.sleep_seconds
    ? `${(latestHealth.sleep_seconds / 3600).toFixed(1)}h`
    : '--';
  document.getElementById('kpi-sleep-score').textContent = `Score: ${latestHealth.sleep_score ?? '--'}`;

  document.getElementById('kpi-hrv').textContent = latestHealth.hrv_last_night ? `${Math.round(latestHealth.hrv_last_night)} ms` : '--';
  document.getElementById('kpi-hrv-status').textContent = `Status: ${latestHealth.hrv_status || '--'}`;

  document.getElementById('kpi-bb').textContent =
    latestHealth.body_battery_high != null ? `${latestHealth.body_battery_low ?? '--'}-${latestHealth.body_battery_high}` : '--';
  document.getElementById('kpi-rhr').textContent = `FC Rep: ${latestHealth.resting_hr ?? '--'} bpm`;

  document.getElementById('kpi-readiness').textContent = latestHealth.training_readiness != null ? `${latestHealth.training_readiness}/100` : '--';
}

function renderChart() {
  const ctx = document.getElementById('runsChart').getContext('2d');

  if (runsChartInstance) {
    runsChartInstance.destroy();
  }

  // Build continuous daily timeline for the last 14 days (including rest days)
  const DAYS_WINDOW = 14;
  const today = new Date();
  today.setHours(0, 0, 0, 0);

  const byDate = {};
  for (const a of (appState.activities || [])) {
    if (!a.date) continue;
    if (!byDate[a.date]) {
      byDate[a.date] = { distM: 0, durS: 0, paceDistM: 0, paceDurS: 0 };
    }
    byDate[a.date].distM += Number(a.distance_m || 0);
    byDate[a.date].durS += Number(a.duration_s || 0);
    if (paceOnlyRunMode) {
      byDate[a.date].paceDistM += Number(a.run_distance_m ?? a.distance_m ?? 0);
      byDate[a.date].paceDurS += Number(a.run_duration_s ?? a.duration_s ?? 0);
    } else {
      byDate[a.date].paceDistM += Number(a.distance_m || 0);
      byDate[a.date].paceDurS += Number(a.duration_s || 0);
    }
  }

  const labels = [];
  const distances = [];
  const pacesMin = [];
  const paceLabels = [];

  for (let offset = DAYS_WINDOW - 1; offset >= 0; offset--) {
    const d = new Date(today);
    d.setDate(today.getDate() - offset);
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const iso = `${yyyy}-${mm}-${dd}`;

    labels.push(`${dd}/${mm}`);
    const agg = byDate[iso];
    if (agg && agg.distM > 0) {
      const km = agg.distM / 1000;
      distances.push(Number(km.toFixed(2)));
      const paceKm = agg.paceDistM / 1000;
      if (agg.paceDurS > 0 && paceKm > 0) {
        const secPerKm = agg.paceDurS / paceKm;
        pacesMin.push(Number((secPerKm / 60).toFixed(2)));
        const tot = Math.round(secPerKm);
        paceLabels.push(`${Math.floor(tot / 60)}:${String(tot % 60).padStart(2, '0')}`);
      } else {
        pacesMin.push(null);
        paceLabels.push('');
      }
    } else {
      distances.push(0);
      pacesMin.push(null);
      paceLabels.push('');
    }
  }

  const plugins = typeof ChartDataLabels !== 'undefined' ? [ChartDataLabels] : [];

  runsChartInstance = new Chart(ctx, {
    type: 'bar',
    plugins,
    data: {
      labels,
      datasets: [
        {
          label: 'Distância (km)',
          data: distances,
          backgroundColor: 'rgba(56, 189, 248, 0.5)',
          borderColor: '#38bdf8',
          borderWidth: 1,
          borderRadius: 6,
          yAxisID: 'y',
          order: 2,
          datalabels: {
            display: context => (context.dataset.data[context.dataIndex] || 0) > 0,
            anchor: 'end',
            align: 'end',
            offset: 2,
            color: '#7dd3fc',
            font: { size: 10, weight: '600' },
            formatter: val => `${Number(val).toFixed(1)} km`,
          },
        },
        {
          label: 'Pace (min/km)',
          data: pacesMin,
          type: 'line',
          borderColor: '#10b981',
          backgroundColor: '#10b981',
          pointRadius: 4,
          pointHoverRadius: 6,
          spanGaps: true,
          tension: 0.25,
          yAxisID: 'y1',
          order: 1,
          datalabels: {
            display: context => context.dataset.data[context.dataIndex] != null,
            anchor: 'end',
            align: 'top',
            offset: 4,
            color: '#6ee7b7',
            backgroundColor: 'rgba(11, 15, 25, 0.75)',
            borderRadius: 4,
            padding: { top: 1, bottom: 1, left: 4, right: 4 },
            font: { size: 10, weight: '600' },
            formatter: (_val, context) => paceLabels[context.dataIndex] || '',
          },
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      layout: {
        padding: { top: 22 },
      },
      plugins: {
        legend: { labels: { color: '#94a3b8', font: { size: 11 } } },
        tooltip: {
          callbacks: {
            label: context => {
              if (context.datasetIndex === 0) {
                return `Distância: ${Number(context.parsed.y).toFixed(2)} km`;
              }
              const pLabel = paceLabels[context.dataIndex];
              return pLabel ? `Pace: ${pLabel}/km` : '';
            },
          },
        },
      },
      scales: {
        x: {
          ticks: { color: '#94a3b8', font: { size: 10 } },
          grid: { color: 'rgba(255,255,255,0.04)' },
        },
        y: {
          position: 'left',
          beginAtZero: true,
          suggestedMax: Math.max(10, ...distances) * 1.18,
          ticks: { color: '#38bdf8' },
          grid: { color: 'rgba(255,255,255,0.05)' },
          title: { display: true, text: 'km', color: '#38bdf8', font: { size: 10 } },
        },
        y1: {
          position: 'right',
          reverse: true,
          ticks: {
            color: '#10b981',
            callback: val => {
              const totalSec = Math.round(Number(val) * 60);
              return `${Math.floor(totalSec / 60)}:${String(totalSec % 60).padStart(2, '0')}`;
            },
          },
          grid: { drawOnChartArea: false },
          title: { display: true, text: 'min/km', color: '#10b981', font: { size: 10 } },
        },
      },
    },
  });
}

// ============================================================================
// Planned Workouts & Step Visualizer
// ============================================================================

function formatStepDuration(dur) {
  if (!dur) return '';
  if (dur.type === 'distance') {
    return dur.value >= 1000 ? `${(dur.value / 1000).toFixed(2).replace(/\.00$/, '')} km` : `${Math.round(dur.value)} m`;
  }
  if (dur.type === 'lap_button') return 'Botão Lap';
  const mins = Math.round((dur.value || 0) / 60);
  const secs = Math.round((dur.value || 0) % 60);
  if (mins > 0 && secs === 0) return `${mins} min`;
  if (mins > 0) return `${mins}m${secs}s`;
  return `${secs}s`;
}

function formatStepTarget(target) {
  if (!target || target.type === 'open') return 'Livre';
  if (target.type === 'pace') return `Pace ${target.min_pace}–${target.max_pace}/km`;
  if (target.type === 'heart_rate_bpm') return `FC ${Math.round(target.min_value)}–${Math.round(target.max_value)} bpm`;
  if (target.type === 'heart_rate_zone') return `FC Zona ${target.zone}`;
  if (target.type === 'cadence') return `Cadência ${Math.round(target.min_value)}–${Math.round(target.max_value)} ppm`;
  return 'Livre';
}

const STEP_COLORS = {
  warmup: 'bg-sky-500/80',
  interval: 'bg-rose-500/85',
  recovery: 'bg-emerald-500/75',
  rest: 'bg-slate-500/70',
  cooldown: 'bg-indigo-500/75',
};

const STEP_LABELS = {
  warmup: 'Aquecimento',
  interval: 'Estímulo',
  recovery: 'Trote rec.',
  rest: 'Descanso',
  cooldown: 'Desaquecimento',
};

function renderWorkoutStepsHTML(steps) {
  if (!steps || !steps.length) return '';
  const bars = [];
  const listItems = [];

  for (const item of steps) {
    if (item.kind === 'repeat') {
      const subText = item.steps
        .map(s => `${STEP_LABELS[s.step_type] || s.step_type} ${formatStepDuration(s.duration)} (${formatStepTarget(s.target)})`)
        .join(' + ');
      listItems.push(`<li class="text-xs text-slate-300"><span class="font-semibold text-amber-300">${item.iterations}x</span> [ ${subText} ]</li>`);
      for (let i = 0; i < Math.min(item.iterations, 8); i++) {
        for (const s of item.steps) {
          bars.push(`<div class="h-2.5 flex-1 rounded-sm ${STEP_COLORS[s.step_type] || 'bg-slate-500'}" title="${STEP_LABELS[s.step_type]}"></div>`);
        }
      }
    } else {
      const label = STEP_LABELS[item.step_type] || item.step_type;
      listItems.push(`<li class="text-xs text-slate-300"><span class="font-medium text-white">${label}</span>: ${formatStepDuration(item.duration)} • <span class="text-sky-300">${formatStepTarget(item.target)}</span></li>`);
      bars.push(`<div class="h-2.5 flex-[2] rounded-sm ${STEP_COLORS[item.step_type] || 'bg-slate-500'}" title="${label}"></div>`);
    }
  }

  return `
    <div class="flex gap-1 my-2.5">${bars.join('')}</div>
    <ul class="space-y-1 pl-1">${listItems.join('')}</ul>
  `;
}

function formatDateBR(isoDate) {
  if (!isoDate || typeof isoDate !== 'string') return '';
  const parts = isoDate.slice(0, 10).split('-');
  if (parts.length !== 3) return isoDate;
  return `${parts[2]}/${parts[1]}/${parts[0]}`;
}

function setPlannedViewMode(mode) {
  plannedViewMode = mode;
  localStorage.setItem('plannedViewMode', mode);
  renderPlannedWorkouts();
  lucide.createIcons();
}

function changeCalendarMonth(delta) {
  calendarCursor = new Date(calendarCursor.getFullYear(), calendarCursor.getMonth() + delta, 1);
  renderPlannedCalendar();
  lucide.createIcons();
}

function goToTodayMonth() {
  calendarCursor = new Date();
  renderPlannedCalendar();
  lucide.createIcons();
}

function renderPlannedWorkouts() {
  const listContainer = document.getElementById('planned-workouts-list');
  const calContainer = document.getElementById('planned-workouts-calendar');
  const calToolbar = document.getElementById('calendar-toolbar');
  const syncAllBtn = document.getElementById('btn-sync-all-workouts');
  const btnList = document.getElementById('btn-view-list');
  const btnCal = document.getElementById('btn-view-calendar');

  const workouts = appState.planned_workouts || [];
  const hasDrafts = workouts.some(w => w.status === 'draft');

  if (hasDrafts) {
    syncAllBtn.classList.remove('hidden');
    syncAllBtn.classList.add('flex');
  } else {
    syncAllBtn.classList.add('hidden');
    syncAllBtn.classList.remove('flex');
  }

  if (plannedViewMode === 'calendar') {
    btnCal.className = 'flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-sky-600 text-white transition cursor-pointer';
    btnList.className = 'flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-400 hover:text-white transition cursor-pointer';
    listContainer.classList.add('hidden');
    calContainer.classList.remove('hidden');
    calToolbar.classList.remove('hidden');
    calToolbar.classList.add('flex');
    renderPlannedCalendar();
    return;
  }

  btnList.className = 'flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-sky-600 text-white transition cursor-pointer';
  btnCal.className = 'flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-400 hover:text-white transition cursor-pointer';
  calContainer.classList.add('hidden');
  calToolbar.classList.add('hidden');
  calToolbar.classList.remove('flex');
  listContainer.classList.remove('hidden');

  if (!workouts.length) {
    listContainer.innerHTML = `
      <div class="text-center py-8 text-sm text-slate-400 border border-dashed border-border rounded-xl">
        Nenhum treino planejado ainda. Peça ao Gemini Coach ao lado para montar sua semana!
      </div>`;
    return;
  }

  listContainer.innerHTML = workouts.map(w => {
    const isSynced = w.status === 'synced';
    const badge = isSynced
      ? `<span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">Sincronizado no Garmin</span>`
      : `<span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-amber-500/15 text-amber-300 border border-amber-500/30">Rascunho (Aguardando envio)</span>`;

    return `
      <div class="bg-card border border-border rounded-xl p-4">
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div class="flex items-center gap-2 flex-wrap">
              <span class="text-xs font-mono px-2 py-0.5 rounded bg-bg border border-border text-sky-300">${formatDateBR(w.date)}</span>
              <h3 class="text-sm font-semibold text-white">${escapeHtml(w.name)}</h3>
              ${badge}
            </div>
            <div class="flex flex-wrap gap-3 text-xs text-slate-400 mt-1">
              <span>~${w.estimated_distance_km} km</span>
              <span>~${w.estimated_duration_min} min</span>
              <span class="text-violet-300 font-medium">${escapeHtml(w.control_summary)}</span>
            </div>
          </div>

          <div class="flex items-center gap-1.5">
            ${!isSynced ? `
              <button onclick="syncSingleWorkout(${w.id})" class="px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium cursor-pointer">
                Enviar p/ Garmin
              </button>` : ''}
            <button onclick="deletePlanned(${w.id})" title="Remover treino" class="p-1.5 rounded-lg text-slate-400 hover:text-rose-400 hover:bg-bg cursor-pointer">
              <i data-lucide="trash-2" class="w-4 h-4"></i>
            </button>
          </div>
        </div>

        ${renderWorkoutStepsHTML(w.steps)}

        <p class="text-xs text-slate-400 mt-2.5 pt-2.5 border-t border-border/60 italic">
          "${escapeHtml(w.rationale)}"
        </p>
      </div>
    `;
  }).join('');
}

function renderPlannedCalendar() {
  const calContainer = document.getElementById('planned-workouts-calendar');
  const monthLabel = document.getElementById('calendar-month-label');

  const year = calendarCursor.getFullYear();
  const month = calendarCursor.getMonth();
  const monthName = new Intl.DateTimeFormat('pt-BR', { month: 'long', year: 'numeric' }).format(
    new Date(year, month, 1)
  );
  monthLabel.textContent = monthName;

  const firstDayOfMonth = new Date(year, month, 1);
  const startWeekday = firstDayOfMonth.getDay(); // 0 = Sun
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const prevMonthDays = new Date(year, month, 0).getDate();

  const todayStr = new Date().toISOString().slice(0, 10);

  // Index planned workouts & completed activities by YYYY-MM-DD
  const plannedByDate = {};
  for (const w of (appState.planned_workouts || [])) {
    if (!plannedByDate[w.date]) plannedByDate[w.date] = [];
    plannedByDate[w.date].push(w);
  }
  const actsByDate = {};
  for (const a of (appState.activities || [])) {
    if (!actsByDate[a.date]) actsByDate[a.date] = [];
    actsByDate[a.date].push(a);
  }

  const totalCells = Math.ceil((startWeekday + daysInMonth) / 7) * 7;
  const weekdayHeaders = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'];

  let html = `
    <div class="grid grid-cols-7 gap-1.5 mb-1.5">
      ${weekdayHeaders.map(d => `<div class="text-center text-[11px] font-semibold text-slate-400 py-1">${d}</div>`).join('')}
    </div>
    <div class="grid grid-cols-7 gap-1.5">
  `;

  for (let i = 0; i < totalCells; i++) {
    let cellDate;
    let isCurrentMonth = true;
    if (i < startWeekday) {
      const dayNum = prevMonthDays - startWeekday + i + 1;
      cellDate = new Date(year, month - 1, dayNum);
      isCurrentMonth = false;
    } else if (i >= startWeekday + daysInMonth) {
      const dayNum = i - (startWeekday + daysInMonth) + 1;
      cellDate = new Date(year, month + 1, dayNum);
      isCurrentMonth = false;
    } else {
      const dayNum = i - startWeekday + 1;
      cellDate = new Date(year, month, dayNum);
    }

    const yyyy = cellDate.getFullYear();
    const mm = String(cellDate.getMonth() + 1).padStart(2, '0');
    const dd = String(cellDate.getDate()).padStart(2, '0');
    const dateStr = `${yyyy}-${mm}-${dd}`;
    const isToday = dateStr === todayStr;

    const dayWorkouts = plannedByDate[dateStr] || [];
    const dayActs = actsByDate[dateStr] || [];

    const cellBg = isCurrentMonth ? 'bg-card/70' : 'bg-bg/40 opacity-60';
    const todayBorder = isToday ? 'border-sky-500 ring-1 ring-sky-500/40' : 'border-border';

    const workoutCards = dayWorkouts.map(w => {
      const isSynced = w.status === 'synced';
      const styleClass = isSynced
        ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-100'
        : 'bg-amber-500/15 border-amber-500/40 text-amber-100';
      const dotClass = isSynced ? 'bg-emerald-400' : 'bg-amber-400';

      return `
        <div
          draggable="true"
          data-workout-id="${w.id}"
          ondragstart="handleWorkoutDragStart(event, ${w.id})"
          ondragend="handleWorkoutDragEnd(event)"
          title="${escapeHtml(w.name)} (${w.estimated_distance_km} km • ${escapeHtml(w.control_summary)}) — Arraste para mover de dia"
          class="group rounded-lg border p-1.5 text-[11px] cursor-grab active:cursor-grabbing transition hover:brightness-110 ${styleClass}"
        >
          <div class="flex items-start justify-between gap-1">
            <div class="flex items-center gap-1 min-w-0">
              <span class="w-1.5 h-1.5 rounded-full shrink-0 ${dotClass}"></span>
              <span class="font-semibold truncate">${escapeHtml(w.name)}</span>
            </div>
            <button onclick="event.stopPropagation(); deletePlanned(${w.id})" title="Remover" class="opacity-0 group-hover:opacity-100 text-slate-300 hover:text-rose-400 shrink-0 cursor-pointer">
              <i data-lucide="x" class="w-3 h-3"></i>
            </button>
          </div>
          <div class="flex items-center justify-between text-[10px] opacity-85 mt-0.5">
            <span>${w.estimated_distance_km} km • ${w.estimated_duration_min}'</span>
            ${!isSynced ? `<button onclick="event.stopPropagation(); syncSingleWorkout(${w.id})" class="underline text-emerald-300 hover:text-emerald-200 cursor-pointer">Enviar</button>` : '<span>Garmin ✓</span>'}
          </div>
        </div>
      `;
    }).join('');

    const actBadges = dayActs.map(a => {
      const km = ((a.distance_m || 0) / 1000).toFixed(1);
      return `
        <div class="rounded-md bg-sky-500/10 border border-sky-500/25 px-1.5 py-0.5 text-[10px] text-sky-300 truncate" title="${escapeHtml(a.name || 'Corrida')}: ${km} km">
          ✓ ${km} km
        </div>
      `;
    }).join('');

    html += `
      <div
        data-date="${dateStr}"
        ondragover="handleCalendarDragOver(event)"
        ondragleave="handleCalendarDragLeave(event)"
        ondrop="handleCalendarDrop(event, '${dateStr}')"
        class="min-h-[96px] rounded-xl border p-1.5 flex flex-col gap-1 transition-colors ${cellBg} ${todayBorder}"
      >
        <div class="flex items-center justify-between px-0.5">
          <span class="text-[11px] font-semibold ${isToday ? 'text-sky-400' : 'text-slate-400'}">${cellDate.getDate()}</span>
          ${isToday ? '<span class="text-[9px] uppercase tracking-wider text-sky-400 font-bold">Hoje</span>' : ''}
        </div>
        <div class="flex flex-col gap-1 flex-1">
          ${workoutCards}
          ${actBadges}
        </div>
      </div>
    `;
  }

  html += '</div>';
  calContainer.innerHTML = html;
}

function handleWorkoutDragStart(e, workoutId) {
  draggedWorkoutId = workoutId;
  e.dataTransfer.effectAllowed = 'move';
  e.dataTransfer.setData('text/plain', String(workoutId));
  e.currentTarget.classList.add('dragging-workout');
}

function handleWorkoutDragEnd(e) {
  e.currentTarget.classList.remove('dragging-workout');
  document.querySelectorAll('.calendar-drop-active').forEach(el => el.classList.remove('calendar-drop-active'));
}

function handleCalendarDragOver(e) {
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  e.currentTarget.classList.add('calendar-drop-active');
}

function handleCalendarDragLeave(e) {
  e.currentTarget.classList.remove('calendar-drop-active');
}

async function handleCalendarDrop(e, targetDate) {
  e.preventDefault();
  e.currentTarget.classList.remove('calendar-drop-active');

  const id = draggedWorkoutId || Number(e.dataTransfer.getData('text/plain'));
  draggedWorkoutId = null;
  if (!id) return;

  const workout = (appState.planned_workouts || []).find(w => w.id === id);
  if (!workout || workout.date === targetDate) return;

  const previousDate = workout.date;
  workout.date = targetDate;
  renderPlannedCalendar();
  lucide.createIcons();

  try {
    const res = await api(`/api/workouts/${id}/reschedule`, {
      method: 'PATCH',
      body: JSON.stringify({ new_date: targetDate }),
    });
    appState.planned_workouts = res.planned_workouts;
    renderPlannedWorkouts();
    lucide.createIcons();
    const garminMsg = res.rescheduled?.garmin_updated ? ' e reagendado no Garmin Connect!' : '.';
    showToast(`Treino movido para ${targetDate}${garminMsg}`, 'success');
  } catch (err) {
    workout.date = previousDate;
    renderPlannedWorkouts();
    lucide.createIcons();
    showToast(err.message, 'error');
  }
}

async function syncAllDrafts() {
  await syncWorkouts(null);
}

async function syncSingleWorkout(id) {
  await syncWorkouts([id]);
}

async function syncWorkouts(ids) {
  if (isGarminBusy) return;
  isGarminBusy = true;
  const syncAllBtn = document.getElementById('btn-sync-all-workouts');
  const syncGarminBtn = document.getElementById('btn-sync-garmin');
  const origAllHtml = syncAllBtn ? syncAllBtn.innerHTML : '';
  if (syncAllBtn) {
    syncAllBtn.disabled = true;
    syncAllBtn.innerHTML = '<span>Enviando para o Garmin...</span>';
  }
  if (syncGarminBtn) syncGarminBtn.disabled = true;
  try {
    const res = await api('/api/workouts/sync', {
      method: 'POST',
      body: JSON.stringify({ workout_ids: ids }),
    });
    appState.planned_workouts = res.planned_workouts;
    renderPlannedWorkouts();
    lucide.createIcons();
    const okCount = res.synced.length;
    showToast(`${okCount} treino(s) enviado(s) e agendado(s) no calendário do Garmin!`, 'success');
    if (res.errors && res.errors.length) {
      showToast(`Aviso: ${res.errors[0].error}`, 'error');
    }
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    isGarminBusy = false;
    if (syncAllBtn) {
      syncAllBtn.disabled = false;
      syncAllBtn.innerHTML = origAllHtml;
    }
    if (syncGarminBtn) syncGarminBtn.disabled = false;
    lucide.createIcons();
  }
}

async function deletePlanned(id) {
  try {
    const res = await api(`/api/workouts/${id}`, { method: 'DELETE' });
    appState.planned_workouts = res.planned_workouts;
    renderPlannedWorkouts();
    lucide.createIcons();
    showToast('Treino removido.', 'info');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ============================================================================
// Completed Activities
// ============================================================================

function renderActivities() {
  const container = document.getElementById('activities-list');
  const acts = appState.activities || [];

  if (!acts.length) {
    container.innerHTML = `
      <div class="text-center py-6 text-sm text-slate-400 border border-dashed border-border rounded-xl">
        Conecte sua conta Garmin e clique em "Sincronizar" para importar suas corridas.
      </div>`;
    return;
  }

  container.innerHTML = acts.slice(0, 12).map(a => {
    const distKm = ((a.distance_m || 0) / 1000).toFixed(2);
    const durMin = Math.round((a.duration_s || 0) / 60);
    const rawPace = paceOnlyRunMode ? (a.run_pace_sec_km || a.avg_pace_sec_km) : a.avg_pace_sec_km;
    const pace = formatPace(rawPace);
    const paceSuffix = (paceOnlyRunMode && a.run_pace_sec_km && Math.abs(a.run_pace_sec_km - (a.avg_pace_sec_km || 0)) > 1)
      ? ' (corrida)'
      : '';
    return `
      <div class="bg-card border border-border rounded-xl p-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div class="flex items-center gap-2">
            <span class="text-xs font-mono text-slate-400">${a.date}</span>
            <span class="text-sm font-medium text-white">${escapeHtml(a.name || 'Corrida')}</span>
          </div>
          <div class="flex flex-wrap gap-3 text-xs text-slate-400 mt-1">
            <span class="text-sky-300 font-medium">${distKm} km</span>
            <span>${durMin} min</span>
            <span class="text-emerald-300 font-medium">${pace}${paceSuffix}</span>
            <span>FC: ${a.avg_hr ? Math.round(a.avg_hr) : '--'} bpm</span>
            <span>TE: ${a.aerobic_te ? a.aerobic_te.toFixed(1) : '--'}</span>
          </div>
        </div>
        <button onclick="analyzeActivity('${a.date}', '${escapeHtml(a.name || 'Corrida')}', '${distKm}', '${pace}')" class="px-2.5 py-1.5 rounded-lg bg-bg hover:bg-slate-800 border border-border text-xs text-violet-300 font-medium cursor-pointer">
          Analisar com Gemini
        </button>
      </div>
    `;
  }).join('');
}

function analyzeActivity(dateStr, name, distKm, pace) {
  sendQuickPrompt(`Analise minha corrida do dia ${dateStr} (${name}: ${distKm} km a ${pace}) e me diga como isso impacta meus próximos treinos.`);
}

// ============================================================================
// Coach Chat
// ============================================================================

function renderChat() {
  const container = document.getElementById('chat-messages');
  const msgs = appState.chat || [];

  if (!msgs.length) {
    container.innerHTML = `
      <div class="bg-card border border-border rounded-xl p-3.5 text-sm text-slate-300 leading-relaxed">
        Olá! Sou seu treinador de corrida com IA. Conecte seu Garmin para eu ler seu histórico, sono e VFC, ou configure seu objetivo em <strong>Perfil</strong> e me peça para montar sua semana de treinos!
      </div>`;
    return;
  }

  container.innerHTML = msgs.map(m => {
    if (m.role === 'user') {
      return `
        <div class="self-end max-w-[88%] bg-sky-600/25 border border-sky-500/30 rounded-2xl rounded-br-sm px-3.5 py-2.5 text-sm text-white whitespace-pre-wrap">
          ${escapeHtml(m.content)}
        </div>`;
    }
    const modelTag = m.model_used ? `<span class="text-[10px] text-slate-500 mt-1.5 block">Modelo: ${escapeHtml(m.model_used)}</span>` : '';
    const workoutsBadge = (m.proposed_workout_ids && m.proposed_workout_ids.length)
      ? `<div class="mt-2 text-[11px] text-emerald-300 font-medium">✓ ${m.proposed_workout_ids.length} treino(s) adicionado(s) ao calendário ao lado para sua revisão.</div>`
      : '';
    return `
      <div class="self-start max-w-[94%] bg-card border border-border rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-sm text-slate-200 leading-relaxed chat-bubble-assistant whitespace-pre-wrap">
        ${escapeHtml(m.content)}
        ${workoutsBadge}
        ${modelTag}
      </div>`;
  }).join('');

  container.scrollTop = container.scrollHeight;
}

function sendQuickPrompt(text) {
  document.getElementById('chat-input').value = text;
  handleChatSubmit(new Event('submit'));
}

async function handleChatSubmit(e) {
  e.preventDefault();
  const input = document.getElementById('chat-input');
  const btn = document.getElementById('btn-send-chat');
  const message = input.value.trim();
  if (!message) return;

  input.value = '';
  btn.disabled = true;

  // Optimistic user message
  appState.chat.push({ role: 'user', content: message });
  renderChat();

  const container = document.getElementById('chat-messages');
  const thinkingEl = document.createElement('div');
  thinkingEl.className = 'self-start bg-card border border-border rounded-2xl px-3.5 py-2.5 text-xs text-slate-400 animate-pulse';
  thinkingEl.textContent = 'Gemini analisando seus dados e prescrevendo...';
  container.appendChild(thinkingEl);
  container.scrollTop = container.scrollHeight;

  try {
    const res = await api('/api/coach/chat', {
      method: 'POST',
      body: JSON.stringify({ message }),
    });
    // Replace optimistic message with persisted state
    appState.chat.pop();
    appState.chat.push(res.user_message, res.assistant_message);
    appState.planned_workouts = res.planned_workouts;
    renderChat();
    renderPlannedWorkouts();
    lucide.createIcons();
    if (res.proposed_workouts && res.proposed_workouts.length) {
      showToast(`${res.proposed_workouts.length} treino(s) prescrito(s)! Revise no calendário e envie para o Garmin.`, 'success');
    }
  } catch (err) {
    thinkingEl.remove();
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
  }
}

async function clearChat() {
  try {
    await api('/api/coach/chat', { method: 'DELETE' });
    appState.chat = [];
    renderChat();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ============================================================================
// Athlete Profile Modal
// ============================================================================

function toggleGeminiKeyVisibility() {
  const input = document.getElementById('prof-gemini-key');
  input.type = input.type === 'password' ? 'text' : 'password';
}

function updateGeminiKeyBadge() {
  const badge = document.getElementById('gemini-key-status-badge');
  const clearBtn = document.getElementById('btn-clear-gemini-key');
  const g = appState.gemini || {};
  if (g.configured) {
    badge.textContent = `Ativa (${g.masked})`;
    badge.className = 'text-[11px] px-2 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-500/30 text-emerald-300';
    clearBtn.classList.remove('hidden');
  } else {
    badge.textContent = 'Não configurada';
    badge.className = 'text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 border border-amber-500/30 text-amber-300';
    clearBtn.classList.add('hidden');
  }
}

function openProfileModal() {
  const p = appState.profile || {};
  document.getElementById('prof-gemini-key').value = '';
  updateGeminiKeyBadge();
  document.getElementById('prof-name').value = p.name || '';
  document.getElementById('prof-level').value = p.experience_level || 'intermediario';
  document.getElementById('prof-goal').value = p.goal || '';
  document.getElementById('prof-race-date').value = p.target_race_date || '';
  document.getElementById('prof-threshold-pace').value = p.threshold_pace || '';
  document.getElementById('prof-max-hr').value = p.max_hr || '';
  document.getElementById('prof-rest-hr').value = p.resting_hr || '';
  document.getElementById('prof-notes').value = p.injuries_or_notes || '';

  const selected = new Set(p.weekly_days_available || []);
  const daysBox = document.getElementById('prof-days-container');
  daysBox.innerHTML = DAYS_OF_WEEK.map(day => {
    const active = selected.has(day);
    return `
      <label class="cursor-pointer select-none">
        <input type="checkbox" value="${day}" class="hidden peer" ${active ? 'checked' : ''} />
        <span class="inline-block px-3 py-1 rounded-full text-xs border border-border bg-bg text-slate-300 peer-checked:bg-sky-600 peer-checked:border-sky-500 peer-checked:text-white transition">
          ${day}
        </span>
      </label>
    `;
  }).join('');

  document.getElementById('profile-modal').classList.remove('hidden');
}

function closeProfileModal() {
  document.getElementById('profile-modal').classList.add('hidden');
}

async function handleProfileSave(e) {
  e.preventDefault();
  const days = [...document.querySelectorAll('#prof-days-container input:checked')].map(el => el.value);
  const geminiKey = document.getElementById('prof-gemini-key').value.trim();
  const payload = {
    name: document.getElementById('prof-name').value.trim(),
    experience_level: document.getElementById('prof-level').value,
    goal: document.getElementById('prof-goal').value.trim(),
    target_race_date: document.getElementById('prof-race-date').value || null,
    threshold_pace: document.getElementById('prof-threshold-pace').value.trim() || null,
    max_hr: document.getElementById('prof-max-hr').value ? Number(document.getElementById('prof-max-hr').value) : null,
    resting_hr: document.getElementById('prof-rest-hr').value ? Number(document.getElementById('prof-rest-hr').value) : null,
    weekly_days_available: days,
    injuries_or_notes: document.getElementById('prof-notes').value.trim(),
    gemini_api_key: geminiKey || null,
  };

  try {
    const res = await api('/api/profile', {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
    appState.profile = res.profile;
    if (res.gemini) appState.gemini = res.gemini;
    closeProfileModal();
    showToast('Configurações e perfil salvos no banco local!', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function clearGeminiKey() {
  try {
    const res = await api('/api/settings/gemini', { method: 'DELETE' });
    appState.gemini = res.gemini;
    document.getElementById('prof-gemini-key').value = '';
    updateGeminiKeyBadge();
    showToast('Chave Gemini removida do banco local.', 'info');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
