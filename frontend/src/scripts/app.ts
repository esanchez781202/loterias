/**
 * app.ts — Lógica de aplicación (cliente)
 * Importado como <script> en index.astro y procesado por Vite/Astro.
 */
import Chart from 'chart.js/auto';
import { LOTTERIES_META, QL, QL_COLORS } from './constants';
import { api, apiPost, setTokenProvider } from './api';
import { colorScale, el } from './utils';
import {
  initAuth, isAuthenticated, login, logout,
  getToken, getUsername, onAuthChange,
} from './auth';

// ── Estado global ──────────────────────────────────────────────────
let currentLot  = 'primitiva';
const cache:     Record<string, { draws: any[]; analysis: any }> = {};
const recsCache: Record<string, any> = {};
const qlMatchesCache: Record<string, any[]> = {};
let freqMode  = 'main';
let freqChart: Chart | null = null;
let betSelected: number[] = [];
let betExtras:   number[] = [];

const QL_VALUES = [1, 2, 3];
const QL_SIGN_COUNT = 14;
const QL_TOTAL_POS = 15;
const QL_GOAL_VALUES = [0, 1, 2, 3];
const QL_EMPTY_GOAL = -1;

function qlLabel(value: number | string | undefined): string {
  return QL[Number(value)] || '?';
}

function qlGoalLabel(value: number | string | undefined): string {
  const v = Number(value);
  return v === 3 ? 'M' : v >= 0 && v <= 2 ? String(v) : '?';
}

function qlClass(value: number | string | undefined): string {
  const v = Number(value);
  return v === 1 ? 'home' : v === 2 ? 'draw' : v === 3 ? 'away' : 'empty';
}

function qlCell(value: number, position?: number, state = ''): string {
  const pos = position ? `<span class="ql-pos">${position}</span>` : '';
  return `<div class="ql-cell ${qlClass(value)} ${state}">${pos}<strong>${qlLabel(value)}</strong></div>`;
}

function qlP15Cell(score: number[] = [], position = 15, state = ''): string {
  const h = Number(score[0]);
  const a = Number(score[1]);
  const complete = [h, a].every(v => v >= 0 && v <= 3);
  return `<div class="ql-cell p15 ${complete ? 'score' : 'empty'} ${state}">
    <span class="ql-pos">P${position}</span>
    <strong>${complete ? `${qlGoalLabel(h)}-${qlGoalLabel(a)}` : '?-?'}</strong>
  </div>`;
}

function qlLegacyScore(sign: number): number[] {
  if (sign === 1) return [1, 0];
  if (sign === 2) return [1, 1];
  return [0, 1];
}

function qlNormalize(values: number[] = []): { signs: number[]; p15: number[]; numbers: number[] } {
  const signs = values.slice(0, QL_SIGN_COUNT);
  const legacySign = Number(values[14]);
  const p15 = values.length >= 16
    ? [Number(values[14]), Number(values[15])]
    : legacySign >= 1 && legacySign <= 3 ? qlLegacyScore(legacySign) : [QL_EMPTY_GOAL, QL_EMPTY_GOAL];
  return { signs, p15, numbers: [...signs, ...p15] };
}

function qlStrip(values: number[] = [], hits?: Set<number>): string {
  const q = qlNormalize(values);
  return `<div class="ql-strip">${q.signs.map((v, i) =>
    qlCell(v, i + 1, hits ? (hits.has(i + 1) ? 'hit' : 'miss') : '')
  ).join('')}${qlP15Cell(q.p15, QL_TOTAL_POS, hits ? (hits.has(QL_TOTAL_POS) ? 'hit' : 'miss') : '')}</div>`;
}

function qlHits(pred: number[] = [], actual: number[] = []): number {
  const p = qlNormalize(pred);
  const a = qlNormalize(actual);
  const signHits = p.signs.reduce((acc, n, i) => acc + (a.signs[i] === n ? 1 : 0), 0);
  return signHits + (p.p15[0] === a.p15[0] && p.p15[1] === a.p15[1] ? 1 : 0);
}

function emptyQuinielaBet(): number[] {
  return [...Array(QL_SIGN_COUNT).fill(0), QL_EMPTY_GOAL, QL_EMPTY_GOAL];
}

function isCompleteQuinielaBet(values: number[] = []): boolean {
  return values.slice(0, QL_SIGN_COUNT).every(n => n >= 1 && n <= 3)
    && values[14] >= 0 && values[14] <= 3
    && values[15] >= 0 && values[15] <= 3;
}

function todayISO(): string {
  return dateToISO(new Date());
}

function dateToISO(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

// ── Status bar ─────────────────────────────────────────────────────
async function checkStatus() {
  const dot = el('dbDot');
  const msg = el('dbStatus');
  try {
    const s = await api('/api/status');
    if (dot) dot.className = 'dot ok';
    const total = Object.values(s as Record<string, any>)
      .reduce((a: number, v: any) => a + (v.total_draws || 0), 0);
    if (msg) msg.textContent = `BD conectada · ${total} sorteos totales`;
    const ls = el('lastSync');
    if (ls) ls.textContent = `Última actualización: ${new Date().toLocaleTimeString('es-ES')}`;
    return s;
  } catch {
    if (dot) dot.className = 'dot err';
    if (msg) msg.textContent = 'Error de conexión con la API';
    return null;
  }
}

function setStatus(state: string, msg: string) {
  const dot = el('dbDot');
  const msgEl = el('dbStatus');
  if (dot)   dot.className = 'dot ' + state;
  if (msgEl) msgEl.textContent = msg;
}

// ── Loading overlay ────────────────────────────────────────────────
function showLoading(on: boolean) {
  let ov = el('globalLoading');
  if (!ov) {
    ov = document.createElement('div');
    ov.id = 'globalLoading';
    ov.innerHTML = '<div class="spinner"></div><span>Cargando datos…</span>';
    ov.style.cssText =
      'position:fixed;inset:0;background:rgba(13,17,23,.85);display:flex;' +
      'flex-direction:column;align-items:center;justify-content:center;' +
      'gap:1rem;color:var(--text2);font-size:1rem;z-index:999';
    document.body.appendChild(ov);
  }
  ov.style.display = on ? 'flex' : 'none';
}

// ── Diagnóstico de integridad de datos ────────────────────────────
async function runDiagnosis() {
  setStatus('spin', 'Comprobando integridad de datos…');
  try {
    const report = await api('/api/debug/data-integrity');
    const issues = Object.entries(report as Record<string, any>)
      .filter(([, v]) => v.has_issues);

    if (!issues.length) {
      setStatus('ok', '✅ Todos los datos están correctos');
      alert('✅ No se detectaron problemas de integridad.\n\nTodos los sorteos tienen el formato correcto para su lotería.');
      return;
    }

    // Construir mensaje de diagnóstico
    let msg = '⚠️ Se encontraron sorteos con formato incorrecto:\n\n';
    for (const [code, v] of issues) {
      const meta = LOTTERIES_META[code];
      msg += `• ${meta?.name || code}:\n`;
      if (v.wrong_count > 0)
        msg += `  - ${v.wrong_count} sorteos con nº de bolas incorrecto (esperado: ${v.main_count})\n`;
      if (v.out_of_range > 0)
        msg += `  - ${v.out_of_range} sorteos con números fuera del rango 1-${v.max_main}\n`;
      msg += '\n';
    }
    msg += 'Esto suele ocurrir cuando se importa el CSV de una lotería\n';
    msg += 'con la pestaña equivocada seleccionada.\n\n';
    msg += '¿Quieres eliminar los sorteos incorrectos para poder reimportarlos bien?';

    if (!confirm(msg)) {
      setStatus('ok', 'Diagnóstico completado — sin cambios');
      return;
    }

    // Limpiar datos inválidos
    let totalDeleted = 0;
    for (const [code] of issues) {
      try {
        const r = await fetch(`/api/draws/${code}/invalid`, { method: 'DELETE' });
        const data = await r.json();
        totalDeleted += data.deleted || 0;
      } catch {}
    }

    // Invalidar caché
    Object.keys(cache).forEach(k => delete cache[k]);

    setStatus('ok', `🧹 Eliminados ${totalDeleted} sorteos inválidos — reimporta los CSV correctamente`);
    alert(
      `✅ Se eliminaron ${totalDeleted} sorteos con formato incorrecto.\n\n` +
      `Pasos para reimportar correctamente:\n` +
      `1. Selecciona la pestaña de la lotería (ej: El Gordo)\n` +
      `2. Pulsa "Importar CSV"\n` +
      `3. Selecciona el archivo CSV de ESA lotería\n\n` +
      `Correspondencia de archivos:\n` +
      `• La Primitiva → Azar_y_Suerte_Hist_Primitiva.csv\n` +
      `• Bonoloto → Azar_y_Suerte_Hist_Bonoloto.csv\n` +
      `• El Gordo → Azar_y_Suerte_Hist_El_Gordo.csv\n` +
      `• EuroMillón → Azar_y_Suerte_Hist_Euromillones.csv`
    );
    await renderAll();
  } catch (e: any) {
    setStatus('err', 'Error en diagnóstico: ' + e.message);
  }
}

function showError(msg: string) {
  const s = el('statsRow');
  if (s) s.innerHTML = `<p style="color:var(--accent2);padding:.5rem">${msg}</p>`;
}

// ── Tooltip ────────────────────────────────────────────────────────
function showTip(e: MouseEvent, n: number | string, f: number, cf: number, total: number) {
  const tip = el('tip');
  if (!tip) return;
  tip.innerHTML =
    `<div class="tn">Nº ${n}</div>` +
    `Apariciones: <strong>${f}</strong> (${(f / total * 100).toFixed(1)}%)` +
    (cf > 0 ? `<br>Como comp.: <strong>${cf}</strong>` : '');
  tip.style.display = 'block';
  moveTip(e);
  document.onmousemove = moveTip as EventListener;
}
function moveTip(e: MouseEvent) {
  const t = el('tip');
  if (!t) return;
  t.style.left = (e.clientX + 14) + 'px';
  t.style.top  = (e.clientY - 10) + 'px';
}
function hideTip() {
  const tip = el('tip');
  if (tip) tip.style.display = 'none';
  document.onmousemove = null;
}

// ── Carga de datos ─────────────────────────────────────────────────
async function loadData(lot: string) {
  if (cache[lot]) return;
  const [draws, analysis] = await Promise.all([
    api(`/api/draws/${lot}?limit=500`),
    api(`/api/analysis/${lot}?type=all&limit=500`),
  ]);
  cache[lot] = { draws, analysis };
}

// ── Render coordinador ─────────────────────────────────────────────
async function renderAll() {
  showLoading(true);
  try {
    await loadData(currentLot);
    renderStats();
    const active = document.querySelector('.apanel.active');
    if (active) renderPanel(active.id.replace('panel-', ''));
  } catch (e: any) {
    console.error(e);
    showError('No se pudo cargar la información. ¿Está el servidor corriendo?');
  } finally {
    showLoading(false);
  }
}

function renderPanel(name: string) {
  if (!cache[currentLot]) return;
  if (name === 'heatmap')   renderHeatmap();
  if (name === 'frequency') renderFreqChart();
  if (name === 'timeline')  renderTimeline();
  if (name === 'pairs')     renderPairs();
}

// ── Stats row ──────────────────────────────────────────────────────
function renderStats() {
  try {
  const data = cache[currentLot];
  const statsRow = el('statsRow');
  if (!statsRow) return;
  if (!data) {
    statsRow.innerHTML = '<p style="color:var(--text2);padding:.5rem;font-size:.8rem">Sin datos — cambia de lotería para cargar</p>';
    return;
  }
  const { draws, analysis } = data;
  const meta  = LOTTERIES_META[currentLot];
  const freq  = (analysis?.frequency?.main || []) as number[];
  const total = draws?.length || 0;

  if (!total) {
    statsRow.innerHTML =
      '<p style="color:var(--text2)">No hay sorteos en la base de datos. Pulsa Sincronizar Datos.</p>';
    return;
  }

  if (meta?.isQuiniela) {
    renderQuinielaStats(statsRow, draws, analysis?.quiniela || {});
    return;
  }

  let maxF = 0, minF = Infinity, maxN = 1, minN = 1;
  for (let i = 1; i < freq.length; i++) {
    if (freq[i] > maxF) { maxF = freq[i]; maxN = i; }
    if (freq[i] < minF) { minF = freq[i]; minN = i; }
  }
  const last  = draws[0];
  const first = draws[draws.length - 1];

  statsRow.innerHTML = `
    <div class="stat-card">
      <div class="slabel">Total sorteos</div>
      <div class="svalue">${total}</div>
      <div class="ssub">${first.date} – ${last.date}</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Nº más frecuente</div>
      <div class="svalue" style="color:#f85149">${maxN}</div>
      <div class="ssub">${maxF} veces (${(maxF / total * 100).toFixed(1)}%)</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Nº menos frecuente</div>
      <div class="svalue" style="color:#58a6ff">${minN}</div>
      <div class="ssub">${minF} veces (${(minF / total * 100).toFixed(1)}%)</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Último sorteo</div>
      <div class="svalue" style="font-size:.88rem">${meta ? lastResultDisplay(last, meta) : (last.numbers||[]).join(' · ')}</div>
      <div class="ssub">${last.date}</div>
    </div>`;
  } catch(e: any) {
    setStatus('err', '⚠ Stats error: ' + (e?.message || String(e)));
  }
}

/** Formatea el resultado completo de un sorteo según la lotería */
function renderQuinielaStats(statsRow: HTMLElement, draws: any[], q: any) {
  const total = q.total || draws.length || 0;
  const positions = q.positions || [];
  const strongest = [...positions].sort((a: any, b: any) => (b.confidence || 0) - (a.confidence || 0))[0];
  const open = [...positions].sort((a: any, b: any) => (a.margin || 0) - (b.margin || 0))[0];
  const p15 = q.p15 || {};
  const last = draws[0] || q.last_draw;
  const first = draws[draws.length - 1];
  statsRow.innerHTML = `
    <div class="stat-card">
      <div class="slabel">Jornadas</div>
      <div class="svalue">${total}</div>
      <div class="ssub">${first?.date || ''} - ${last?.date || ''}</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Posicion mas estable</div>
      <div class="svalue">P${strongest?.position || '-'} ${strongest ? qlLabel(strongest.predicted) : ''}</div>
      <div class="ssub">${strongest?.confidence ?? 0}% historico</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Posicion mas abierta</div>
      <div class="svalue">P${open?.position || '-'} ${open ? qlLabel(open.predicted) : ''}</div>
      <div class="ssub">margen ${open?.margin ?? 0} pp</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Pleno al 15 mas probable</div>
      <div class="svalue">${p15.label || '?-?'}</div>
      <div class="ssub">marcador exacto 0/1/2/M</div>
    </div>
    <div class="stat-card">
      <div class="slabel">Ultima jornada</div>
      <div class="svalue ql-last">${qlStrip(last?.numbers || [])}</div>
      <div class="ssub">${last?.date || last?.draw_date || ''}</div>
    </div>`;
}

function lastResultDisplay(draw: any, meta: typeof LOTTERIES_META[string]): string {
  if (meta.isQuiniela) return qlStrip(draw.numbers || []);
  const nums   = (draw.numbers || []).join(' · ') || '–';
  const extras = meta.hasExtra  && draw.extra_numbers?.length
    ? ` <span style="color:#3fb950;font-size:.8em">★ ${draw.extra_numbers.join(' · ')}</span>` : '';
  const clave  = meta.hasClave  && draw.clave != null
    ? ` <span style="color:#e3b341;font-size:.8em">C:${draw.clave}</span>` : '';
  const comp   = meta.hasComp   && draw.complementario != null
    ? ` <span style="color:#7c6fcd;font-size:.8em">C:${draw.complementario}</span>` : '';
  return nums + extras + clave + comp;
}

// ── Heatmap ────────────────────────────────────────────────────────
function renderHeatmap() {
  const { analysis } = cache[currentLot];
  const freq  = analysis.frequency || {};
  const meta  = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) { renderQuinielaHeatmap(); return; }
  const mf    = (freq.main           || []) as number[];
  const cf    = (freq.complementario || []) as number[];
  const ef    = (freq.extra          || []) as number[];
  const total = freq.total || 1;

  const vals = mf.slice(1).filter((v: number) => v > 0);
  const mn   = Math.min(...vals);
  const mx   = Math.max(...mf.slice(1)) || 1;

  let html = `<div class="hm-title">Frecuencia de aparición — ${meta.name} (${total} sorteos)</div>`;
  html += `<div class="hm-grid" style="grid-template-columns:repeat(10,1fr)">`;
  for (let n = 1; n <= meta.maxMain; n++) {
    const f = mf[n] || 0, c = cf[n] || 0;
    const t = mx > mn ? (f - mn) / (mx - mn) : 0.5;
    html += `<div class="hm-cell" style="background:${colorScale(t)}"
      data-n="${n}" data-f="${f}" data-c="${c}" data-total="${total}">${n}</div>`;
  }
  html += `</div><div class="legend"><span>Frío</span><div class="legend-bar"></div><span>Caliente</span></div>`;

  if (meta.hasExtra && ef.length > 1) {
    const sv  = ef.slice(1) as number[];
    const smn = Math.min(...sv), smx = Math.max(...sv) || 1;
    html += `<div class="hm-title" style="margin-top:1.1rem">Estrellas (1–${meta.maxExtra})</div>`;
    html += `<div class="hm-grid" style="grid-template-columns:repeat(${meta.maxExtra},1fr)">`;
    for (let n = 1; n <= (meta.maxExtra || 12); n++) {
      const f = ef[n] || 0;
      const t = smx > smn ? (f - smn) / (smx - smn) : 0.5;
      html += `<div class="hm-cell" style="background:${colorScale(t)};outline:1px solid #3fb950"
        data-n="★${n}" data-f="${f}" data-c="0" data-total="${total}">★${n}</div>`;
    }
    html += `</div>`;
  }

  const hmMain = el('hmMain');
  if (hmMain) {
    hmMain.innerHTML = html;
    hmMain.querySelectorAll<HTMLElement>('.hm-cell').forEach(cell => {
      cell.addEventListener('mouseenter', (e) =>
        showTip(e as MouseEvent,
          cell.dataset.n!,
          parseInt(cell.dataset.f!),
          parseInt(cell.dataset.c!),
          parseInt(cell.dataset.total!))
      );
      cell.addEventListener('mouseleave', hideTip);
    });
  }

  const sorted = [...Array(meta.maxMain).keys()]
    .map(i => ({ n: i + 1, f: mf[i + 1] || 0 }))
    .sort((a, b) => b.f - a.f);
  const hot  = sorted.slice(0, 10);
  const cold = sorted.slice(-10).reverse();

  const hotEl  = el('hotNums');
  const coldEl = el('coldNums');
  if (hotEl)  hotEl.innerHTML  = hot.map((x, i)  => `<div class="nb ${i < 3 ? 'hot'   : 'warm'}" title="${x.f} veces">${x.n}</div>`).join('');
  if (coldEl) coldEl.innerHTML = cold.map((x, i) => `<div class="nb ${i < 3 ? 'vcold' : 'cold'}" title="${x.f} veces">${x.n}</div>`).join('');
}

// ── Frequency chart ────────────────────────────────────────────────
function renderQuinielaHeatmap() {
  const { analysis } = cache[currentLot];
  const q = analysis.quiniela || {};
  const positions = q.positions || [];
  const p15 = q.p15 || {};
  const total = q.total || 1;
  let html = `<div class="hm-title">Frecuencia por posicion - La Quiniela (${total} jornadas)</div>`;
  html += '<div class="ql-heat-grid">';
  for (const p of positions) {
    const pct = p.pct || {};
    html += `
      <div class="ql-pos-card">
        <div class="ql-pos-head"><span>P${p.position}</span><strong>${p.label}</strong></div>
        ${QL_VALUES.map(v => `
          <div class="ql-bar-row">
            <span class="ql-bar-label ${qlClass(v)}">${qlLabel(v)}</span>
            <div class="ql-bar-wrap">
              <div class="ql-bar-fill ${qlClass(v)}" style="width:${pct[String(v)] || 0}%"></div>
            </div>
            <span class="ql-bar-pct">${pct[String(v)] || 0}%</span>
          </div>`).join('')}
      </div>`;
  }
  const p15Rows = (p15.score_distribution || []).slice(0, 6).map((s: any) => `
    <div class="ql-bar-row">
      <span class="ql-bar-label p15">${s.label}</span>
      <div class="ql-bar-wrap">
        <div class="ql-bar-fill p15" style="width:${s.pct || 0}%"></div>
      </div>
      <span class="ql-bar-pct">${s.pct || 0}%</span>
    </div>`).join('');
  html += `
    <div class="ql-pos-card p15-card">
      <div class="ql-pos-head"><span>P15</span><strong>${p15.label || '?-?'}</strong></div>
      ${p15Rows || '<div style="color:var(--text2);font-size:.75rem">Sin marcadores P15 suficientes</div>'}
    </div>`;
  html += '</div>';
  const hmMain = el('hmMain');
  if (hmMain) hmMain.innerHTML = html;

  const hotEl = el('hotNums');
  const coldEl = el('coldNums');
  if (hotEl) hotEl.innerHTML = qlStrip(q.predicted || []);
  if (coldEl) {
    const open = q.most_open || [];
    coldEl.innerHTML = open.map((p: any) =>
      `<div class="ql-open-pill">P${p.position}: ${p.label} <span>${p.margin} pp</span></div>`
    ).join('');
  }
}

function renderFreqChart() {
  const { analysis } = cache[currentLot];
  const freq = analysis.frequency || {};
  const meta = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) { renderQuinielaFreqChart(); return; }

  const chipExtra = el('chipExtra');
  const chipComp  = el('chipComp');
  if (chipExtra) chipExtra.style.display = meta.hasExtra ? '' : 'none';
  if (chipComp)  chipComp.style.display  = meta.hasComp  ? '' : 'none';

  let data: number[], max: number;
  if (freqMode === 'extra') {
    data = ((freq.extra          || []) as number[]).slice(1); max = meta.maxExtra || 12;
  } else if (freqMode === 'comp') {
    data = ((freq.complementario || []) as number[]).slice(1); max = meta.maxMain;
  } else {
    data = ((freq.main           || []) as number[]).slice(1); max = meta.maxMain;
  }

  const labels  = Array.from({ length: max }, (_, i) => i + 1);
  const filtered = data.filter(v => v > 0);
  const mn  = filtered.length ? Math.min(...filtered) : 0;
  const mx2 = Math.max(...data) || 1;
  const colors = data.map(v => colorScale(mx2 > mn ? (v - mn) / (mx2 - mn) : 0.5));

  if (freqChart) { freqChart.destroy(); freqChart = null; }
  const canvas = el<HTMLCanvasElement>('freqChart');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const total = freq.total || 1;

  freqChart = new Chart(ctx, {
    type: 'bar',
    data: {
      labels,
      datasets: [{ data, backgroundColor: colors, borderRadius: 3, borderSkipped: false }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (c: any) =>
              `${c.parsed.y} veces (${(c.parsed.y / total * 100).toFixed(1)}%)`,
          },
        },
      },
      scales: {
        x: {
          grid:  { color: 'rgba(48,54,61,.5)' },
          ticks: { color: '#8b949e', font: { size: 10 } },
        },
        y: {
          grid:  { color: 'rgba(48,54,61,.5)' },
          ticks: { color: '#8b949e' },
          title: { display: true, text: 'Frecuencia', color: '#8b949e' },
        },
      },
    } as any,
  });
}

// ── Timeline ───────────────────────────────────────────────────────
function renderQuinielaFreqChart() {
  const { analysis } = cache[currentLot];
  const q = analysis.quiniela || {};
  const positions = q.positions || [];
  const chipExtra = el('chipExtra');
  const chipComp = el('chipComp');
  if (chipExtra) chipExtra.style.display = 'none';
  if (chipComp) chipComp.style.display = 'none';

  if (freqChart) { freqChart.destroy(); freqChart = null; }
  const canvas = el<HTMLCanvasElement>('freqChart');
  const ctx = canvas?.getContext('2d');
  if (!ctx) return;

  freqChart = new Chart(ctx, {
    type: 'bar',
    data: {
      labels: positions.map((p: any) => `P${p.position}`),
      datasets: QL_VALUES.map(v => ({
        label: qlLabel(v),
        data: positions.map((p: any) => Number((p.pct || {})[String(v)] || 0)),
        backgroundColor: QL_COLORS[v],
        borderRadius: 3,
        borderSkipped: false,
      })),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: '#8b949e' } },
        tooltip: { callbacks: { label: (c: any) => `${c.dataset.label}: ${c.parsed.y}%` } },
      },
      scales: {
        x: { grid: { color: 'rgba(48,54,61,.5)' }, ticks: { color: '#8b949e' } },
        y: {
          min: 0,
          max: 100,
          grid: { color: 'rgba(48,54,61,.5)' },
          ticks: { color: '#8b949e' },
          title: { display: true, text: 'Porcentaje', color: '#8b949e' },
        },
      },
    } as any,
  });
}

function renderTimeline() {
  if (!cache[currentLot]) return;
  const { draws } = cache[currentLot];
  const meta  = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) { renderQuinielaTimeline(); return; }
  const tlCount = el<HTMLSelectElement>('tlCount');
  const n    = parseInt(tlCount?.value || '30');
  const slice = draws.slice(0, n);

  let html = `<table class="tl-table"><thead><tr><th class="dcol">Fecha</th>`;
  for (let i = 1; i <= meta.maxMain; i++) html += `<th>${i}</th>`;
  html += `</tr></thead><tbody>`;

  for (const draw of slice) {
    const numSet  = new Set<number>(draw.numbers        || []);
    const compSet = new Set<number>(draw.complementario ? [draw.complementario] : []);
    html += `<tr><td class="dcell">${draw.date}</td>`;
    for (let i = 1; i <= meta.maxMain; i++) {
      if      (numSet.has(i))  html += `<td><div class="tl-n main">${i}</div></td>`;
      else if (compSet.has(i)) html += `<td><div class="tl-n comp">${i}</div></td>`;
      else                     html += `<td></td>`;
    }
    html += `</tr>`;
  }
  html += `</tbody></table>`;
  const container = el('tlContainer');
  if (container) container.innerHTML = html;
}

// ── Pairs / Trios ──────────────────────────────────────────────────
function renderQuinielaTimeline() {
  const { draws } = cache[currentLot];
  const tlCount = el<HTMLSelectElement>('tlCount');
  const n = parseInt(tlCount?.value || '30');
  const slice = draws.slice(0, n);

  let html = `<table class="tl-table ql-timeline"><thead><tr><th class="dcol">Fecha</th>`;
  for (let i = 1; i <= 15; i++) html += `<th>P${i}</th>`;
  html += '</tr></thead><tbody>';
  for (const draw of slice) {
    const nums = qlNormalize(draw.numbers || []);
    html += `<tr><td class="dcell">${draw.date}</td>`;
    for (let i = 0; i < QL_SIGN_COUNT; i++) {
      const v = nums.signs[i];
      html += `<td><div class="tl-n ql ${qlClass(v)}">${qlLabel(v)}</div></td>`;
    }
    html += `<td><div class="tl-n ql p15">${qlGoalLabel(nums.p15[0])}-${qlGoalLabel(nums.p15[1])}</div></td>`;
    html += '</tr>';
  }
  html += '</tbody></table>';
  const container = el('tlContainer');
  if (container) container.innerHTML = html;
}

function renderPairs() {
  if (!cache[currentLot]) return;
  const { analysis } = cache[currentLot];
  if (LOTTERIES_META[currentLot].isQuiniela) { renderQuinielaProfiles(); return; }
  const pairs  = analysis.pairs  || [];
  const trios  = analysis.trios  || [];
  const maxP   = pairs[0]?.count || 1;
  const maxT   = trios[0]?.count || 1;

  const rowOf = (items: any[], maxCount: number) =>
    items.map((p: any, i: number) => `
      <tr>
        <td style="color:var(--text2)">${i + 1}</td>
        <td><div class="pnums">${p.numbers.map((n: number) =>
          `<div class="pnum">${n}</div>`).join('')}</div></td>
        <td>${p.count}<div class="fb" style="width:${(p.count / maxCount * 100).toFixed(0)}%"></div></td>
        <td style="color:var(--text2)">${p.pct}%</td>
      </tr>`).join('');

  const pb = el('pairsBody');
  const tb = el('triosBody');
  if (pb) pb.innerHTML = rowOf(pairs, maxP);
  if (tb) tb.innerHTML = rowOf(trios, maxT);
}

// ── Sync ───────────────────────────────────────────────────────────
function renderQuinielaProfiles() {
  const { analysis } = cache[currentLot];
  const q = analysis.quiniela || {};
  const profiles = q.profile_distribution || [];
  const positions = q.positions || [];
  const pb = el('pairsBody');
  const tb = el('triosBody');
  if (pb) {
    pb.innerHTML = profiles.map((p: any, i: number) => `
      <tr>
        <td style="color:var(--text2)">${i + 1}</td>
        <td><strong>${p.pattern}</strong> <span style="color:var(--text2);font-size:.7rem">1-X-2 en P1-P14</span></td>
        <td>${p.count}<div class="fb" style="width:${p.pct}%"></div></td>
        <td style="color:var(--text2)">${p.pct}%</td>
      </tr>`).join('');
  }
  if (tb) {
    tb.innerHTML = [...positions]
      .sort((a: any, b: any) => (b.confidence || 0) - (a.confidence || 0))
      .slice(0, QL_SIGN_COUNT)
      .map((p: any, i: number) => `
        <tr>
          <td style="color:var(--text2)">${i + 1}</td>
          <td><div class="pnums">${qlCell(p.predicted, p.position)}</div></td>
          <td>${p.confidence}%<div class="fb" style="width:${p.confidence}%"></div></td>
          <td style="color:var(--text2)">margen ${p.margin} pp</td>
        </tr>`).join('');
  }
}

/** Traduce el resultado de /api/sync* (ver api/loteriasapi_client.py) a un
 * mensaje de estado. status puede ser: ok | unsupported | budget_exceeded | error. */
function syncResultMessage(r: any): { ok: boolean; text: string } {
  switch (r?.status) {
    case 'ok':
      return { ok: true, text: `Sync ${r.lottery}: +${r.new_draws} sorteos nuevos` };
    case 'unsupported':
      return { ok: false, text: `${r.lottery}: no soportada todavía (${r.note || 'sin fuente disponible'})` };
    case 'budget_exceeded':
      return { ok: false, text: `${r.lottery}: límite mensual de loteriasapi.com alcanzado` };
    default:
      return { ok: false, text: `${r?.lottery ?? currentLot}: ${r?.detail || 'error al sincronizar'}` };
  }
}

async function syncCurrent() {
  setStatus('spin', 'Sincronizando datos…');
  try {
    const r = await apiPost(`/api/sync/${currentLot}`, {});
    const { ok, text } = syncResultMessage(r);
    setStatus(ok ? 'ok' : 'err', text);
    if (ok) {
      delete cache[currentLot];
      await renderAll();
    }
  } catch (e: any) {
    setStatus('err', 'Error al sincronizar: ' + e.message);
  }
}

async function syncAll() {
  setStatus('spin', 'Sincronizando datos de todas las loterías…');
  try {
    const rs = await apiPost('/api/sync', {});
    const ok = rs.filter((r: any) => r.status === 'ok');
    const total = ok.reduce((a: number, r: any) => a + (r.new_draws || 0), 0);
    const problems = rs.filter((r: any) => r.status !== 'ok');
    const suffix = problems.length
      ? ` (${problems.map((r: any) => syncResultMessage(r).text).join(' · ')})`
      : '';
    setStatus(problems.length ? 'err' : 'ok', `Sync completado · +${total} sorteos nuevos${suffix}`);
    Object.keys(cache).forEach(k => delete cache[k]);
    await renderAll();
  } catch (e: any) {
    setStatus('err', 'Error al sincronizar: ' + e.message);
  }
}

// ── CSV Import ─────────────────────────────────────────────────────

/**
 * Convierte fecha DD/MM/YYYY o YYYY-MM-DD a YYYY-MM-DD.
 */
function normalizeDate(raw: string): string {
  const s = raw.trim();
  // ya en formato ISO
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  // DD/MM/YYYY
  const m = s.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
  if (m) return `${m[3]}-${m[2].padStart(2,'0')}-${m[1].padStart(2,'0')}`;
  return s;
}

/**
 * Parsea un CSV de azarysuerte.es o formato genérico.
 * - Detecta separador (;  o ,) automáticamente.
 * - Lee cabeceras para mapear columnas (no asume posiciones fijas).
 * - Soporta: Primitiva, Bonoloto, El Gordo, EuroMillón.
 */
function parseQuinielaSign(raw: string): number | null {
  const s = String(raw || '').trim().toUpperCase();
  if (s === '1') return 1;
  if (s === 'X') return 2;
  if (s === '2' || s === '3') return 3;
  return null;
}

function parseQuinielaGoal(raw: string): number | null {
  const s = String(raw || '').trim().toUpperCase();
  if (s === '0' || s === '1' || s === '2') return Number(s);
  if (s === 'M' || s === '3' || s === '3+' || s === '+3') return 3;
  return null;
}

function parseQuinielaSequence(raw: string): number[] {
  const s = String(raw || '').trim();
  const scoreMatch = s.match(/([012Mm])\s*[-:]\s*([012Mm])\s*$/);
  let score = scoreMatch
    ? [parseQuinielaGoal(scoreMatch[1]), parseQuinielaGoal(scoreMatch[2])]
    : null;
  let signPart = scoreMatch ? s.slice(0, scoreMatch.index).trim() : s;
  const parts = signPart.split(/[\s,;|/]+/).filter(Boolean);
  let tokens = parts.length >= QL_SIGN_COUNT ? parts : (signPart.match(/[12Xx]/g) || []);
  let signs = tokens.map(t => parseQuinielaSign(t)).filter((n): n is number => n != null);
  if (scoreMatch && signs.length < QL_SIGN_COUNT) {
    score = null;
    signPart = s;
    const allParts = signPart.split(/[\s,;|/-]+/).filter(Boolean);
    tokens = allParts.length >= QL_SIGN_COUNT ? allParts : (signPart.match(/[12Xx]/g) || []);
    signs = tokens.map(t => parseQuinielaSign(t)).filter((n): n is number => n != null);
  }
  if (signs.length >= QL_SIGN_COUNT && score?.every((n): n is number => n != null)) {
    return signs.slice(0, QL_SIGN_COUNT).concat(score as number[]);
  }
  if (signs.length >= 15) return signs.slice(0, 15);
  return signs.slice(0, QL_SIGN_COUNT);
}

function parseQuinielaCSVLines(lines: string[], sep: string, headers: string[], dateIdx: number): any[] {
  const comboIdx = headers.findIndex(h => /combin|resultado|signos|pronost/.test(h));
  const posIdx = Array.from({ length: QL_SIGN_COUNT }, (_, i) => {
    const n = i + 1;
    return headers.findIndex(h =>
      h === `p${n}` || h === `r${n}` || h === `n${n}` ||
      h === `partido${n}` || h === String(n)
    );
  });
  const p15HomeIdx = headers.findIndex(h =>
    /p15.*(local|casa|l$)|pleno.*(local|casa)|goles.*(local|casa)|^p15l$|^p15_1$/.test(h)
  );
  const p15AwayIdx = headers.findIndex(h =>
    /p15.*(visit|fuera|v$)|pleno.*(visit|fuera)|goles.*(visit|fuera)|^p15v$|^p15_2$/.test(h)
  );
  const p15Idx = headers.findIndex(h => /^p15$|pleno.?15|pleno al 15|marcador/.test(h));
  const draws: any[] = [];
  for (const line of lines.slice(1)) {
    const p = line.split(sep).map(s => s.trim());
    const date = normalizeDate(p[dateIdx] || '');
    if (!date || date.length < 8) continue;
    let numbers: number[] = [];
    if (comboIdx >= 0 && p[comboIdx]) {
      numbers = parseQuinielaSequence(p[comboIdx]);
    }
    if (numbers.length < 15 && posIdx.some(i => i >= 0)) {
      numbers = posIdx.map(i => i >= 0 ? parseQuinielaSign(p[i]) : null)
        .filter((n): n is number => n != null);
    }
    if (numbers.length >= QL_SIGN_COUNT && numbers.length < 16) {
      let score: number[] = [];
      if (p15HomeIdx >= 0 && p15AwayIdx >= 0) {
        const h = parseQuinielaGoal(p[p15HomeIdx]);
        const a = parseQuinielaGoal(p[p15AwayIdx]);
        if (h != null && a != null) score = [h, a];
      }
      if (!score.length && p15Idx >= 0) {
        const m = String(p[p15Idx] || '').match(/([012Mm])\s*[-:]\s*([012Mm])/);
        const h = m ? parseQuinielaGoal(m[1]) : null;
        const a = m ? parseQuinielaGoal(m[2]) : null;
        if (h != null && a != null) score = [h, a];
      }
      if (score.length) numbers = numbers.slice(0, QL_SIGN_COUNT).concat(score);
    }
    if (numbers.length < QL_SIGN_COUNT) {
      numbers = p.filter((_, i) => i !== dateIdx).map(parseQuinielaSign)
        .filter((n): n is number => n != null).slice(0, 15);
    }
    if (numbers.length === 15 || numbers.length === 16) draws.push({ date, numbers });
  }
  return draws;
}

function parseCSV(text: string): any[] {
  // Normalizar CRLF
  const lines = text
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .split('\n')
    .map(l => l.trim())
    .filter(l => l && !l.startsWith('#'));

  if (lines.length < 2) return [];

  // Auto-detectar separador
  const sep = lines[0].includes(';') ? ';' : ',';

  // Parsear cabecera
  const headers = lines[0].split(sep).map(h => h.trim().toLowerCase());

  // Indices de columnas (−1 = no existe)
  const idx = {
    date:  headers.findIndex(h => h.startsWith('fecha')),
    n:     [1,2,3,4,5,6].map(i => headers.findIndex(h => h === `n${i}`)),
    comp:  headers.findIndex(h => h.startsWith('compl')),
    rei:   headers.findIndex(h => h.startsWith('reint')),
    clave: headers.findIndex(h => h.startsWith('clave')),
    est1:  headers.findIndex(h => /est[\s._-]?1$/.test(h) || h === 'e1'),
    est2:  headers.findIndex(h => /est[\s._-]?2$/.test(h) || h === 'e2'),
  };

  // Si no hay cabecera 'fecha', intentar columna 0
  if (idx.date < 0) idx.date = 0;

  if (LOTTERIES_META[currentLot]?.isQuiniela) {
    return parseQuinielaCSVLines(lines, sep, headers, idx.date);
  }

  const draws: any[] = [];

  for (const line of lines.slice(1)) {
    const p = line.split(sep).map(s => s.trim());
    if (p.length < 3) continue;

    // Fecha
    const date = normalizeDate(p[idx.date] || '');
    if (!date || date.length < 8) continue;

    // Números principales
    const numbers: number[] = [];
    for (const ni of idx.n) {
      if (ni >= 0 && p[ni]) {
        const n = parseInt(p[ni], 10);
        if (!isNaN(n) && n > 0) numbers.push(n);
      }
    }
    if (numbers.length < 5) continue;
    numbers.sort((a, b) => a - b);

    const draw: any = { date, numbers };

    // Complementario
    if (idx.comp >= 0 && p[idx.comp]) {
      const n = parseInt(p[idx.comp], 10);
      if (!isNaN(n)) draw.complementario = n;
    }
    // Reintegro (ignorar 0)
    if (idx.rei >= 0 && p[idx.rei]) {
      const n = parseInt(p[idx.rei], 10);
      if (!isNaN(n) && n > 0) draw.reintegro = n;
    }
    // Clave (El Gordo)
    if (idx.clave >= 0 && p[idx.clave]) {
      const n = parseInt(p[idx.clave], 10);
      if (!isNaN(n)) draw.clave = n;
    }
    // Estrellas (EuroMillón)
    if (idx.est1 >= 0 && idx.est2 >= 0 && p[idx.est1] && p[idx.est2]) {
      const e1 = parseInt(p[idx.est1], 10);
      const e2 = parseInt(p[idx.est2], 10);
      if (!isNaN(e1) && !isNaN(e2) && e1 > 0 && e2 > 0)
        draw.extra_numbers = [e1, e2].sort((a,b) => a-b);
    }

    draws.push(draw);
  }

  return draws;
}

function importCSV(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async (e) => {
    const text = e.target?.result as string;
    const draws = parseCSV(text);
    if (!draws.length) {
      alert('No se leyeron sorteos del CSV.\n\nFormatos soportados:\n• azarysuerte.es (separador ;, fecha DD/MM/YYYY)\n• Formato estándar (separador ,, fecha YYYY-MM-DD)');
      return;
    }
    setStatus('spin', `Importando ${draws.length} sorteos…`);
    try {
      const r = await apiPost(`/api/draws/${currentLot}/bulk`, { draws });
      const meta = LOTTERIES_META[currentLot];
      if (r.rejected > 0) {
        const pct = Math.round(r.rejected / r.total * 100);
        if (pct > 50) {
          // Mayoría rechazada — muy probablemente el CSV no corresponde a esta lotería
          setStatus('err',
            `⚠️ ${r.rejected}/${r.total} sorteos rechazados (${pct}%). ` +
            `Verifica que hayas seleccionado la pestaña correcta (${meta.name}) ` +
            `antes de importar el CSV.`
          );
          alert(
            `⚠️ Archivo CSV posiblemente incorrecto para ${meta.name}\n\n` +
            `Se rechazaron ${r.rejected} de ${r.total} sorteos porque los números ` +
            `no cumplen el formato de esta lotería:\n` +
            (meta.isQuiniela
              ? `• Formato esperado: 14 signos 1/X/2 + P15 local/visitante 0,1,2,M\n`
              : `• Cantidad esperada: ${meta.mainCount} números\n• Rango esperado: 1 – ${meta.maxMain}\n`) +
            `\n` +
            `Asegúrate de:\n` +
            `1. Tener seleccionada la pestaña correcta\n` +
            `2. Importar el archivo CSV correspondiente a esa lotería`
          );
          return;
        }
        setStatus('ok', `✅ Importados: ${r.added} nuevos · ${r.rejected} rechazados (rango incorrecto)`);
      } else {
        setStatus('ok', `✅ Importados: ${r.added} nuevos de ${r.total}`);
      }
      delete cache[currentLot];
      await renderAll();
    } catch (err: any) {
      setStatus('err', 'Error al importar: ' + err.message);
    }
  };
  // Intentar UTF-8 primero; si falla el parse, se verá en el alert
  reader.readAsText(file, 'UTF-8');
  (event.target as HTMLInputElement).value = '';
}

// ── Navegación ─────────────────────────────────────────────────────
function updateTeamsTabVisibility() {
  const tab = el<HTMLElement>('tabTeams');
  if (tab) tab.style.display = currentLot === 'quiniela' ? '' : 'none';
}

function selectLottery(key: string) {
  currentLot = key; freqMode = 'main';
  betSelected = []; betExtras = [];
  document.querySelectorAll('.lot-tab').forEach(t => t.classList.remove('active'));
  document.querySelector(`.lot-tab[data-key="${key}"]`)?.classList.add('active');
  updateTeamsTabVisibility();

  const isBet  = !!el('panel-bet')?.classList.contains('active');
  const isRecs = !!el('panel-recs')?.classList.contains('active');
  const isTeams = !!el('panel-teams')?.classList.contains('active');

  if (isTeams && key !== 'quiniela') {
    const heatmapTab = document.querySelector<HTMLElement>('.atab[data-panel="heatmap"]');
    if (heatmapTab) selectPanel('heatmap', heatmapTab);
    return;
  }

  // Ocultar secciones del agente al cambiar de lotería
  const agentSection = el('qlAgentSection');
  if (agentSection) agentSection.style.display = 'none';
  const lotAgentSection = el('lotAgentSection');
  if (lotAgentSection) lotAgentSection.style.display = 'none';

  if (isBet) {
    buildBetForm();
    const br = el('betResults');
    if (br) br.style.display = 'none';
  } else if (isRecs) {
    Object.keys(recsCache).filter(k => k.startsWith(key + '|')).forEach(k => delete recsCache[k]);
    const actual = el('predActualSection');
    const perf   = el('predPerfSection');
    if (actual) { actual.style.display = 'none'; actual.innerHTML = ''; }
    if (perf)   { perf.style.display   = 'none'; perf.innerHTML   = ''; }
  }

  renderAll().then(() => {
    if (isRecs) loadRecs();
    if (isTeams) initTeamsPanel();
  });
}

function selectPanel(name: string, tab: HTMLElement) {
  document.querySelectorAll('.apanel').forEach(p => p.classList.remove('active'));
  el('panel-' + name)?.classList.add('active');
  document.querySelectorAll('.atab').forEach(t => t.classList.remove('active'));
  tab.classList.add('active');

  // Paneles protegidos — requieren autenticación
  if ((name === 'bet' || name === 'recs' || name === 'teams') && !isAuthenticated()) {
    renderAuthGate(name);
    return;
  }

  if (name === 'bet')  { buildBetForm(); return; }
  if (name === 'recs') { loadRecs();     return; }
  if (name === 'teams') { initTeamsPanel(); return; }
  renderPanel(name);
}

// ── Puerta de autenticación ────────────────────────────────────────
const PANEL_DESC: Record<string, string> = {
  bet:  'El panel <strong>Mi Apuesta</strong> te permite analizar tus números contra el historial completo, ver la calidad de cada número y obtener sugerencias de mejora.',
  recs: 'El panel <strong>Predicciones</strong> genera combinaciones estadísticamente optimizadas mediante 10 estrategias de análisis con pesos dinámicos basados en resultados reales.',
  teams: 'El panel <strong>Equipos</strong> permite informar los enfrentamientos de La Quiniela y analizar resultados historicos por equipo.',
};

function renderAuthGate(panel: string) {
  const panelEl = el('panel-' + panel);
  if (!panelEl) return;
  panelEl.innerHTML = `
    <div class="auth-gate">
      <div class="auth-gate-icon">🔒</div>
      <div class="auth-gate-title">Acceso restringido</div>
      <div class="auth-gate-desc">${PANEL_DESC[panel] || 'Este panel requiere autenticación.'}<br><br>
        Inicia sesión para acceder a esta funcionalidad.
      </div>
      <button class="btn primary auth-gate-btn" style="margin-top:.8rem;padding:.6rem 2rem;font-size:.9rem">
        🔑 Iniciar sesión
      </button>
    </div>`;
  panelEl.querySelector<HTMLElement>('.auth-gate-btn')
    ?.addEventListener('click', login);
}

// ── Sección de autenticación en header ─────────────────────────────
function renderAuthSection() {
  const sec = el('authSection');
  if (!sec) return;
  if (isAuthenticated()) {
    const user = getUsername() || 'Usuario';
    sec.innerHTML = `
      <div class="auth-chip">
        <span>👤</span>
        <span class="auth-chip-name">${user}</span>
        <button class="btn" id="btnLogout"
          style="font-size:.72rem;padding:.2rem .55rem;margin-left:.2rem">
          Salir
        </button>
      </div>`;
    sec.querySelector('#btnLogout')?.addEventListener('click', logout);
  } else {
    sec.innerHTML = `
      <button class="btn" id="btnLogin"
        style="border-color:#58a6ff;color:#58a6ff;font-size:.78rem">
        🔑 Iniciar sesión
      </button>`;
    sec.querySelector('#btnLogin')?.addEventListener('click', login);
  }
}

// ── Predicciones ───────────────────────────────────────────────────
function nextDrawDate(lotCode: string): string {
  const today = new Date();
  const dow   = today.getDay();
  const days: Record<string, number[]> = {
    primitiva: [4, 6], euromillon: [2, 5], gordo: [0], bonoloto: [1, 2, 3, 5, 6],
    quiniela: [0],
  };
  const names    = ['domingo', 'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado'];
  const drawDays = days[lotCode] || [];
  for (let d = 0; d <= 7; d++) {
    const next = (dow + d) % 7;
    if (drawDays.includes(next)) {
      if (d === 0) {
        return `hoy ${names[next]} ${today.toLocaleDateString('es-ES', { day: 'numeric', month: 'long' })} 🎯`;
      }
      const dt = new Date(today); dt.setDate(today.getDate() + d);
      return `próximo ${names[next]} ${dt.toLocaleDateString('es-ES', { day: 'numeric', month: 'long' })}`;
    }
  }
  return 'próximo sorteo';
}

function nextDrawDateISO(lotCode: string): string {
  const today = new Date();
  const dow = today.getDay();
  const days: Record<string, number[]> = {
    primitiva: [4, 6], euromillon: [2, 5], gordo: [0], bonoloto: [1, 2, 3, 5, 6],
    quiniela: [0],
  };
  const drawDays = days[lotCode] || [];
  for (let d = 0; d <= 7; d++) {
    const next = (dow + d) % 7;
    if (drawDays.includes(next)) {
      const dt = new Date(today);
      dt.setDate(today.getDate() + d);
      return dateToISO(dt);
    }
  }
  return todayISO();
}

const BALL_CLS: Record<number, string> = { 1: 'main-b', 2: 'hot-b', 3: 'due-b', 4: 'pair-b', 5: 'bal-b' };

// ── Estado de backtest ─────────────────────────────────────────────
let predDate = '';   // '' = sin filtro (todo el historial)

async function loadRecs() {
  // Verificar autenticación antes de llamar al endpoint protegido
  if (!isAuthenticated()) {
    renderAuthGate('recs');
    return;
  }
  const cacheKey = currentLot + '|' + predDate;
  const container = el('recContainer');

  if (recsCache[cacheKey]) {
    if (currentLot === 'quiniela') await attachQuinielaMatchesToRecs(recsCache[cacheKey]);
    renderRecs(recsCache[cacheKey]);
    if (predDate) checkActualResult(predDate);
    return;
  }

  if (container)
    container.innerHTML = '<div class="loading-wrap"><div class="spinner"></div><span>Calculando predicciones…</span></div>';
  setStatus('spin', 'Calculando predicciones…');

  try {
    const params = new URLSearchParams();
    if (predDate) params.set('as_of', predDate);
    if (currentLot === 'quiniela') params.set('target_date', predDate || nextDrawDateISO('quiniela'));
    const qs = params.toString();
    const url = `/api/recommendations/${currentLot}${qs ? `?${qs}` : ''}`;
    const r = await api(url);
    if (currentLot === 'quiniela') await attachQuinielaMatchesToRecs(r);
    recsCache[cacheKey] = r;
    renderRecs(r);
    setStatus('ok', `Predicciones · ${r.total_draws} sorteos analizados${r.weights_used ? ' · pesos ajustados' : ''}`);

    // Si hay fecha: guardar predicciones en BD y comprobar resultado real
    if (predDate) {
      const consensusData = extractConsensusData(r.bets || []);
      apiPost(`/api/predictions/${currentLot}/save`, {
        date: predDate,
        bets: (r.bets || []).map((b: any) => ({
          id: b.id, strategy: b.strategy,
          numbers: b.numbers, extra_numbers: b.extra_numbers || null,
        })),
        consensus: consensusData,
      }).catch(() => {});
      await checkActualResult(predDate);
      await loadPerformance();
    }
  } catch (e: any) {
    if ((e as any).status === 401) {
      // Token expirado o sesión caducada
      renderAuthGate('recs');
      setStatus('err', 'Sesión expirada — inicia sesión de nuevo');
    } else {
      if (container) container.innerHTML = `<p style="color:var(--accent2);padding:.5rem">Error: ${e.message}</p>`;
      setStatus('err', 'Error en predicciones');
    }
  }
}

async function attachQuinielaMatchesToRecs(data: any) {
  const targetDate = data.target_date || data.as_of || predDate || nextDrawDateISO('quiniela');
  data.target_date = targetDate;
  if (!targetDate) return;
  if (!qlMatchesCache[targetDate]) {
    try {
      const r = await api(`/api/quiniela/matches/${targetDate}`);
      qlMatchesCache[targetDate] = r.matches || [];
    } catch {
      qlMatchesCache[targetDate] = [];
    }
  }
  data.matches = qlMatchesCache[targetDate];
}

/** Extrae los números del consenso a partir de los bets */
function extractConsensusData(bets: any[]): { numbers: number[]; extra_numbers: number[] } | null {
  if (!bets.length) return null;
  const meta      = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) {
    const signs = Array.from({ length: QL_SIGN_COUNT }, (_, i) => {
      const votes: Record<number, number> = {};
      for (const bet of bets) {
        const n = (bet.numbers || bet.combo || [])[i];
        if (n) votes[n] = (votes[n] || 0) + 1;
      }
      return Number(Object.entries(votes).sort((a, b) => +b[1] - +a[1] || +a[0] - +b[0])[0]?.[0] || 1);
    });
    const scoreVotes: Record<string, number> = {};
    for (const bet of bets) {
      const nums = qlNormalize(bet.numbers || bet.combo || []);
      if (nums.p15[0] >= 0 && nums.p15[1] >= 0) {
        const key = `${nums.p15[0]},${nums.p15[1]}`;
        scoreVotes[key] = (scoreVotes[key] || 0) + 1;
      }
    }
    const p15Key = Object.entries(scoreVotes).sort((a, b) => +b[1] - +a[1] || a[0].localeCompare(b[0]))[0]?.[0] || '1,1';
    const p15 = p15Key.split(',').map(Number);
    return { numbers: signs.concat(p15), extra_numbers: [] };
  }
  const numVotes: Record<number, number>  = {};
  const extraVotes: Record<number, number> = {};
  for (const bet of bets) {
    for (const n of (bet.numbers || []) as number[])  numVotes[n]  = (numVotes[n]  || 0) + 1;
    for (const n of (bet.extra_numbers || []) as number[]) extraVotes[n] = (extraVotes[n] || 0) + 1;
  }
  const nums   = Object.entries(numVotes)
    .sort((a, b) => +b[1] - +a[1]).slice(0, meta.mainCount).map(e => +e[0]).sort((a, b) => a - b);
  const extras = Object.entries(extraVotes)
    .sort((a, b) => +b[1] - +a[1]).slice(0, 2).map(e => +e[0]).sort((a, b) => a - b);
  return { numbers: nums, extra_numbers: extras };
}

// ── Backtest: comprobar resultado real para la fecha ───────────────
async function checkActualResult(date: string) {
  const section = el('predActualSection');
  if (!section) return;
  try {
    const rows = await api(`/api/draws/${currentLot}?from_date=${date}&to_date=${date}&limit=1`);
    if (rows && rows.length) {
      section.innerHTML = renderHitsComparison(date, rows[0]);
      section.style.display = 'block';
    } else {
      section.innerHTML = renderActualInputForm(date);
      section.style.display = 'block';
      wireActualForm();
    }
  } catch {
    section.innerHTML = renderActualInputForm(date);
    section.style.display = 'block';
    wireActualForm();
  }
}

function renderActualInputForm(date: string): string {
  const meta = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) {
    const rows = renderQuinielaPickerRows(true);
    return `
    <div class="actual-section pending" id="actualSectionInner">
      <div class="actual-header">
        <div>
          <div class="actual-title">Introduce el resultado real del ${date}</div>
          <div class="actual-date">Marca P1-P14 con 1/X/2 y el Pleno al 15 como goles local-visitante.</div>
        </div>
      </div>
      <div class="ql-picker-grid actual">${rows}</div>
      <div style="display:flex;gap:.5rem;margin-top:.8rem">
        <button class="btn primary" id="btnSubmitActual" style="font-size:.82rem">
          Guardar resultado y calcular desvios
        </button>
        <div id="actualSubmitStatus" style="font-size:.75rem;color:var(--text2);align-self:center"></div>
      </div>
    </div>`;
  }
  const numInputs = Array.from({ length: meta.mainCount }, (_, i) =>
    `<input type="number" class="actual-num-input" min="1" max="${meta.maxMain}" placeholder="${i + 1}º">`
  ).join('');

  let extraHtml = '';
  if (meta.hasExtra) {
    extraHtml = `
      <div class="actual-form-row">
        <label>Estrellas</label>
        <div class="actual-ball-input">
          <input type="number" class="actual-extra-input" min="1" max="${meta.maxExtra}" placeholder="★1">
          <input type="number" class="actual-extra-input" min="1" max="${meta.maxExtra}" placeholder="★2">
        </div>
      </div>`;
  }
  const claveHtml = meta.hasClave
    ? `<div class="actual-form-row"><label>Clave</label><input type="number" class="actual-clave-input" min="0" max="${meta.maxMain}" placeholder="Clave"></div>`
    : '';
  const compHtml = meta.hasComp
    ? `<div class="actual-form-row"><label>Complementario</label><input type="number" class="actual-comp-input" min="1" max="${meta.maxMain}" placeholder="Comp."></div>`
    : '';
  const reiHtml  = meta.hasRei
    ? `<div class="actual-form-row"><label>Reintegro</label><input type="number" class="actual-rei-input" min="0" max="9" placeholder="R."></div>`
    : '';

  return `
  <div class="actual-section pending" id="actualSectionInner">
    <div class="actual-header">
      <div>
        <div class="actual-title">📝 Introduce el resultado real del ${date}</div>
        <div class="actual-date">No hay sorteo registrado para esta fecha. Introdúcelo para calcular desviaciones.</div>
      </div>
    </div>
    <div class="actual-form">
      <div class="actual-form-row">
        <label>Números (${meta.mainCount})</label>
        <div class="actual-ball-input">${numInputs}</div>
      </div>
      ${extraHtml}${claveHtml}${compHtml}${reiHtml}
      <div style="display:flex;gap:.5rem;margin-top:.3rem">
        <button class="btn primary" id="btnSubmitActual" style="font-size:.82rem">
          ✅ Guardar resultado y calcular desvíos
        </button>
        <div id="actualSubmitStatus" style="font-size:.75rem;color:var(--text2);align-self:center"></div>
      </div>
    </div>
  </div>`;
}

function renderQuinielaPickerRows(actual = false): string {
  const pickClass = actual ? 'actual-ql-pick' : 'ql-pick';
  const goalClass = actual ? 'actual-ql-goal-pick' : 'ql-goal-pick';
  const signRows = Array.from({ length: QL_SIGN_COUNT }, (_, i) => `
    <div class="ql-pick-row">
      <div class="ql-pick-pos">P${i + 1}</div>
      <div class="ql-pick-options">
        ${QL_VALUES.map(v => `<button type="button" class="ql-pick ${pickClass} ${qlClass(v)}" data-pos="${i + 1}" data-value="${v}">${qlLabel(v)}</button>`).join('')}
      </div>
    </div>`).join('');
  const goalButtons = (side: 'home' | 'away') => QL_GOAL_VALUES
    .map(v => `<button type="button" class="ql-pick ql-goal ${goalClass}" data-side="${side}" data-value="${v}">${qlGoalLabel(v)}</button>`)
    .join('');
  return `${signRows}
    <div class="ql-pick-row p15-row">
      <div class="ql-pick-pos">P15</div>
      <div class="ql-p15-picker">
        <div class="ql-goal-group">
          <span>Local</span>
          <div class="ql-pick-options">${goalButtons('home')}</div>
        </div>
        <div class="ql-goal-sep">-</div>
        <div class="ql-goal-group">
          <span>Visitante</span>
          <div class="ql-pick-options">${goalButtons('away')}</div>
        </div>
      </div>
    </div>`;
}

function wireActualForm() {
  document.querySelectorAll<HTMLElement>('.actual-ql-pick').forEach(btn => {
    btn.addEventListener('click', () => {
      const pos = btn.dataset.pos;
      document.querySelectorAll<HTMLElement>(`.actual-ql-pick[data-pos="${pos}"]`)
        .forEach(b => b.classList.remove('selected'));
      btn.classList.add('selected');
    });
  });
  document.querySelectorAll<HTMLElement>('.actual-ql-goal-pick').forEach(btn => {
    btn.addEventListener('click', () => {
      const side = btn.dataset.side;
      document.querySelectorAll<HTMLElement>(`.actual-ql-goal-pick[data-side="${side}"]`)
        .forEach(b => b.classList.remove('selected'));
      btn.classList.add('selected');
    });
  });
  el('btnSubmitActual')?.addEventListener('click', submitActual);
}

async function submitActual() {
  const meta   = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) {
    const signs = Array.from({ length: QL_SIGN_COUNT }, (_, i) => {
      const btn = document.querySelector<HTMLElement>(`.actual-ql-pick.selected[data-pos="${i + 1}"]`);
      return Number(btn?.dataset.value || 0);
    });
    const homeBtn = document.querySelector<HTMLElement>('.actual-ql-goal-pick.selected[data-side="home"]');
    const awayBtn = document.querySelector<HTMLElement>('.actual-ql-goal-pick.selected[data-side="away"]');
    if (signs.some(n => !n) || !homeBtn || !awayBtn) {
      alert('Introduce P1-P14 y el marcador del Pleno al 15'); return;
    }
    const nums = signs.concat([Number(homeBtn.dataset.value), Number(awayBtn.dataset.value)]);
    const btn = el<HTMLButtonElement>('btnSubmitActual');
    const status = el('actualSubmitStatus');
    if (btn) { btn.disabled = true; btn.textContent = 'Guardando...'; }
    try {
      const body: any = { date: predDate, numbers: nums };
      const r = await apiPost(`/api/predictions/${currentLot}/actual`, body);
      Object.keys(recsCache).filter(k => k.startsWith(currentLot + '|')).forEach(k => delete recsCache[k]);
      delete cache[currentLot];
      const section = el('predActualSection');
      if (section) section.innerHTML = renderHitsComparison(predDate, body, r.predictions_updated);
      if (status) status.textContent = `${r.predictions_updated} predicciones actualizadas`;
      await loadData(currentLot);
      renderStats();
      await loadPerformance();
    } catch (e: any) {
      if (status) status.textContent = 'Error: ' + e.message;
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Guardar resultado y calcular desvios'; }
    }
    return;
  }
  const nums   = [...document.querySelectorAll<HTMLInputElement>('.actual-num-input')]
    .map(i => parseInt(i.value, 10)).filter(n => !isNaN(n) && n > 0);
  if (nums.length < meta.mainCount) {
    alert(`Introduce ${meta.mainCount} números principales`); return;
  }

  const extras = [...document.querySelectorAll<HTMLInputElement>('.actual-extra-input')]
    .map(i => parseInt(i.value, 10)).filter(n => !isNaN(n) && n > 0);
  const clave  = parseInt(document.querySelector<HTMLInputElement>('.actual-clave-input')?.value || '', 10);
  const comp   = parseInt(document.querySelector<HTMLInputElement>('.actual-comp-input')?.value || '', 10);
  const rei    = parseInt(document.querySelector<HTMLInputElement>('.actual-rei-input')?.value  || '', 10);

  const btn    = el<HTMLButtonElement>('btnSubmitActual');
  const status = el('actualSubmitStatus');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Guardando…'; }

  try {
    const body: any = { date: predDate, numbers: nums.sort((a,b)=>a-b) };
    if (extras.length) body.extra_numbers    = extras.sort((a,b)=>a-b);
    if (!isNaN(clave)) body.clave            = clave;
    if (!isNaN(comp))  body.complementario   = comp;
    if (!isNaN(rei))   body.reintegro        = rei;

    const r = await apiPost(`/api/predictions/${currentLot}/actual`, body);

    // Invalidar cachés para que todo se recalcule con el nuevo sorteo
    Object.keys(recsCache).filter(k => k.startsWith(currentLot + '|')).forEach(k => delete recsCache[k]);
    delete cache[currentLot];

    // Actualizar la sección con la comparativa
    const section = el('predActualSection');
    if (section) {
      section.innerHTML = renderHitsComparison(predDate, body, r.predictions_updated);
    }
    if (status) status.textContent = `✅ ${r.predictions_updated} predicciones actualizadas`;

    // Recargar sorteos y actualizar la fila de estadísticas (Último Sorteo, etc.)
    await loadData(currentLot);
    renderStats();

    // Recargar rendimiento histórico
    await loadPerformance();
  } catch (e: any) {
    if (status) status.textContent = '❌ Error: ' + e.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '✅ Guardar resultado y calcular desvíos'; }
  }
}

function renderHitsComparison(date: string, draw: any, predictionsUpdated?: number): string {
  const meta      = LOTTERIES_META[currentLot];
  if (meta.isQuiniela) return renderQuinielaHitsComparison(date, draw, predictionsUpdated);
  const cacheKey  = currentLot + '|' + date;
  const rData     = recsCache[cacheKey];
  const bets      = rData?.bets || [];
  const actual    = new Set<number>(draw.numbers || []);
  const actualEx  = new Set<number>(draw.extra_numbers || []);

  // Comparativa por estrategia
  let stratRows = '';
  for (const bet of bets) {
    const predSet  = new Set<number>(bet.numbers || []);
    const hits     = [...predSet].filter(n => actual.has(n)).length;
    const predExSet = new Set<number>(bet.extra_numbers || []);
    const exHits   = [...predExSet].filter(n => actualEx.has(n)).length;
    const ballsHtml = (bet.numbers || []).map((n: number) =>
      `<div class="cb ${actual.has(n) ? 'hit' : 'miss'}">${n}</div>`
    ).join('');
    const extraHtml = (bet.extra_numbers || []).map((n: number) =>
      `<div class="cb ${actualEx.has(n) ? 'extra-hit' : 'extra-miss'}">★${n}</div>`
    ).join('');
    stratRows += `
    <tr>
      <td style="color:var(--text2);font-size:.75rem">${bet.icon || ''} ${bet.strategy}</td>
      <td><div style="display:flex;flex-wrap:wrap;gap:3px">${ballsHtml}${extraHtml ? `<span style="margin:0 4px;color:var(--text2)">|</span>${extraHtml}` : ''}</div></td>
      <td style="text-align:center">
        <span class="hits-badge">${hits}/${meta.mainCount}${exHits ? ` + ★${exHits}` : ''}</span>
      </td>
    </tr>`;
  }

  // Bolas del resultado real
  const actualBalls = [...(draw.numbers || [])].sort((a,b)=>a-b).map((n: number) =>
    `<div class="cb hit">${n}</div>`
  ).join('');
  const actualExBalls = [...(draw.extra_numbers || [])].sort((a,b)=>a-b).map((n: number) =>
    `<div class="cb extra-hit">★${n}</div>`
  ).join('');

  const updatedNote = predictionsUpdated !== undefined
    ? `<span style="color:var(--accent3);font-size:.72rem">· ${predictionsUpdated} predicciones registradas</span>`
    : '';

  return `
  <div class="actual-section" id="actualSectionInner">
    <div class="actual-header">
      <div>
        <div class="actual-title">✅ Resultado real del ${date}</div>
        <div class="actual-date">Comparativa de desvíos por estrategia ${updatedNote}</div>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center">
        ${actualBalls}
        ${actualExBalls ? `<span style="margin:0 4px;color:var(--text2)">|</span>${actualExBalls}` : ''}
      </div>
    </div>
    ${stratRows ? `
    <table style="width:100%;border-collapse:collapse;font-size:.78rem;margin-top:.5rem">
      <thead>
        <tr style="color:var(--text2);border-bottom:1px solid var(--border)">
          <th style="text-align:left;padding:.3rem .5rem;font-weight:600">Estrategia</th>
          <th style="text-align:left;padding:.3rem .5rem;font-weight:600">Números predichos</th>
          <th style="padding:.3rem .5rem;font-weight:600">Aciertos</th>
        </tr>
      </thead>
      <tbody>${stratRows}</tbody>
    </table>` : ''}
  </div>`;
}

// ── Rendimiento histórico de estrategias ───────────────────────────
function renderQuinielaHitsComparison(date: string, draw: any, predictionsUpdated?: number): string {
  const cacheKey = currentLot + '|' + date;
  const rData = recsCache[cacheKey];
  const bets = rData?.bets || [];
  const actual = qlNormalize(draw.numbers || []).numbers;
  let stratRows = '';
  for (const bet of bets) {
    const combo = qlNormalize(bet.numbers || bet.combo || []).numbers;
    const hits = qlHits(combo, actual);
    const hitSet = new Set<number>();
    combo.slice(0, QL_SIGN_COUNT).forEach((n: number, i: number) => { if (actual[i] === n) hitSet.add(i + 1); });
    if (combo[14] === actual[14] && combo[15] === actual[15]) hitSet.add(QL_TOTAL_POS);
    stratRows += `
      <tr>
        <td style="color:var(--text2);font-size:.75rem">${bet.icon || ''} ${bet.strategy}</td>
        <td>${qlStrip(combo, hitSet)}</td>
        <td style="text-align:center"><span class="hits-badge">${hits}/${QL_TOTAL_POS}</span></td>
      </tr>`;
  }
  const updatedNote = predictionsUpdated !== undefined
    ? `<span style="color:var(--accent3);font-size:.72rem">- ${predictionsUpdated} predicciones registradas</span>`
    : '';
  return `
  <div class="actual-section" id="actualSectionInner">
    <div class="actual-header">
        <div>
          <div class="actual-title">Resultado real del ${date}</div>
          <div class="actual-date">Comparativa de P1-P14 y Pleno al 15 ${updatedNote}</div>
        </div>
      ${qlStrip(actual)}
    </div>
    ${stratRows ? `
    <table style="width:100%;border-collapse:collapse;font-size:.78rem;margin-top:.5rem">
      <thead>
        <tr style="color:var(--text2);border-bottom:1px solid var(--border)">
          <th style="text-align:left;padding:.3rem .5rem;font-weight:600">Estrategia</th>
          <th style="text-align:left;padding:.3rem .5rem;font-weight:600">Pronostico</th>
          <th style="padding:.3rem .5rem;font-weight:600">Aciertos</th>
        </tr>
      </thead>
      <tbody>${stratRows}</tbody>
    </table>` : ''}
  </div>`;
}

async function loadPerformance() {
  const section = el('predPerfSection');
  if (!section) return;
  try {
    const r = await api(`/api/predictions/${currentLot}/performance`);
    if (!r.has_data) { section.style.display = 'none'; return; }
    section.innerHTML = renderPerformance(r);
    section.style.display = 'block';
  } catch {
    section.style.display = 'none';
  }
}

function renderPerformance(r: any): string {
  const rows     = r.rows || [];
  const weights  = r.weights || {};
  const maxHits  = Math.max(...rows.map((x: any) => x.avg_main_hits), 0.01);
  const meta = LOTTERIES_META[currentLot];
  const hitThreshold = r.hit_threshold || (meta.isQuiniela ? 10 : 3);

  const STRAT_NAMES: Record<number, string> = {
    1: '🔥 Los Más Frecuentes', 2: '⚡ Racha Caliente',
    3: '⏳ Números Pendientes',  4: '🔗 Mejores Compañeros',
    5: '⚖️ Equilibrada',       [-1 as any]: '🏆 Consenso',
  };

  const trows = rows.map((row: any) => {
    const w      = weights[row.strategy_id];
    const wHtml  = w
      ? `<span class="w-badge ${w > 1.05 ? 'w-above' : w < 0.95 ? 'w-below' : 'w-neutral'}">×${w.toFixed(2)}</span>`
      : `<span class="w-badge w-neutral">—</span>`;
    const barW   = ((row.avg_main_hits / maxHits) * 100).toFixed(0);
    const name   = STRAT_NAMES[row.strategy_id] || row.strategy_name;
    const pct3   = row.total > 0 ? ((row.hits_3plus / row.total) * 100).toFixed(0) : '—';

    return `<tr>
      <td style="color:var(--text2)">${name}</td>
      <td style="text-align:center;font-weight:700">${row.total}</td>
      <td>
        <div style="display:flex;align-items:center;gap:.4rem">
          <div class="perf-bar-wrap"><div class="perf-bar-fill" style="width:${barW}%"></div></div>
          <span style="font-weight:600;color:var(--accent)">${row.avg_main_hits.toFixed(2)}</span>
        </div>
      </td>
      <td style="text-align:center">${pct3}%</td>
      <td style="text-align:center">${row.best_hit ?? '—'}</td>
      <td style="text-align:center">${wHtml}</td>
    </tr>`;
  }).join('');

  return `
  <div class="perf-section">
    <div class="perf-title">📈 Rendimiento histórico de estrategias
      <span style="font-size:.65rem;font-weight:400;color:var(--text2)">
        — las predicciones guardadas vs. resultados reales registrados
      </span>
    </div>
    <table class="perf-table">
      <thead>
        <tr>
          <th>Estrategia</th>
          <th style="text-align:center">Nº predicciones</th>
          <th>Media aciertos</th>
          <th style="text-align:center">% &gt;=${hitThreshold} ac.</th>
          <th style="text-align:center">Mejor</th>
          <th style="text-align:center">Peso actual</th>
        </tr>
      </thead>
      <tbody>${trows}</tbody>
    </table>
    <div style="font-size:.65rem;color:var(--text2);margin-top:.6rem;line-height:1.6">
      El <strong>Peso actual</strong> ajusta las métricas mostradas en las predicciones futuras.
      Estrategias con <span style="color:#3fb950">× &gt; 1</span> han rendido mejor que la media;
      con <span style="color:#f85149">× &lt; 1</span> por debajo.
      Se activa con ≥ 3 predicciones registradas por estrategia.
    </div>
  </div>`;
}

// ── Tarjeta Consenso ───────────────────────────────────────────────
function buildQuinielaConsensusCard(bets: any[], total: number, matches: any[] = []): string {
  if (bets.length < 2) return '';
  const fixtures = new Map<number, any>();
  matches.forEach(m => fixtures.set(Number(m.position), m));
  const fixtureHtml = (pos: number) => {
    const m = fixtures.get(pos);
    if (!m) return '';
    return `<div class="ql-fixture-name" title="${escapeHtml(m.home_team)} vs ${escapeHtml(m.away_team)}">
      <span>${escapeHtml(m.home_team)}</span>
      <em>vs</em>
      <span>${escapeHtml(m.away_team)}</span>
    </div>`;
  };
  const consensus = Array.from({ length: QL_SIGN_COUNT }, (_, i) => {
    const votes: Record<number, number> = {};
    for (const bet of bets) {
      const n = (bet.numbers || bet.combo || [])[i];
      if (n) votes[n] = (votes[n] || 0) + 1;
    }
    const winner = Number(Object.entries(votes).sort((a, b) => +b[1] - +a[1] || +a[0] - +b[0])[0]?.[0] || 1);
    return { value: winner, votes: votes[winner] || 0 };
  });
  const scoreVotes: Record<string, number> = {};
  for (const bet of bets) {
    const nums = qlNormalize(bet.numbers || bet.combo || []);
    if (nums.p15[0] >= 0 && nums.p15[1] >= 0) {
      const key = `${nums.p15[0]},${nums.p15[1]}`;
      scoreVotes[key] = (scoreVotes[key] || 0) + 1;
    }
  }
  const p15Key = Object.entries(scoreVotes).sort((a, b) => +b[1] - +a[1] || a[0].localeCompare(b[0]))[0]?.[0] || '1,1';
  const p15Votes = scoreVotes[p15Key] || 0;
  const p15 = p15Key.split(',').map(Number);
  const consensusNums = consensus.map(x => x.value).concat(p15);
  const consensusScore = Math.round((consensus.reduce((s, x) => s + x.votes, 0) + p15Votes) / (bets.length * QL_TOTAL_POS) * 100);
  const cells = consensus.map((x, i) => `
    <div class="ql-cons-cell">
      ${qlCell(x.value, i + 1)}
      <span>${x.votes}/${bets.length}</span>
      ${fixtureHtml(i + 1)}
    </div>`).join('') + `
    <div class="ql-cons-cell">
      ${qlP15Cell(p15, QL_TOTAL_POS)}
      <span>${p15Votes}/${bets.length}</span>
      ${fixtureHtml(QL_TOTAL_POS)}
    </div>`;
  return `
  <div class="cons-card ql-cons-card ${matches.length ? 'has-fixtures' : ''}">
    <div class="cons-header">
      <div>
        <div class="cons-badge">Consenso Quiniela</div>
        <div class="cons-subtitle">Signo mas respaldado por posicion al cruzar las ${bets.length} estrategias${matches.length ? ', con equipos registrados para la fecha.' : '.'}</div>
      </div>
      <div class="cons-score-wrap">
        <div class="cons-score-val">${consensusScore}%</div>
        <div class="cons-score-lbl">acuerdo<br>medio</div>
      </div>
    </div>
    <div class="ql-cons-grid">${cells}</div>
    <button class="btn primary cons-use-btn"
      style="width:100%;margin-top:.9rem;font-size:.83rem;padding:.55rem"
      data-numbers='${JSON.stringify(consensusNums)}'
      data-extras='[]'>
      Usar como Mi Apuesta
    </button>
    <div style="font-size:.65rem;color:var(--text2);margin-top:.65rem">
      Basada en ${total} jornadas historicas. P15 se mide como marcador exacto.
    </div>
  </div>`;
}

function buildConsensusCard(bets: any[], meta: typeof LOTTERIES_META[string], total: number): string {
  if (meta.isQuiniela) return buildQuinielaConsensusCard(bets, total);
  if (bets.length < 2) return '';

  const mainCount = meta.mainCount;

  // Contar en cuántas estrategias aparece cada número y su frecuencia histórica máxima
  const numVotes: Record<number, number>  = {};
  const numFreqs: Record<number, number>  = {};
  const extraVotes: Record<number, number> = {};
  const extraFreqs: Record<number, number> = {};

  for (const bet of bets) {
    for (const n of (bet.numbers || []) as number[])
      numVotes[n] = (numVotes[n] || 0) + 1;
    for (const ns of (bet.number_stats || []) as any[])
      numFreqs[ns.number] = Math.max(numFreqs[ns.number] || 0, ns.frequency || 0);
    for (const n of (bet.extra_numbers || []) as number[])
      extraVotes[n] = (extraVotes[n] || 0) + 1;
    for (const es of (bet.extra_stats || []) as any[])
      extraFreqs[es.number] = Math.max(extraFreqs[es.number] || 0, es.frequency || 0);
  }

  // Ordenar por votos DESC, desempate por frecuencia histórica DESC
  const sortedNums = Object.entries(numVotes)
    .map(([k, v]) => ({ n: +k, votes: v, freq: numFreqs[+k] || 0 }))
    .sort((a, b) => b.votes - a.votes || b.freq - a.freq);

  const consensusNums = sortedNums.slice(0, mainCount).map(x => x.n).sort((a, b) => a - b);
  const numVoteMap    = Object.fromEntries(sortedNums.map(x => [x.n, x.votes]));

  // Estrellas (EuroMillón)
  let consensusExtras: number[] = [];
  const extraVoteMap: Record<number, number> = {};
  if (meta.hasExtra && Object.keys(extraVotes).length >= 2) {
    const sortedExtras = Object.entries(extraVotes)
      .map(([k, v]) => ({ n: +k, votes: v, freq: extraFreqs[+k] || 0 }))
      .sort((a, b) => b.votes - a.votes || b.freq - a.freq);
    consensusExtras = sortedExtras.slice(0, 2).map(x => x.n).sort((a, b) => a - b);
    sortedExtras.forEach(x => { extraVoteMap[x.n] = x.votes; });
  }

  // Score: media de votos de los números elegidos / máximo posible
  const sumVotes    = consensusNums.reduce((s, n) => s + (numVoteMap[n] || 0), 0);
  const maxPossible = bets.length * mainCount;
  const consensusScore = Math.round(sumVotes / maxPossible * 100);

  // Estadísticas de rendimiento: media de todas las estrategias
  const avgPct3plus = Math.round(bets.reduce((s, b) => s + (b.pct_3plus || 0), 0) / bets.length);
  const avgExpected = (bets.reduce((s, b) => s + (b.expected_matches || 0), 0) / bets.length).toFixed(1);

  // Nivel de color por votos
  const voteCls = (votes: number) =>
    votes === bets.length ? 'all' :
    votes >= Math.ceil(bets.length * 0.6) ? 'most' : 'some';

  // Bolas principales
  let ballsHtml = consensusNums.map(n => {
    const votes = numVoteMap[n] || 0;
    return `<div class="cons-ball ${voteCls(votes)}" title="${votes} de ${bets.length} estrategias">
      <div class="cons-num">${n}</div>
      <div class="cons-vtag">${votes}/${bets.length}</div>
    </div>`;
  }).join('');

  // Estrellas
  if (consensusExtras.length) {
    ballsHtml += `<div class="cons-star-sep">Estrellas:</div>`;
    ballsHtml += consensusExtras.map(n => {
      const votes = extraVoteMap[n] || 0;
      return `<div class="cons-ball star" title="${votes} de ${bets.length} estrategias">
        <div class="cons-num">★${n}</div>
        <div class="cons-vtag">${votes}/${bets.length}</div>
      </div>`;
    }).join('');
  }

  // Razonamiento automático
  const reasons: string[] = [];
  const unanimous = consensusNums.filter(n => (numVoteMap[n] || 0) === bets.length);
  const majority  = consensusNums.filter(n => {
    const v = numVoteMap[n] || 0;
    return v >= Math.ceil(bets.length * 0.6) && v < bets.length;
  });
  if (unanimous.length)
    reasons.push(`${unanimous.join(', ')} elegido${unanimous.length > 1 ? 's' : ''} por <strong>todas</strong> las estrategias`);
  if (majority.length)
    reasons.push(`${majority.join(', ')} respaldado${majority.length > 1 ? 's' : ''} por mayoría de estrategias`);
  reasons.push(`Nivel de acuerdo global: <strong>${consensusScore}%</strong>`);
  if (avgPct3plus > 0)
    reasons.push(`Media de sorteos con ≥3 aciertos entre estrategias: <strong>${avgPct3plus}%</strong>`);
  reasons.push(`Basada en análisis estadístico de <strong>${total}</strong> sorteos históricos`);

  return `
  <div class="cons-card">
    <div class="cons-header">
      <div>
        <div class="cons-badge">🏆 Apuesta Consenso</div>
        <div class="cons-subtitle">
          La combinación más respaldada al cruzar las ${bets.length} estrategias de análisis.
          Los números con mayor acuerdo entre métodos tienen más probabilidad estadística de ser robustos.
        </div>
      </div>
      <div class="cons-score-wrap">
        <div class="cons-score-val">${consensusScore}%</div>
        <div class="cons-score-lbl">acuerdo<br>entre<br>estrategias</div>
      </div>
    </div>

    <div class="cons-body">
      <div class="cons-balls-wrap">${ballsHtml}</div>

      <div>
        <div class="cons-meter-lbl">Nivel de consenso entre estrategias</div>
        <div class="cons-meter">
          <div class="cons-meter-fill" style="width:${consensusScore}%"></div>
        </div>

        <div class="cons-stats">
          <div class="cons-stat">
            <div class="cons-stat-val" style="color:#3fb950">${avgPct3plus}%</div>
            <div class="cons-stat-lbl">media sorteos<br>con ≥3 aciertos</div>
          </div>
          <div class="cons-stat">
            <div class="cons-stat-val" style="color:var(--accent)">${avgExpected}</div>
            <div class="cons-stat-lbl">media aciertos<br>esperados</div>
          </div>
        </div>

        <div class="rec-rationale">
          <div class="rec-rationale-title">Por qué esta combinación</div>
          <ul>${reasons.map(r => `<li>${r}</li>`).join('')}</ul>
        </div>

        <div style="font-size:.62rem;color:var(--text2);margin-top:.6rem;line-height:1.5">
          🟡 Todas las estrategias &nbsp; 🟣 Mayoría &nbsp; 🔵 Minoría
        </div>

        <button class="btn primary cons-use-btn"
          style="width:100%;margin-top:.9rem;font-size:.83rem;padding:.55rem"
          data-numbers='${JSON.stringify(consensusNums)}'
          data-extras='${JSON.stringify(consensusExtras)}'>
          🎯 Usar como Mi Apuesta
        </button>
      </div>
    </div>
  </div>`;
}

function renderQuinielaTeamContext(ctx: any): string {
  const fixtures = ctx?.fixtures || [];
  if (!fixtures.length) return '';
  const recentLine = (f: any) => {
    const homeRecent = f.home_recent || {};
    const awayRecent = f.away_recent || {};
    const h2h = (f.recent_h2h || []).slice(0, 3)
      .map((m: any) => `${escapeHtml(m.label || qlLabel(m.sign))}${m.score ? ` ${escapeHtml(m.score)}` : ''}`)
      .join(' · ');
    return `
      <div class="ql-team-recent">
        <span>${escapeHtml(f.home_team || '')}: ${escapeHtml(homeRecent.form || '-')} · ${escapeHtml(homeRecent.streak_label || 'sin datos')}</span>
        <span>${escapeHtml(f.away_team || '')}: ${escapeHtml(awayRecent.form || '-')} · ${escapeHtml(awayRecent.streak_label || 'sin datos')}</span>
        <span>H2H reciente: ${h2h || 'sin datos'}</span>
      </div>`;
  };
  return `
    <div class="ql-team-context">
      <div class="ql-team-context-head">
        <strong>Modelo de equipos</strong>
        <span>Campaña ${escapeHtml(ctx.campaign || '-')} · confianza ${ctx.confidence || 0}%</span>
      </div>
      <div class="ql-team-context-grid">
        ${fixtures.slice(0, QL_TOTAL_POS).map((f: any) => `
          <div class="ql-team-context-row">
            <div class="ql-team-pick ${qlClass(f.pick)}">P${f.position} ${escapeHtml(f.label || qlLabel(f.pick))}</div>
            <div class="ql-team-match">
              <strong>${escapeHtml(f.home_team || '')}</strong>
              <span>vs</span>
              <strong>${escapeHtml(f.away_team || '')}</strong>
            </div>
            <div class="ql-team-metrics">
              ${f.confidence || 0}% · GA ${f.goal_average_edge ?? 0}
            </div>
            ${f.h2h_balance ? `
              <div class="ql-team-h2h">
                H2H directo: 1=${f.h2h_balance.home_wins} X=${f.h2h_balance.draws} 2=${f.h2h_balance.away_wins}
                · G:${f.h2h_balance.goals_home}-${f.h2h_balance.goals_away}
              </div>` : ''}
            ${recentLine(f)}
          </div>`).join('')}
      </div>
      <div class="ql-team-context-foot">
        Basado en historico de equipos, H2H directo y reciente, rachas de victorias/derrotas, campaña actual y goal average.
      </div>
    </div>`;
}

function renderQuinielaRecs(data: any) {
  const bets = data.bets || [];
  const total = data.total_draws || 0;
  const matches = data.matches || [];
  const subtitle = el('recSubtitle');
  if (subtitle)
    subtitle.textContent = `La Quiniela - ${data.target_date || nextDrawDate(currentLot)} - Analisis de ${total} jornadas historicas`;

  // Lanzar agente IA en paralelo
  const targetDate = data.target_date || nextDrawDateISO('quiniela') || '';
  if (targetDate) loadQuinielaAgent(targetDate);

  const container = el('recContainer');
  if (!container) return;
  if (!bets.length) {
    container.innerHTML = '<p style="color:var(--text2);padding:.5rem">No hay suficientes jornadas. Sincroniza o importa datos primero.</p>';
    return;
  }

  const teamOnly = bets.length === 1 && !!bets[0]?.team_context;
  let html = teamOnly ? '' : buildQuinielaConsensusCard(bets, total, matches);
  html += '<div class="rec-grid ql-rec-grid">';
  for (const bet of bets) {
    const combo = qlNormalize(bet.numbers || bet.combo || []).numbers;
    const dist = bet.distribution || {};
    const showSimulation = !teamOnly && Object.keys(dist).length > 0;
    const maxDist = Math.max(...Object.values(dist as Record<string, number>), 1);
    const distHtml = Array.from({ length: QL_TOTAL_POS + 1 }, (_, i) => QL_TOTAL_POS - i).map(k => {
      const cnt = (dist as any)[k] || 0;
      const pct = total ? (cnt / total * 100).toFixed(1) : '0.0';
      const w = (cnt / maxDist * 100).toFixed(0);
      const col = k >= 10 ? '#3fb950' : k >= 8 ? '#e3b341' : k >= 5 ? 'var(--accent)' : 'var(--border)';
      return `
        <div class="rec-perf-row">
          <div class="rec-perf-lbl">${k} ac.</div>
          <div class="rec-perf-wrap"><div class="rec-perf-fill" style="width:${w}%;background:${col}"></div></div>
          <div class="rec-perf-cnt">${cnt} <span style="color:var(--text2);font-size:.6rem">${pct}%</span></div>
        </div>`;
    }).join('');
    const ratHtml = (bet.rationale || []).map((r: string) => `<li>${r}</li>`).join('');
    html += `
    <div class="rec-card ql-rec-card ${bet.rank === 1 ? 'rank1' : ''}">
      <div class="rec-rank ${bet.rank === 1 ? 'best' : ''}">${bet.rank === 1 ? 'Mejor' : `#${bet.rank}`}</div>
      <div class="rec-icon">${bet.icon}</div>
      <div class="rec-strategy">${bet.strategy}</div>
      <div class="rec-desc">${bet.description}</div>
      ${qlStrip(combo)}
      ${bet.team_context ? renderQuinielaTeamContext(bet.team_context) : ''}
      ${showSimulation ? `<div class="rec-stats">
        <div class="rec-stat">
          <div class="rec-stat-val" style="color:#3fb950">${bet.pct_10plus ?? bet.pct_3plus ?? 0}%</div>
          <div class="rec-stat-lbl">jornadas con<br>&gt;=10 ac.</div>
        </div>
        <div class="rec-stat">
          <div class="rec-stat-val" style="color:var(--accent)">${bet.expected_matches ?? 0}</div>
          <div class="rec-stat-lbl">aciertos<br>esperados</div>
        </div>
      </div>` : ''}
      <div class="rec-stat" style="margin-bottom:.8rem">
        <div class="rec-stat-val" style="color:#e3b341">${bet.confidence ?? 0}%</div>
          <div class="rec-stat-lbl">${teamOnly ? 'confianza del modelo por equipos' : 'confianza media por posicion'}</div>
      </div>
      <hr class="rec-divider">
      ${showSimulation ? `<div class="rec-perf-bar">${distHtml}</div>` : ''}
      <div class="rec-rationale">
        <div class="rec-rationale-title">Metodologia</div>
        <ul>${ratHtml}</ul>
      </div>
      <button class="btn rec-use-btn" style="width:100%;margin-top:.8rem;font-size:.78rem"
        data-numbers='${JSON.stringify(combo)}'
        data-extras='[]'>
        Usar como Mi Apuesta
      </button>
    </div>`;
  }
  html += '</div>';
  container.innerHTML = html;
  container.querySelectorAll<HTMLElement>('.rec-use-btn, .cons-use-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      loadBetFromRec(JSON.parse(btn.dataset.numbers || '[]'), []);
    });
  });
}

// ── Agente IA Quiniela ─────────────────────────────────────────────

let qlAgentCache: Record<string, any> = {};

async function loadQuinielaAgent(drawDate: string) {
  const section   = el('qlAgentSection');
  const container = el('qlAgentContainer');
  if (!section || !container) return;

  section.style.display = 'block';

  // Caché hit
  if (qlAgentCache[drawDate]) {
    renderQuinielaAgentCard(qlAgentCache[drawDate]);
    return;
  }

  container.innerHTML = '<div class="loading-wrap"><div class="spinner"></div><span>Consultando agente de análisis…</span></div>';

  try {
    const data = await api(`/api/quiniela/agent/${drawDate}`);
    qlAgentCache[drawDate] = data;
    renderQuinielaAgentCard(data);
  } catch (e: any) {
    container.innerHTML = `<div class="ql-agent-error">
      <span>⚠️</span>
      <p>No se pudo cargar el análisis del agente: ${escapeHtml(e?.message || 'error desconocido')}</p>
    </div>`;
  }
}

function renderQuinielaAgentCard(data: any) {
  const container = el('qlAgentContainer');
  const subtitle  = el('qlAgentSubtitle');
  if (!container) return;

  if (!data?.available) {
    container.innerHTML = `<div class="ql-agent-empty">
      <p>📭 ${escapeHtml(data?.error || 'No hay partidos registrados para esta jornada.')}</p>
      <p style="color:var(--text2);font-size:.82rem">Registra primero los partidos de la jornada en la pestaña <strong>Equipos</strong>.</p>
    </div>`;
    return;
  }

  const fixtures  = data.fixtures || [];
  const stats     = data.stats    || {};
  const sources   = data.sources  || [];

  if (subtitle) {
    subtitle.textContent = `${data.draw_date} · ${sources.join(' · ')}`;
  }

  // ── Resumen global ────────────────────────────────────────────────
  const confColor = (c: number) => c >= 65 ? '#3fb950' : c >= 50 ? '#e3b341' : 'var(--text2)';

  const summaryHtml = `
    <div class="ql-agent-summary">
      <div class="ql-agent-stat">
        <div class="ql-agent-stat-val" style="color:${confColor(stats.avg_confidence || 0)}">${stats.avg_confidence ?? '—'}%</div>
        <div class="ql-agent-stat-lbl">Confianza media</div>
      </div>
      <div class="ql-agent-stat">
        <div class="ql-agent-stat-val" style="color:#3fb950">${stats.high_confidence ?? 0}</div>
        <div class="ql-agent-stat-lbl">Alta confianza (≥65%)</div>
      </div>
      <div class="ql-agent-stat">
        <div class="ql-agent-stat-val" style="color:#e3b341">${stats.doubles_suggested ?? 0}</div>
        <div class="ql-agent-stat-lbl">Dobles sugeridos</div>
      </div>
      <div class="ql-agent-stat">
        <div class="ql-agent-stat-val" style="color:var(--accent)">${stats.with_web_data ?? 0}</div>
        <div class="ql-agent-stat-lbl">Con datos web</div>
      </div>
      <div class="ql-agent-stat">
        <div class="ql-agent-stat-val">${stats.with_h2h ?? 0}</div>
        <div class="ql-agent-stat-lbl">Con H2H directo</div>
      </div>
      <div class="ql-agent-stat">
        <div class="ql-agent-stat-val">${stats.with_ql_history ?? 0}</div>
        <div class="ql-agent-stat-lbl">Con historial Quiniela</div>
      </div>
    </div>`;

  // ── Helpers para P15 ─────────────────────────────────────────────
  const GOAL_COLORS: Record<number, string> = {
    0: '#8b949e',   // gris — pocos goles
    1: '#58a6ff',   // azul
    2: '#e3b341',   // amarillo
    3: '#f85149',   // rojo — muchos goles
  };
  const GOAL_LABELS: Record<number, string> = { 0: '0', 1: '1', 2: '2', 3: '3+' };

  function renderP15GoalBar(probs: Record<number, number>, bucket: number): string {
    if (!probs) return '';
    return `<div class="ql-p15-bar">
      ${[0, 1, 2, 3].map(k => {
        const pct = probs[k] ?? 0;
        const active = k === bucket;
        return `<div class="ql-p15-bucket ${active ? 'active' : ''}"
                     style="--col:${GOAL_COLORS[k]}">
          <div class="ql-p15-fill" style="height:${pct}%"></div>
          <div class="ql-p15-lbl">${GOAL_LABELS[k]}</div>
          <div class="ql-p15-pct">${pct}%</div>
        </div>`;
      }).join('')}
    </div>`;
  }

  // ── Tabla de partidos ─────────────────────────────────────────────
  const fixtureRows = fixtures.map((f: any) => {
    const conf    = f.confidence ?? 0;
    const confW   = Math.min(100, conf);
    const confCol = confColor(conf);

    // Web badges
    const webHome = f.web_home;
    const webAway = f.web_away;
    const homeBadge = webHome
      ? `<span class="ql-agent-web-badge" title="${escapeHtml(webHome.competition || '')}">
          #${webHome.position ?? '?'} · ${webHome.last_5 ? escapeHtml(webHome.last_5) : webHome.points != null ? webHome.points + 'pts' : ''}
         </span>`
      : '';
    const awayBadge = webAway
      ? `<span class="ql-agent-web-badge" title="${escapeHtml(webAway.competition || '')}">
          #${webAway.position ?? '?'} · ${webAway.last_5 ? escapeHtml(webAway.last_5) : webAway.points != null ? webAway.points + 'pts' : ''}
         </span>`
      : '';

    // Razones (tooltip al hover)
    const reasons = (f.reasons || []).slice(0, 4).map((r: string) => `<li>${escapeHtml(r)}</li>`).join('');
    const reasonsTip = f.reasons?.length
      ? `<div class="ql-agent-reasons"><ul>${reasons}</ul></div>`
      : '';

    // ── Fila P15 — análisis de goles ─────────────────────────────
    if (f.is_p15) {
      const hBucket = f.predicted_home_goals ?? 1;
      const aBucket = f.predicted_away_goals ?? 1;
      const hAvg    = f.predicted_home_avg ?? 0;
      const aAvg    = f.predicted_away_avg ?? 0;
      const sig     = f.signals || {};

      const signalRows = [
        sig.hist_home_scored   != null ? `<tr><td>Local hist. (como local)</td><td><strong>${sig.hist_home_scored}</strong> goles/p</td></tr>` : '',
        sig.hist_away_scored   != null ? `<tr><td>Visitante hist. (como visit.)</td><td><strong>${sig.hist_away_scored}</strong> goles/p</td></tr>` : '',
        sig.hist_home_conceded != null ? `<tr><td>Goles encajados local</td><td><strong>${sig.hist_home_conceded}</strong>/p</td></tr>` : '',
        sig.hist_away_conceded != null ? `<tr><td>Goles encajados visitante</td><td><strong>${sig.hist_away_conceded}</strong>/p</td></tr>` : '',
        sig.h2h_home_avg       != null ? `<tr><td>H2H — goles local</td><td><strong>${sig.h2h_home_avg}</strong>/p</td></tr>` : '',
        sig.h2h_away_avg       != null ? `<tr><td>H2H — goles visitante</td><td><strong>${sig.h2h_away_avg}</strong>/p</td></tr>` : '',
        sig.web_home_gf_pm     != null ? `<tr><td>Local web (temporada)</td><td><strong>${sig.web_home_gf_pm}</strong> goles/p</td></tr>` : '',
        sig.web_away_gf_pm     != null ? `<tr><td>Visitante web (temporada)</td><td><strong>${sig.web_away_gf_pm}</strong> goles/p</td></tr>` : '',
      ].filter(Boolean).join('');

      return `
        <div class="ql-agent-row ql-p15-row">
          <div class="ql-agent-pos" style="color:#e3b341;font-weight:800">P15</div>
          <div class="ql-agent-teams">
            <div class="ql-agent-home">
              <span class="ql-agent-team-name">${escapeHtml(f.home_team || '')}</span>
              ${homeBadge}
            </div>
            <div class="ql-agent-vs">vs</div>
            <div class="ql-agent-away">
              <span class="ql-agent-team-name">${escapeHtml(f.away_team || '')}</span>
              ${awayBadge}
            </div>
          </div>

          <!-- Predicción de goles -->
          <div class="ql-p15-prediction">
            <div class="ql-p15-team-block">
              <div class="ql-p15-team-lbl">Local</div>
              <div class="ql-p15-goal-badge" style="background:${GOAL_COLORS[hBucket]}22;border-color:${GOAL_COLORS[hBucket]}">
                ${GOAL_LABELS[hBucket]} <span>gol${hBucket !== 1 ? 'es' : ''}</span>
              </div>
              <div class="ql-p15-avg">media estimada: ${hAvg}</div>
              ${renderP15GoalBar(f.probs_home, hBucket)}
            </div>
            <div class="ql-p15-separator">–</div>
            <div class="ql-p15-team-block">
              <div class="ql-p15-team-lbl">Visitante</div>
              <div class="ql-p15-goal-badge" style="background:${GOAL_COLORS[aBucket]}22;border-color:${GOAL_COLORS[aBucket]}">
                ${GOAL_LABELS[aBucket]} <span>gol${aBucket !== 1 ? 'es' : ''}</span>
              </div>
              <div class="ql-p15-avg">media estimada: ${aAvg}</div>
              ${renderP15GoalBar(f.probs_away, aBucket)}
            </div>
          </div>

          <!-- Señales de goles -->
          ${signalRows ? `
            <div class="ql-p15-signals">
              <table class="ql-p15-signal-table">${signalRows}</table>
            </div>` : ''}

          <!-- Confianza + razones -->
          <div class="ql-agent-conf-wrap" style="grid-column:1/-1">
            <div class="ql-agent-conf-bar">
              <div class="ql-agent-conf-fill" style="width:${confW}%;background:${confCol}"></div>
            </div>
            <span class="ql-agent-conf-lbl" style="color:${confCol}">${conf}%</span>
          </div>
          <div class="ql-agent-reasons-wrap" style="grid-column:1/-1">
            ${reasonsTip}
          </div>
        </div>`;
    }

    // ── Fila normal P1-P14 ────────────────────────────────────────
    const pickClass   = qlClass(f.pick);
    const isDouble    = Array.isArray(f.double_sign) && f.double_sign.length === 2;
    const doubleLbl   = isDouble ? f.double_sign.map((s: number) => QL[s]).join('/') : '';
    const h2h = f.h2h_balance;
    const h2hHtml = h2h
      ? `<span class="ql-agent-h2h">${h2h.home_wins}-${h2h.draws}-${h2h.away_wins}</span>`
      : '';

    return `
      <div class="ql-agent-row ${isDouble ? 'is-double' : ''}">
        <div class="ql-agent-pos">P${f.position}</div>
        <div class="ql-agent-teams">
          <div class="ql-agent-home">
            <span class="ql-agent-team-name">${escapeHtml(f.home_team || '')}</span>
            ${homeBadge}
          </div>
          <div class="ql-agent-vs">vs</div>
          <div class="ql-agent-away">
            <span class="ql-agent-team-name">${escapeHtml(f.away_team || '')}</span>
            ${awayBadge}
          </div>
        </div>
        <div class="ql-agent-pick-wrap">
          <div class="ql-cell ${pickClass}" style="min-width:2.2rem;text-align:center;padding:.2rem .5rem">
            <strong>${qlLabel(f.pick)}</strong>
          </div>
          ${isDouble ? `<div class="ql-agent-double-badge" title="Signo doble sugerido">${escapeHtml(doubleLbl)}</div>` : ''}
          ${h2hHtml}
        </div>
        <div class="ql-agent-conf-wrap">
          <div class="ql-agent-conf-bar">
            <div class="ql-agent-conf-fill" style="width:${confW}%;background:${confCol}"></div>
          </div>
          <span class="ql-agent-conf-lbl" style="color:${confCol}">${conf}%</span>
        </div>
        <div class="ql-agent-reasons-wrap">
          ${reasonsTip}
        </div>
      </div>`;
  }).join('');

  // ── Predicción consenso del agente ───────────────────────────────
  const predicted = data.predicted_sign || [];
  const consensusStrip = predicted.slice(0, 14).map((s: number, i: number) =>
    `<div class="ql-cell ${qlClass(s)}" style="min-width:1.8rem;text-align:center;padding:.15rem .4rem;font-size:.82rem">
      <span style="font-size:.55rem;opacity:.6">P${i + 1}</span>
      <strong>${qlLabel(s)}</strong>
    </div>`
  ).join('');
  // P15: predicted_sign[14] es [home_goals, away_goals]
  const p15pred = predicted[14];
  const p15Html = Array.isArray(p15pred)
    ? `<div class="ql-cell p15 score" style="min-width:3rem;text-align:center;padding:.15rem .5rem;font-size:.82rem;border:1px solid #e3b341;border-radius:5px">
        <span style="font-size:.55rem;opacity:.6">P15</span>
        <strong style="color:#e3b341">${GOAL_LABELS[p15pred[0]]}-${GOAL_LABELS[p15pred[1]]}</strong>
      </div>`
    : '';

  container.innerHTML = `
    ${summaryHtml}
    <div class="ql-agent-consensus">
      <div class="ql-agent-consensus-lbl">Predicción consenso del agente:</div>
      <div class="ql-agent-strip">${consensusStrip}${p15Html}</div>
    </div>
    <div class="ql-agent-table">
      ${fixtureRows}
    </div>
    ${data.web_available ? '' : '<p class="ql-agent-no-web">ℹ️ Datos web no disponibles — predicción basada solo en historial BD. Configura FOOTBALL_DATA_API_KEY para enriquecer con clasificaciones actuales.</p>'}
  `;
}

// ── Agente IA — Loterias numéricas ────────────────────────────────
let lotAgentCache: Record<string, any> = {};

async function loadLotteryPatternAgent(lotteryCode: string) {
  const section   = el('lotAgentSection');
  const container = el('lotAgentContainer');
  if (!section || !container) return;

  section.style.display = 'block';
  const cacheKey = lotteryCode;
  if (lotAgentCache[cacheKey]) {
    renderLotteryAgentCard(lotAgentCache[cacheKey], container);
    return;
  }

  container.innerHTML =
    '<div class="loading-wrap"><div class="spinner"></div><span>Analizando patrones matemáticos…</span></div>';

  try {
    const data = await api(`/api/lottery/${lotteryCode}/agent?limit=300`);
    lotAgentCache[cacheKey] = data;
    renderLotteryAgentCard(data, container);
  } catch (e: any) {
    container.innerHTML =
      `<p class="ql-agent-error">Error al ejecutar el agente: ${escapeHtml(e.message || String(e))}</p>`;
  }
}

const btnRefreshLotAgent = el('btnRefreshLotAgent');
if (btnRefreshLotAgent) {
  btnRefreshLotAgent.addEventListener('click', () => {
    lotAgentCache = {};
    loadLotteryPatternAgent(currentLot);
  });
}

function renderLotteryAgentCard(data: any, container: HTMLElement) {
  const pred   = data.prediction || {};
  const pats   = data.patterns   || {};
  const nums   = (pred.numbers || []) as number[];
  const detail = (pred.numbers_detail || []) as any[];
  const extras = data.extras;
  const conf   = pred.confidence ?? 0;
  const confCol = conf >= 65 ? '#3fb950' : conf >= 45 ? '#e3b341' : '#f85149';

  // ── Bolas predichas ────────────────────────────────────────────
  const ballsHtml = nums.map(n => {
    const d = detail.find((x: any) => x.number === n) || {};
    const reasons = (d.reasons || []).join(', ') || '—';
    return `<div class="lot-agent-ball" title="${escapeHtml(reasons)}">${n}</div>`;
  }).join('');

  const extrasHtml = extras
    ? `<div class="lot-agent-extras-row">
        <span class="lot-agent-extras-lbl">${escapeHtml(extras.label || 'Extras')}</span>
        ${(extras.numbers || []).map((n: number) =>
          `<div class="lot-agent-ball extra">${n}</div>`).join('')}
      </div>`
    : '';

  // ── Suma ───────────────────────────────────────────────────────
  const sumPat = pats.sum_target || {};
  const sumVal = pred.sum ?? nums.reduce((a: number, b: number) => a + b, 0);
  const meanS  = sumPat.mean_sum;
  const stdS   = sumPat.std;
  const sumRangeHtml = meanS && stdS ? `
    <div class="lot-agent-sum-info">
      Suma: <strong>${sumVal}</strong>
      <span style="color:var(--text2)">· media histórica ${meanS} ± ${stdS}</span>
    </div>` : '';

  // ── Patrones ───────────────────────────────────────────────────
  const PATTERN_ICONS: Record<string, string> = {
    frequency:               '📊',
    hot_trend:               '🔥',
    gap_cycle:               '⏰',
    sum_target:              '📐',
    parity_fit:              '⚖️',
    range_fit:               '📏',
    terminal_digit:          '🔢',
    cooccurrence:            '🔗',
    special_series:          '✨',
    arithmetic_progressions: '➗',
    recurrence:              '🔁',
    decade_distribution:     '🗂️',
  };

  const patRows = Object.entries(pats).map(([key, pat]: [string, any]) => {
    const icon    = PATTERN_ICONS[key] || '•';
    const desc    = pat.description || key;
    const insight = pat.insight || '';
    const insightHtml = Array.isArray(insight)
      ? insight.map((s: string) => `<li>${escapeHtml(s)}</li>`).join('')
      : `<li>${escapeHtml(String(insight))}</li>`;
    return `
      <div class="lot-agent-pat">
        <div class="lot-agent-pat-head">
          <span class="lot-agent-pat-icon">${icon}</span>
          <span class="lot-agent-pat-name">${escapeHtml(desc)}</span>
        </div>
        <ul class="lot-agent-pat-detail">${insightHtml}</ul>
      </div>`;
  }).join('');

  // ── Detalle por número ─────────────────────────────────────────
  const numDetailRows = detail.map((d: any) => {
    const tags = (d.reasons || []).map((r: string) =>
      `<span class="lot-agent-tag">${escapeHtml(r)}</span>`).join('');
    return `<div class="lot-agent-num-row">
      <div class="lot-agent-ball sm">${d.number}</div>
      <div class="lot-agent-num-tags">${tags || '<span style="color:var(--text2);font-size:.65rem">sin señal fuerte</span>'}</div>
      <div class="lot-agent-num-score">${Math.round((d.score || 0) * 100)}%</div>
    </div>`;
  }).join('');

  container.innerHTML = `
    <div class="lot-agent-header-row">
      <div>
        <div class="lot-agent-title">${escapeHtml(data.lottery_name || data.lottery_code)}</div>
        <div class="lot-agent-subtitle">
          Basado en ${data.analyzed_draws} sorteos históricos
          · ${Object.keys(pats).length} patrones analizados
        </div>
      </div>
      <div class="lot-agent-conf-badge" style="border-color:${confCol};color:${confCol}">
        Convergencia ${conf}%
      </div>
    </div>

    <div class="lot-agent-prediction">
      <div class="lot-agent-pred-lbl">Predicción del agente</div>
      <div class="lot-agent-balls-row">${ballsHtml}</div>
      ${extrasHtml}
      ${sumRangeHtml}
    </div>

    <div class="lot-agent-num-detail">
      <div class="lot-agent-section-lbl">Razonamiento por número</div>
      ${numDetailRows}
    </div>

    <div class="lot-agent-patterns">
      <div class="lot-agent-section-lbl">Patrones detectados</div>
      ${patRows}
    </div>

    <button class="btn" style="margin-top:.8rem;font-size:.76rem;width:100%"
      id="btnUseLotAgent"
      data-numbers='${JSON.stringify(nums)}'
      data-extras='${JSON.stringify(extras?.numbers || [])}'>
      🎯 Usar predicción como Mi Apuesta
    </button>
  `;

  // Botón "usar apuesta"
  const useBtn = container.querySelector<HTMLElement>('#btnUseLotAgent');
  if (useBtn) {
    useBtn.addEventListener('click', () => {
      loadBetFromRec(
        JSON.parse(useBtn.dataset.numbers || '[]'),
        JSON.parse(useBtn.dataset.extras || '[]'),
      );
    });
  }
}

function renderRecs(data: any) {
  const bets  = data.bets || [];
  const meta  = LOTTERIES_META[currentLot];
  const total = data.total_draws;
  if (meta.isQuiniela) { renderQuinielaRecs(data); return; }

  const subtitle = el('recSubtitle');
  if (subtitle)
    subtitle.textContent = `${meta.name} · ${nextDrawDate(currentLot)} · Análisis de ${total} sorteos históricos`;

  const container = el('recContainer');
  if (!container) return;

  if (!bets.length) {
    container.innerHTML =
      '<p style="color:var(--text2);padding:.5rem">No hay suficientes datos. Sincroniza primero.</p>';
    return;
  }

  const paleta = ['var(--border)', 'rgba(88,166,255,.5)', 'var(--accent)', '#e3b341', '#f85149', '#3fb950', '#3fb950'];

  // Tarjeta consenso al inicio
  let html = buildConsensusCard(bets, meta, total);

  // Tarjetas individuales por estrategia
  html += '<div class="rec-grid">';
  for (const bet of bets) {
    const bCls  = BALL_CLS[bet.id] || 'main-b';
    const isTop = bet.rank === 1;
    const dist  = bet.distribution || {};

    let ballsHtml = (bet.number_stats || []).map((ns: any) => {
      const rising = ns.is_rising ? ' rising' : '';
      const cls    = ns.is_hot ? 'hot-b' : bCls;
      return `<div class="rec-ball ${cls}${rising}" title="${ns.frequency} ap · gap ${ns.gap} · ${ns.pct}%">${ns.number}</div>`;
    }).join('');
    if (bet.extra_numbers?.length) {
      ballsHtml += `<div style="width:100%;font-size:.65rem;color:var(--text2);margin:2px 0">Estrellas:</div>`;
      ballsHtml += (bet.extra_stats || []).map((es: any) =>
        `<div class="rec-ball star-b" title="${es.frequency} ap · ${es.pct}%">★${es.number}</div>`
      ).join('');
    }

    const maxDist = Math.max(...Object.values(dist as Record<string, number>), 1);
    let distHtml = '';
    for (let k = meta.mainCount; k >= 0; k--) {
      const cnt = (dist as any)[k] || 0;
      const pct = (cnt / total * 100).toFixed(1);
      const w   = (cnt / maxDist * 100).toFixed(0);
      const col = paleta[Math.min(k, paleta.length - 1)];
      distHtml += `
        <div class="rec-perf-row">
          <div class="rec-perf-lbl">${k} ac.</div>
          <div class="rec-perf-wrap"><div class="rec-perf-fill" style="width:${w}%;background:${col}"></div></div>
          <div class="rec-perf-cnt">${cnt} <span style="color:var(--text2);font-size:.6rem">${pct}%</span></div>
        </div>`;
    }

    const ratHtml = (bet.rationale || []).map((r: string) => `<li>${r}</li>`).join('');

    // Bloques visuales para estrategias 7-10
    let extraBlockHtml = '';

    // Estrategia 7 — Paridad
    if (bet.id === 7) {
      const ev  = (bet.even_count  as number) || 0;
      const od  = (bet.odd_count   as number) || 0;
      const te  = (bet.target_even as number) || 0;
      const to2 = (bet.target_odd  as number) || 0;
      const total7 = ev + od || 1;
      const evPct = Math.round(ev / total7 * 100);
      extraBlockHtml = `
      <div class="strat-extra-block">
        <div class="strat-extra-title">\u2696\ufe0f Paridad de la combinación</div>
        <div class="strat-split-row">
          <div class="strat-split-item" style="color:#7c6fcd">
            <div class="strat-split-num">${ev}</div>
            <div class="strat-split-lbl">pares</div>
          </div>
          <div class="strat-split-bar-wrap">
            <div class="strat-split-bar" style="width:${evPct}%;background:#7c6fcd"></div>
          </div>
          <div class="strat-split-item" style="color:#e3b341">
            <div class="strat-split-num">${od}</div>
            <div class="strat-split-lbl">impares</div>
          </div>
        </div>
        <div style="font-size:.6rem;color:var(--text2);margin-top:.3rem">
          Objetivo histórico: <strong>${te}</strong> pares / <strong>${to2}</strong> impares
        </div>
      </div>`;
    }

    // Estrategia 8 — Rango Bajo/Alto
    if (bet.id === 8) {
      const lc  = (bet.low_count   as number) || 0;
      const hc  = (bet.high_count  as number) || 0;
      const tl  = (bet.target_low  as number) || 0;
      const th  = (bet.target_high as number) || 0;
      const mid = (bet.mid_point   as number) || 0;
      const total8 = lc + hc || 1;
      const lcPct  = Math.round(lc / total8 * 100);
      extraBlockHtml = `
      <div class="strat-extra-block">
        <div class="strat-extra-title">\u1f4cf Distribución Bajo/Alto</div>
        <div class="strat-split-row">
          <div class="strat-split-item" style="color:#58a6ff">
            <div class="strat-split-num">${lc}</div>
            <div class="strat-split-lbl">bajos (1-${mid})</div>
          </div>
          <div class="strat-split-bar-wrap">
            <div class="strat-split-bar" style="width:${lcPct}%;background:linear-gradient(to right,#58a6ff,#7c6fcd)"></div>
          </div>
          <div class="strat-split-item" style="color:#f85149">
            <div class="strat-split-num">${hc}</div>
            <div class="strat-split-lbl">altos (${mid+1}-)</div>
          </div>
        </div>
        <div style="font-size:.6rem;color:var(--text2);margin-top:.3rem">
          Objetivo histórico: <strong>${tl}</strong> bajos / <strong>${th}</strong> altos
        </div>
      </div>`;
    }

    // Estrategia 9 — Decenas
    if (bet.id === 9) {
      const dc   = (bet.decades_covered as number) || 0;
      const tc   = (bet.target_coverage as number) || 0;
      const nums9 = (bet.numbers as number[]) || [];
      const dGroups: Record<number, number[]> = {};
      for (const n of nums9) {
        const d = Math.floor((n - 1) / 10);
        if (!dGroups[d]) dGroups[d] = [];
        dGroups[d].push(n);
      }
      const dCells = Object.entries(dGroups).map(([d, ns]) => {
        const start = +d * 10 + 1;
        const end   = start + 9;
        return `<div class="dec-cell"><div class="dec-range">${start}-${end}</div><div class="dec-nums">${(ns as number[]).join(' · ')}</div></div>`;
      }).join('');
      extraBlockHtml = `
      <div class="strat-extra-block">
        <div class="strat-extra-title">&#128209; Dispersión por decenas</div>
        <div class="dec-grid">${dCells}</div>
        <div style="font-size:.6rem;color:var(--text2);margin-top:.35rem">
          Cubre <strong style="color:#3fb950">${dc}</strong> decenas
          · objetivo histórico: <strong>${tc}</strong>
        </div>
      </div>`;
    }

    // Estrategia 10 — Agrupación Temporal
    if (bet.id === 10) {
      const bd  = (bet.band_dist        as Record<string,number>) || {};
      const tbd = (bet.target_band_dist as Record<string,number>) || {};
      const bLabels = ['0-4','5-14','15-29','30+'];
      const bColors = ['#3fb950','#e3b341','#7c6fcd','#f85149'];
      const bNames  = ['Reciente','Medio','Alejado','Dormido'];
      const bandRows = [0,1,2,3].map(b => {
        const got    = bd[String(b)] || 0;
        const target = tbd[String(b)] || 0;
        const ok     = got === target;
        const dots = Array.from({length: Math.max(got,0)}, () =>
          `<div class="band-dot" style="background:${bColors[b]}"></div>`).join('');
        return `<div class="band-row"><div class="band-lbl" style="color:${bColors[b]}">${bNames[b]} <span class="band-range">${bLabels[b]}</span></div><div class="band-dots">${dots}</div><div class="band-count" style="color:${ok?'#3fb950':'#e3b341'}">${got}/${target}</div></div>`;
      }).join('');
      extraBlockHtml = `
      <div class="strat-extra-block">
        <div class="strat-extra-title">&#128197; Bandas de recencia</div>
        <div class="band-grid">${bandRows}</div>
      </div>`;
    }

    // Bloque especial para la Estrategia 6 (Suma Equilibrada)
    let sumBlockHtml = '';
    if (bet.id === 6 && bet.sum_target != null) {
      const target   = bet.sum_target as number;
      const achieved = bet.sum_achieved as number;
      const stdS     = bet.sum_std as number;
      const p25      = bet.sum_p25 as number;
      const p75      = bet.sum_p75 as number;
      const rangeMin = Math.max(0, target - 2 * stdS);
      const rangeMax = target + 2 * stdS;
      const span     = rangeMax - rangeMin || 1;
      const markerPct = Math.min(100, Math.max(0, ((achieved - rangeMin) / span) * 100));
      const targetPct = Math.min(100, Math.max(0, ((target   - rangeMin) / span) * 100));
      const p25pct    = Math.min(100, Math.max(0, ((p25      - rangeMin) / span) * 100));
      const p75pct    = Math.min(100, Math.max(0, ((p75      - rangeMin) / span) * 100));
      const deviation = Math.abs(achieved - target).toFixed(1);
      const devColor  = +deviation <= stdS * 0.5 ? '#3fb950' : +deviation <= stdS ? '#e3b341' : '#f85149';

      sumBlockHtml = `
      <div class="sum-block">
        <div class="sum-block-title">&#128208; Análisis por suma</div>
        <div class="sum-values">
          <div class="sum-val-item">
            <div class="sum-val-num" style="color:var(--accent)">${target.toFixed(1)}</div>
            <div class="sum-val-lbl">media histórica</div>
          </div>
          <div class="sum-val-item">
            <div class="sum-val-num" style="color:${devColor}">${achieved}</div>
            <div class="sum-val-lbl">suma obtenida</div>
          </div>
          <div class="sum-val-item">
            <div class="sum-val-num" style="color:var(--text2)">±${stdS.toFixed(1)}</div>
            <div class="sum-val-lbl">desv. típica</div>
          </div>
        </div>
        <div class="sum-range-bar">
          <div class="sum-iqr" style="left:${p25pct}%;width:${p75pct - p25pct}%"
               title="Rango intercuartil: ${p25}–${p75}"></div>
          <div class="sum-mean-line" style="left:${targetPct}%"
               title="Media: ${target.toFixed(1)}"></div>
          <div class="sum-marker" style="left:${markerPct}%"
               title="Suma obtenida: ${achieved}"></div>
        </div>
        <div class="sum-range-labels">
          <span>${Math.round(rangeMin)}</span>
          <span style="color:var(--text2);font-size:.6rem">±2σ</span>
          <span>${Math.round(rangeMax)}</span>
        </div>
        <div style="font-size:.62rem;color:var(--text2);margin-top:.3rem">
          Desviación: <strong style="color:${devColor}">${deviation}</strong> puntos
          · Rango IQ: ${p25}–${p75}
        </div>
      </div>`;
    }

    html += `
    <div class="rec-card ${isTop ? 'rank1' : ''}${bet.id === 6 ? ' rec-card-sum' : ''}${[7,8,9,10].includes(bet.id) ? ' rec-card-new' : ''}">
      <div class="rec-rank ${isTop ? 'best' : ''}">${isTop ? '⭐ Mejor' : `#${bet.rank}`}</div>
      <div class="rec-icon">${bet.icon}</div>
      <div class="rec-strategy">${bet.strategy}</div>
      <div class="rec-desc">${bet.description}</div>
      <div class="rec-balls">${ballsHtml}</div>
      ${extraBlockHtml}${sumBlockHtml}
      <div class="rec-stats">
        <div class="rec-stat">
          <div class="rec-stat-val" style="color:#3fb950">${bet.pct_3plus}%</div>
          <div class="rec-stat-lbl">sorteos con ≥3 ac.</div>
        </div>
        <div class="rec-stat">
          <div class="rec-stat-val" style="color:var(--accent)">${bet.expected_matches}</div>
          <div class="rec-stat-lbl">aciertos esperados</div>
        </div>
      </div>
      <hr class="rec-divider">
      <div class="rec-perf-bar">${distHtml}</div>
      <div class="rec-rationale">
        <div class="rec-rationale-title">Metodología</div>
        <ul>${ratHtml}</ul>
      </div>
      <button class="btn rec-use-btn" style="width:100%;margin-top:.8rem;font-size:.78rem"
        data-numbers='${JSON.stringify(bet.numbers)}'
        data-extras='${JSON.stringify(bet.extra_numbers || [])}'>
        🎯 Usar como Mi Apuesta
      </button>
    </div>`;
  }
  html += '</div>';
  container.innerHTML = html;

  // Wire todos los botones "Usar como Mi Apuesta"
  container.querySelectorAll<HTMLElement>('.rec-use-btn, .cons-use-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      loadBetFromRec(JSON.parse(btn.dataset.numbers || '[]'), JSON.parse(btn.dataset.extras || '[]'));
    });
  });

  // Lanzar agente IA de patrones matemáticos
  loadLotteryPatternAgent(currentLot);
}

function loadBetFromRec(numbers: number[], extras: number[]) {
  const tab = document.querySelector<HTMLElement>('.atab[data-panel="bet"]');
  if (tab) selectPanel('bet', tab);
  if (LOTTERIES_META[currentLot].isQuiniela) {
    betSelected = emptyQuinielaBet();
    document.querySelectorAll('.ql-pick').forEach(b => b.classList.remove('selected'));
    const q = qlNormalize(numbers);
    q.signs.forEach((n, i) => {
      betSelected[i] = n;
      document.querySelector<HTMLElement>(`.ql-pick[data-pos="${i + 1}"][data-value="${n}"]`)
        ?.classList.add('selected');
    });
    betSelected[14] = q.p15[0];
    betSelected[15] = q.p15[1];
    document.querySelector<HTMLElement>(`.ql-goal-pick[data-side="home"][data-value="${q.p15[0]}"]`)?.classList.add('selected');
    document.querySelector<HTMLElement>(`.ql-goal-pick[data-side="away"][data-value="${q.p15[1]}"]`)?.classList.add('selected');
    updateSelectedDisplay();
    const br = el('betResults');
    if (br) br.style.display = 'none';
    window.scrollTo({ top: 0, behavior: 'smooth' });
    return;
  }
  betSelected = []; betExtras = [];
  document.querySelectorAll('.bball').forEach(b => b.classList.remove('selected', 'star'));
  for (const n of numbers) {
    const e = el('b' + n);
    if (e) { betSelected.push(n); e.classList.add('selected'); }
  }
  for (const n of extras) {
    const e = el('s' + n);
    if (e) { betExtras.push(n); e.classList.add('selected', 'star'); }
  }
  updateSelectedDisplay();
  const br = el('betResults');
  if (br) br.style.display = 'none';
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

// ── Mi Apuesta ─────────────────────────────────────────────────────
function buildBetForm() {
  const meta = LOTTERIES_META[currentLot];
  const formEl = el('betFormInner');
  if (!formEl) return;
  betSelected = []; betExtras = [];
  if (meta.isQuiniela) {
    betSelected = emptyQuinielaBet();
    const rows = renderQuinielaPickerRows(false);
    formEl.innerHTML = `
      <div class="bet-subtitle">Selecciona P1-P14 con <strong>1/X/2</strong> y el <strong>Pleno al 15</strong> como goles local-visitante</div>
      <div class="ql-picker-grid">${rows}</div>
      <div class="bet-counter">Seleccionados: <span id="selCount">0</span> / ${meta.mainCount}</div>
      <div class="selected-display" id="selectedDisplay"></div>`;
    formEl.querySelectorAll<HTMLElement>('.ql-pick[data-pos]').forEach(btn => {
      btn.addEventListener('click', () => toggleQuinielaPick(Number(btn.dataset.pos), Number(btn.dataset.value)));
    });
    formEl.querySelectorAll<HTMLElement>('.ql-goal-pick').forEach(btn => {
      btn.addEventListener('click', () => toggleQuinielaGoal(btn.dataset.side || '', Number(btn.dataset.value)));
    });
    updateSelectedDisplay();
    return;
  }

  let html = `<div class="bet-subtitle">Selecciona <strong>${meta.mainCount} números</strong> principales (1–${meta.maxMain})</div>`;
  html += `<div class="ball-grid" id="ballGrid">`;
  for (let n = 1; n <= meta.maxMain; n++)
    html += `<div class="bball" id="b${n}" data-ball="${n}">${n}</div>`;
  html += `</div>`;

  if (meta.hasExtra) {
    html += `<div class="bet-subtitle" style="margin-top:.5rem">Selecciona <strong>2 estrellas</strong> (1–${meta.maxExtra})</div>`;
    html += `<div class="ball-grid" id="starGrid">`;
    for (let n = 1; n <= (meta.maxExtra || 12); n++)
      html += `<div class="bball" id="s${n}" data-star="${n}">★${n}</div>`;
    html += `</div>`;
  }

  html += `<div class="bet-counter">Seleccionados: <span id="selCount">0</span> / ${meta.mainCount}`;
  if (meta.hasExtra) html += ` &nbsp;|&nbsp; Estrellas: <span id="selStarCount">0</span> / 2`;
  html += `</div><div class="selected-display" id="selectedDisplay"></div>`;
  formEl.innerHTML = html;

  el('ballGrid')?.addEventListener('click', (e) => {
    const target = (e.target as HTMLElement).closest<HTMLElement>('.bball');
    if (target?.dataset.ball) toggleBall(+target.dataset.ball);
  });
  el('starGrid')?.addEventListener('click', (e) => {
    const target = (e.target as HTMLElement).closest<HTMLElement>('.bball');
    if (target?.dataset.star) toggleStar(+target.dataset.star);
  });
}

function toggleQuinielaPick(pos: number, value: number) {
  const idx = pos - 1;
  if (idx < 0 || idx >= QL_SIGN_COUNT) return;
  betSelected[idx] = value;
  document.querySelectorAll<HTMLElement>(`.ql-pick[data-pos="${pos}"]`)
    .forEach(btn => btn.classList.remove('selected'));
  document.querySelector<HTMLElement>(`.ql-pick[data-pos="${pos}"][data-value="${value}"]`)
    ?.classList.add('selected');
  updateSelectedDisplay();
}

function toggleQuinielaGoal(side: string, value: number) {
  const idx = side === 'home' ? 14 : side === 'away' ? 15 : -1;
  if (idx < 0 || value < 0 || value > 3) return;
  betSelected[idx] = value;
  document.querySelectorAll<HTMLElement>(`.ql-goal-pick[data-side="${side}"]`)
    .forEach(btn => btn.classList.remove('selected'));
  document.querySelector<HTMLElement>(`.ql-goal-pick[data-side="${side}"][data-value="${value}"]`)
    ?.classList.add('selected');
  updateSelectedDisplay();
}

function toggleBall(n: number) {
  const meta   = LOTTERIES_META[currentLot];
  const ballEl = el('b' + n);
  const idx    = betSelected.indexOf(n);
  if (idx >= 0) {
    betSelected.splice(idx, 1);
    ballEl?.classList.remove('selected');
  } else {
    if (betSelected.length >= meta.mainCount) {
      const old = betSelected.shift()!;
      el('b' + old)?.classList.remove('selected');
    }
    betSelected.push(n);
    ballEl?.classList.add('selected');
  }
  updateSelectedDisplay();
}

function toggleStar(n: number) {
  const starEl = el('s' + n);
  const idx    = betExtras.indexOf(n);
  if (idx >= 0) {
    betExtras.splice(idx, 1);
    starEl?.classList.remove('selected', 'star');
  } else {
    if (betExtras.length >= 2) {
      const old = betExtras.shift()!;
      el('s' + old)?.classList.remove('selected', 'star');
    }
    betExtras.push(n);
    starEl?.classList.add('selected', 'star');
  }
  updateSelectedDisplay();
}

function updateSelectedDisplay() {
  const meta   = LOTTERIES_META[currentLot];
  const scEl   = el('selCount');
  const sscEl  = el('selStarCount');
  const disp   = el('selectedDisplay');
  if (meta.isQuiniela) {
    const count = betSelected.slice(0, QL_SIGN_COUNT).filter(Boolean).length
      + (betSelected[14] >= 0 && betSelected[15] >= 0 ? 1 : 0);
    if (scEl) scEl.textContent = String(count);
    if (!disp) return;
    disp.innerHTML = count
      ? qlStrip(betSelected.map(n => n || 0))
      : `<span style="color:var(--text2);font-size:.78rem">Selecciona P1-P14 y el marcador P15</span>`;
    return;
  }
  if (scEl)  scEl.textContent  = String(betSelected.length);
  if (meta.hasExtra && sscEl) sscEl.textContent = String(betExtras.length);
  if (!disp) return;

  let html = [...betSelected].sort((a, b) => a - b).map(n =>
    `<div class="sel-ball main-ball" data-remove-ball="${n}">${n}<span class="remove">✕</span></div>`
  ).join('');
  if (betExtras.length) {
    html += [...betExtras].sort((a, b) => a - b).map(n =>
      `<div class="sel-ball star-ball" data-remove-star="${n}">★${n}<span class="remove">✕</span></div>`
    ).join('');
  }
  disp.innerHTML = html || `<span style="color:var(--text2);font-size:.78rem">Haz clic en los números para seleccionarlos</span>`;

  disp.querySelectorAll<HTMLElement>('[data-remove-ball]').forEach(e =>
    e.addEventListener('click', () => toggleBall(+e.dataset.removeBall!)));
  disp.querySelectorAll<HTMLElement>('[data-remove-star]').forEach(e =>
    e.addEventListener('click', () => toggleStar(+e.dataset.removeStar!)));
}

function clearBet() {
  if (LOTTERIES_META[currentLot].isQuiniela) {
    betSelected = emptyQuinielaBet();
    document.querySelectorAll('.ql-pick').forEach(b => b.classList.remove('selected'));
    updateSelectedDisplay();
    const br = el('betResults');
    if (br) br.style.display = 'none';
    return;
  }
  betSelected = []; betExtras = [];
  document.querySelectorAll('.bball').forEach(b => b.classList.remove('selected', 'star'));
  updateSelectedDisplay();
  const br = el('betResults');
  if (br) br.style.display = 'none';
}

async function analyzeBet() {
  if (!isAuthenticated()) { login(); return; }
  const meta = LOTTERIES_META[currentLot];
  if (meta.isQuiniela && !isCompleteQuinielaBet(betSelected)) {
    alert('Selecciona P1-P14 y el marcador del Pleno al 15'); return;
  }
  if (!meta.isQuiniela && betSelected.length < meta.mainCount) {
    alert(`Selecciona ${meta.mainCount} números principales`); return;
  }
  if (meta.hasExtra && betExtras.length < 2) {
    alert('Selecciona 2 estrellas'); return;
  }
  const btn = el<HTMLButtonElement>('btnAnalyze');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Analizando…'; }
  try {
    const r = await apiPost(`/api/analysis/${currentLot}/bet`, {
      numbers:       betSelected,
      extra_numbers: betExtras.length ? betExtras : null,
    });
    renderBetResults(r);
    const br = el('betResults');
    if (br) { br.style.display = 'block'; br.scrollIntoView({ behavior: 'smooth' }); }
  } catch (e: any) {
    alert('Error al analizar: ' + e.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔍 Analizar apuesta'; }
  }
}

// ── Render resultados de apuesta ───────────────────────────────────
function renderBetResults(r: any) {
  if (r?.is_quiniela || LOTTERIES_META[currentLot].isQuiniela) {
    renderQuinielaBetResults(r);
    return;
  }
  renderBetNumbers(r);
  renderLastDraw(r);
  renderDistribution(r);
  renderBestMatch(r);
  renderSuggested(r);
  renderRecent(r);
}

function renderBetNumbers(r: any) {
  const ns = r.number_stats || [];
  const es = r.extra_stats  || [];
  const badge = (s: any, isStar: boolean) => {
    const cls = s.is_hot ? 'bnhot' : s.is_warm ? 'bnwarm' : s.is_cold ? 'bncold' : 'bnvcold';
    const lbl = s.is_hot ? '🔥 Caliente' : s.is_warm ? '🌤 Templado' : s.is_cold ? '❄️ Frío' : '🧊 Muy frío';
    const num = isStar ? `★${s.number}` : s.number;
    return `<div class="bet-nb ${cls}">
      <div class="nb-num">${num}</div>
      <div class="nb-info">
        <span style="font-weight:600">${lbl}</span>
        <span style="color:var(--text2)">${s.frequency}× · top ${s.rank}</span>
      </div>
    </div>`;
  };
  const brN = el('brNumbers');
  const brE = el('brExtras');
  if (brN) brN.innerHTML = `<div class="bn-wrap">${ns.map((s: any) => badge(s, false)).join('')}</div>`;
  if (brE) brE.innerHTML = es.length
    ? `<div style="font-size:.72rem;color:var(--text2);margin:.5rem 0 .2rem">Estrellas:</div><div class="bn-wrap">${es.map((s: any) => badge(s, true)).join('')}</div>`
    : '';
}

function renderQuinielaBetResults(r: any) {
  const ns = r.position_stats || r.number_stats || [];
  const brN = el('brNumbers');
  const brE = el('brExtras');
  if (brN) {
    brN.innerHTML = `<div class="ql-pos-detail-grid">${ns.map((s: any) => `
      <div class="ql-pos-detail ${s.rank === 1 ? 'top' : s.rank === 2 ? 'mid' : 'low'}">
        ${s.is_p15 ? qlP15Cell(s.number || [], s.position) : qlCell(s.number, s.position)}
        <div>
          <strong>${s.pct}%</strong>
          <span>top ${s.rank} - favorito ${s.top_label} (${s.top_pct}%)</span>
        </div>
      </div>`).join('')}</div>`;
  }
  if (brE) brE.innerHTML = '';
  renderQuinielaMatchBlock('brLastDraw', r.last_draw_match, 'Ultimo sorteo');
  renderQuinielaDistribution(r);
  renderQuinielaMatchBlock('brBestMatch', r.best_match, 'Mejor coincidencia');
  renderQuinielaSuggested(r);
  renderQuinielaRecent(r);
}

function renderQuinielaMatchBlock(targetId: string, match: any, label: string) {
  const target = el(targetId);
  if (!target) return;
  if (!match) { target.innerHTML = '<p style="color:var(--text2)">Sin datos</p>'; return; }
  const hitSet = new Set<number>(match.matched_positions || []);
  target.innerHTML = `
    <div style="font-size:.75rem;color:var(--text2);margin-bottom:.4rem">
      ${match.date} - <strong style="color:var(--accent)">${match.matched_count ?? match.hits ?? 0}/${QL_TOTAL_POS} aciertos</strong>
    </div>
    ${qlStrip(match.numbers || [], hitSet)}
    <div style="font-size:.65rem;color:var(--text2);margin-top:.35rem">${label}</div>`;
}

function renderQuinielaDistribution(r: any) {
  const dist = r.distribution || {};
  const idist = r.improved_distribution || {};
  const total = Object.values(dist as Record<string, number>).reduce((a, b) => a + b, 0) || 1;
  let html = '';
  for (let k = QL_TOTAL_POS; k >= 0; k--) {
    const v = (dist as any)[k] || 0;
    const vi = (idist as any)[k] || 0;
    const pct = (v / total * 100).toFixed(1);
    const pcti = (vi / total * 100).toFixed(1);
    html += `<div class="dist-row">
      <span class="dist-label">${k} ac.</span>
      <div class="dist-bar-wrap">
        <div class="dist-bar" style="width:${pct}%;background:var(--accent);opacity:.7"></div>
        <div class="dist-bar" style="width:${pcti}%;background:#3fb950;opacity:.55;margin-top:2px"></div>
      </div>
      <span class="dist-val">${v}</span>
    </div>`;
  }
  const elD = el('brDistribution');
  if (elD) elD.innerHTML = html;
}

function renderQuinielaSuggested(r: any) {
  const sg = r.suggested_bet;
  const elSG = el('brSuggested');
  if (!elSG) return;
  if (!sg) { elSG.style.display = 'none'; return; }
  elSG.style.display = '';
  const changes = sg.improvements || [];
  const impEl = el('brImprovements');
  if (impEl) impEl.innerHTML = changes.length
    ? changes.slice(0, QL_TOTAL_POS).map((c: any) =>
        `<div class="improve-row">P${c.position}: <strong>${c.remove_label}</strong> (${c.remove_pct}%) -> <strong style="color:#3fb950">${c.add_label}</strong> (${c.add_pct}%)</div>`
      ).join('')
    : '<div style="color:var(--text2);font-size:.8rem">Tu quiniela coincide con la opcion historica principal</div>';
  const nbEl = el('brNewBet');
  if (nbEl) nbEl.innerHTML = qlStrip(sg.numbers || []);
}

function renderQuinielaRecent(r: any) {
  const matches = r.recent_matches || [];
  const elR = el('brRecent');
  if (!elR) return;
  if (!matches.length) {
    elR.innerHTML = '<p style="color:var(--text2);font-size:.8rem">No se encontraron jornadas con 8 o mas aciertos</p>';
    return;
  }
  let html = `<table style="width:100%;border-collapse:collapse;font-size:.78rem">
    <tr style="color:var(--text2);border-bottom:1px solid var(--border)">
      <th style="text-align:left;padding:.3rem .5rem">Fecha</th>
      <th style="text-align:left;padding:.3rem .5rem">Resultado</th>
      <th style="padding:.3rem .5rem">Aciertos</th>
    </tr>`;
  for (const m of matches.slice(0, 30)) {
    const hitSet = new Set<number>(m.matched_positions || []);
    html += `<tr style="border-bottom:1px solid var(--border)">
      <td style="padding:.3rem .5rem;white-space:nowrap;color:var(--text2)">${m.date}</td>
      <td style="padding:.3rem .5rem">${qlStrip(m.numbers || [], hitSet)}</td>
      <td style="text-align:center;padding:.3rem .5rem;font-weight:600;color:var(--accent)">${m.hits ?? m.matched_count}/${QL_TOTAL_POS}</td>
    </tr>`;
  }
  html += '</table>';
  elR.innerHTML = html;
}

function renderLastDraw(r: any) {
  const ld  = r.last_draw_match;
  const elL = el('brLastDraw');
  if (!elL) return;
  if (!ld)  { elL.innerHTML = '<p style="color:var(--text2)">Sin datos</p>'; return; }
  const hitSet   = new Set<number>(ld.matched       || []);
  const hitExSet = new Set<number>(ld.extra_matched || []);
  const hits     = ld.matched_count ?? ld.hits ?? 0;
  let html = `<div style="font-size:.75rem;color:var(--text2);margin-bottom:.4rem">${ld.date} — <strong style="color:var(--accent)">${hits} acierto(s)</strong></div>`;
  html += `<div class="match-draw">${(ld.numbers || []).map((n: number) =>
    `<div class="mn ${hitSet.has(n) ? 'hit' : 'miss'}">${n}</div>`).join('')}</div>`;
  if (ld.extra_numbers?.length) {
    html += '<div style="font-size:.65rem;color:var(--text2);margin:.3rem 0">Estrellas:</div>';
    html += `<div class="match-draw">${ld.extra_numbers.map((n: number) =>
      `<div class="mn ${hitExSet.has(n) ? 'hit-star' : 'miss'}">★${n}</div>`).join('')}</div>`;
  }
  elL.innerHTML = html;
}

function renderDistribution(r: any) {
  const dist  = r.distribution          || {};
  const idist = r.improved_distribution || {};
  const meta  = LOTTERIES_META[currentLot];
  const total = Object.values(dist as Record<string, number>).reduce((a, b) => a + b, 0) || 1;
  let html = '';
  for (let k = meta.mainCount; k >= 0; k--) {
    const v   = (dist as any)[k]  || 0;
    const vi  = (idist as any)[k] || 0;
    const pct  = (v  / total * 100).toFixed(1);
    const pcti = (vi / total * 100).toFixed(1);
    html += `<div class="dist-row">
      <span class="dist-label">${k} aciertos</span>
      <div class="dist-bar-wrap">
        <div class="dist-bar" style="width:${pct}%;background:var(--accent);opacity:.7" title="Original: ${v} (${pct}%)"></div>
        <div class="dist-bar" style="width:${pcti}%;background:#3fb950;opacity:.55;margin-top:2px" title="Mejorada: ${vi} (${pcti}%)"></div>
      </div>
      <span class="dist-val">${v} <span style="color:#3fb950;font-size:.65rem">${vi > v ? '▲' + vi : ''}</span></span>
    </div>`;
  }
  const elD = el('brDistribution');
  if (elD) elD.innerHTML = html;
}

function renderBestMatch(r: any) {
  const bm   = r.best_match;
  const elBM = el('brBestMatch');
  if (!elBM) return;
  if (!bm)   { elBM.innerHTML = '<p style="color:var(--text2)">Sin coincidencias</p>'; return; }
  const bmHitSet   = new Set<number>(bm.matched       || []);
  const bmExHitSet = new Set<number>(bm.extra_matched || []);
  const bmHits     = bm.matched_count ?? bm.hits ?? 0;
  let html = `<div style="font-size:.75rem;color:var(--text2);margin-bottom:.4rem">${bm.date} — <strong style="color:var(--accent)">${bmHits} aciertos</strong></div>`;
  html += `<div class="match-draw">${(bm.numbers || []).map((n: number) =>
    `<div class="mn ${bmHitSet.has(n) ? 'hit' : 'miss'}">${n}</div>`).join('')}</div>`;
  if (bm.extra_numbers?.length) {
    html += '<div style="font-size:.65rem;color:var(--text2);margin:.3rem 0">Estrellas:</div>';
    html += `<div class="match-draw">${bm.extra_numbers.map((n: number) =>
      `<div class="mn ${bmExHitSet.has(n) ? 'hit-star' : 'miss'}">★${n}</div>`).join('')}</div>`;
  }
  elBM.innerHTML = html;
}

function renderSuggested(r: any) {
  const sg   = r.suggested_bet;
  const elSG = el('brSuggested');
  if (!elSG) return;
  if (!sg)   { elSG.style.display = 'none'; return; }
  elSG.style.display = '';
  const changes = sg.changes || [];
  const impEl = el('brImprovements');
  if (impEl) impEl.innerHTML = changes.length
    ? changes.map((c: any) =>
        `<div class="improve-row">Cambia <strong>${c.remove}</strong> (gap ${c.remove_gap}) → <strong style="color:#3fb950">${c.add}</strong> (${c.add_freq}× · gap ${c.add_gap})</div>`
      ).join('')
    : '<div style="color:var(--text2);font-size:.8rem">Tu apuesta ya está bastante optimizada</div>';
  const ballHtml =
    (sg.numbers || []).map((n: number) =>
      `<div class="sel-ball main-ball" style="background:rgba(63,185,80,.25);border-color:#3fb950">${n}</div>`
    ).join('') +
    (sg.extra_numbers || []).map((n: number) =>
      `<div class="sel-ball star-ball" style="background:rgba(227,179,65,.25);border-color:#e3b341">★${n}</div>`
    ).join('');
  const nbEl = el('brNewBet');
  if (nbEl) nbEl.innerHTML = `<div style="display:flex;flex-wrap:wrap;gap:.4rem;align-items:center">${ballHtml}</div>`;
}

function renderRecent(r: any) {
  const matches = r.recent_matches || [];
  const elR     = el('brRecent');
  if (!elR) return;
  if (!matches.length) {
    elR.innerHTML = '<p style="color:var(--text2);font-size:.8rem">No se encontraron coincidencias de ≥2 aciertos</p>';
    return;
  }
  const mySet = new Set<number>(betSelected);
  let html = `<table style="width:100%;border-collapse:collapse;font-size:.78rem">
    <tr style="color:var(--text2);border-bottom:1px solid var(--border)">
      <th style="text-align:left;padding:.3rem .5rem">Fecha</th>
      <th style="text-align:left;padding:.3rem .5rem">Números</th>
      <th style="padding:.3rem .5rem">Aciertos</th>
    </tr>`;
  for (const m of matches.slice(0, 30)) {
    const nums = (m.numbers || []).map((n: number) =>
      `<span style="display:inline-block;width:1.6rem;height:1.6rem;line-height:1.6rem;text-align:center;border-radius:50%;font-size:.7rem;margin:1px;background:${mySet.has(n) ? 'var(--accent)' : 'var(--bg3)'};color:${mySet.has(n) ? '#fff' : 'var(--text2)'}">${n}</span>`
    ).join('');
    html += `<tr style="border-bottom:1px solid var(--border)">
      <td style="padding:.3rem .5rem;white-space:nowrap;color:var(--text2)">${m.date}</td>
      <td style="padding:.3rem .5rem">${nums}</td>
      <td style="text-align:center;padding:.3rem .5rem;font-weight:600;color:var(--accent)">${m.hits}</td>
    </tr>`;
  }
  html += '</table>';
  elR.innerHTML = html;
}

// ── Equipos de Quiniela ───────────────────────────────────────────
function renderTeamsShell() {
  const panel = el('panel-teams');
  if (!panel) return;
  panel.innerHTML = `
    <div class="teams-section">
      <div class="teams-header">
        <div>
          <div class="teams-title">Equipos de la jornada</div>
          <div class="teams-subtitle">Informa P1-P15 y, si lo conoces, el marcador para alimentar el goal average.</div>
        </div>
        <div class="teams-datebar">
          <input type="date" id="teamsDate" />
          <button class="btn" id="btnTeamsLoad">Cargar</button>
          <button class="btn primary" id="btnTeamsSave">Guardar equipos</button>
        </div>
      </div>
      <div id="teamsStatus" class="teams-status"></div>
      <div id="teamsForm" class="teams-fixtures"></div>
    </div>

    <div class="teams-section">
      <div class="teams-header">
        <div>
          <div class="teams-title">Analisis historico por equipo</div>
          <div class="teams-subtitle">Cruza los equipos informados con resultados reales de Quiniela.</div>
        </div>
        <div class="teams-datebar">
          <select id="teamSelect"></select>
          <button class="btn" id="btnTeamsAnalyze">Actualizar analisis</button>
        </div>
      </div>
      <div id="teamsSummary"></div>
      <div id="teamDetail"></div>
    </div>`;
}

function ensureTeamsShell() {
  if (!el('teamsForm')) renderTeamsShell();
}

function setTeamsStatus(message: string, cls = '') {
  const status = el('teamsStatus');
  if (status) {
    status.textContent = message;
    status.className = `teams-status ${cls}`;
  }
}

function escapeHtml(value: string): string {
  return String(value || '')
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function renderTeamsForm(matches: any[] = []) {
  const byPos = new Map<number, any>();
  matches.forEach(m => byPos.set(Number(m.position), m));
  const form = el('teamsForm');
  if (!form) return;
  form.innerHTML = Array.from({ length: QL_TOTAL_POS }, (_, i) => {
    const pos = i + 1;
    const row = byPos.get(pos) || {};
    return `
      <div class="team-fixture-row" data-pos="${pos}">
        <div class="team-pos">P${pos}${pos === QL_TOTAL_POS ? '<span>Pleno</span>' : ''}</div>
        <input class="team-input team-home" placeholder="Equipo local" value="${escapeHtml(row.home_team || '')}">
        <div class="team-vs">vs</div>
        <input class="team-input team-away" placeholder="Equipo visitante" value="${escapeHtml(row.away_team || '')}">
        <div class="team-score-inputs">
          <input class="team-goals team-home-goals" type="number" min="0" placeholder="G.L" value="${row.home_goals ?? ''}">
          <span>-</span>
          <input class="team-goals team-away-goals" type="number" min="0" placeholder="G.V" value="${row.away_goals ?? ''}">
        </div>
      </div>`;
  }).join('');
}

function wireTeamsPanel() {
  const loadBtn = el<HTMLButtonElement>('btnTeamsLoad');
  const saveBtn = el<HTMLButtonElement>('btnTeamsSave');
  const analyzeBtn = el<HTMLButtonElement>('btnTeamsAnalyze');
  const select = el<HTMLSelectElement>('teamSelect');
  if (loadBtn) loadBtn.onclick = () => { loadQuinielaTeamsForDate(); };
  if (saveBtn) saveBtn.onclick = () => { saveQuinielaTeamsForDate(); };
  if (analyzeBtn) analyzeBtn.onclick = () => { loadQuinielaTeamAnalysis(); };
  if (select) select.onchange = () => { loadQuinielaTeamAnalysis(); };
}

async function initTeamsPanel() {
  if (currentLot !== 'quiniela') {
    const panel = el('panel-teams');
    if (panel) panel.innerHTML = '<p style="color:var(--text2);padding:.8rem">Este panel solo esta disponible para La Quiniela.</p>';
    return;
  }
  ensureTeamsShell();
  wireTeamsPanel();
  const dateInput = el<HTMLInputElement>('teamsDate');
  if (dateInput && !dateInput.value) dateInput.value = predDate || todayISO();
  await loadQuinielaTeamsForDate();
  await loadQuinielaTeamAnalysis();
}

async function loadQuinielaTeamsForDate() {
  ensureTeamsShell();
  const date = el<HTMLInputElement>('teamsDate')?.value || todayISO();
  if (!date) return;
  setTeamsStatus('Cargando equipos...', 'inf');
  try {
    const r = await api(`/api/quiniela/matches/${date}`);
    renderTeamsForm(r.matches || []);
    setTeamsStatus((r.matches || []).length ? `Equipos cargados para ${date}` : `Sin equipos guardados para ${date}`, 'ok');
  } catch (e: any) {
    renderTeamsForm([]);
    setTeamsStatus('No se pudieron cargar equipos: ' + e.message, 'err');
  }
}

async function saveQuinielaTeamsForDate() {
  const date = el<HTMLInputElement>('teamsDate')?.value || '';
  if (!date) { alert('Selecciona una fecha'); return; }
  const matches = [...document.querySelectorAll<HTMLElement>('.team-fixture-row')].map(row => ({
    position: Number(row.dataset.pos),
    home_team: row.querySelector<HTMLInputElement>('.team-home')?.value.trim() || '',
    away_team: row.querySelector<HTMLInputElement>('.team-away')?.value.trim() || '',
    home_goals: parseOptionalInt(row.querySelector<HTMLInputElement>('.team-home-goals')?.value || ''),
    away_goals: parseOptionalInt(row.querySelector<HTMLInputElement>('.team-away-goals')?.value || ''),
  }));
  const missing = matches.find(m => !m.home_team || !m.away_team);
  if (matches.length !== QL_TOTAL_POS || missing) {
    alert(missing ? `Faltan equipos en P${missing.position}` : 'Debes informar los 15 partidos');
    return;
  }
  const halfScore = matches.find(m => (m.home_goals == null) !== (m.away_goals == null));
  if (halfScore) {
    alert(`Marcador incompleto en P${halfScore.position}`);
    return;
  }
  const btn = el<HTMLButtonElement>('btnTeamsSave');
  if (btn) { btn.disabled = true; btn.textContent = 'Guardando...'; }
  setTeamsStatus('Guardando equipos...', 'inf');
  try {
    const r = await apiPost(`/api/quiniela/matches/${date}`, { matches });
    delete qlMatchesCache[date];
    Object.keys(recsCache).filter(k => k.startsWith('quiniela|')).forEach(k => delete recsCache[k]);
    setTeamsStatus(`${r.saved} partidos guardados para ${date}`, 'ok');
    await loadQuinielaTeamAnalysis();
  } catch (e: any) {
    setTeamsStatus('Error al guardar: ' + e.message, 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Guardar equipos'; }
  }
}

function parseOptionalInt(value: string): number | null {
  const v = String(value || '').trim();
  if (!v) return null;
  const n = Number(v);
  return Number.isInteger(n) && n >= 0 ? n : null;
}

async function loadQuinielaTeamAnalysis() {
  ensureTeamsShell();
  const select = el<HTMLSelectElement>('teamSelect');
  const selected = select?.value || '';
  const qs = selected ? `?team=${encodeURIComponent(selected)}` : '';
  try {
    const r = await api(`/api/quiniela/team-analysis${qs}`);
    renderQuinielaTeamAnalysis(r, selected);
  } catch (e: any) {
    const summary = el('teamsSummary');
    if (summary) summary.innerHTML = `<p style="color:var(--accent2);font-size:.82rem">No se pudo cargar el analisis: ${e.message}</p>`;
  }
}

function renderQuinielaTeamAnalysis(data: any, selected: string) {
  const teams = data.teams || [];
  const select = el<HTMLSelectElement>('teamSelect');
  if (select) {
    const current = selected || select.value || '';
    select.innerHTML = `<option value="">Selecciona equipo</option>` + teams.map((t: any) =>
      `<option value="${escapeHtml(t.team)}"${t.team === current ? ' selected' : ''}>${escapeHtml(t.team)} (${t.matches})</option>`
    ).join('');
  }

  const summary = el('teamsSummary');
  if (summary) {
    if (!teams.length) {
      summary.innerHTML = '<p style="color:var(--text2);font-size:.82rem">Aun no hay partidos con equipos y resultados reales cruzados.</p>';
    } else {
      summary.innerHTML = `
        <div class="teams-summary-grid">
          ${teams.slice(0, 8).map((t: any) => `
            <div class="team-stat-card">
              <strong>${escapeHtml(t.team)}</strong>
              <span>${t.matches} partidos</span>
              <div class="team-stat-line"><b>${t.win_pct}%</b> victorias · <b>${t.draw_pct}%</b> empates · GA <b>${t.goal_diff_per_match ?? 0}</b></div>
              <div class="team-mini-bars">
                <i style="width:${t.win_pct}%;background:#3fb950"></i>
                <i style="width:${t.draw_pct}%;background:#e3b341"></i>
                <i style="width:${t.loss_pct}%;background:#f85149"></i>
              </div>
            </div>`).join('')}
        </div>`;
    }
  }

  const detail = el('teamDetail');
  if (!detail) return;
  const selectedTeam = data.selected_team;
  if (!selectedTeam) {
    detail.innerHTML = '<p style="color:var(--text2);font-size:.82rem;margin-top:.8rem">Selecciona un equipo para ver detalle local/visitante y partidos recientes.</p>';
    return;
  }
  const resultLabel: Record<string, string> = { win: 'Victoria', draw: 'Empate', loss: 'Derrota' };
  detail.innerHTML = `
    <div class="team-detail-card">
      <div class="team-detail-head">
        <div>
          <h3>${escapeHtml(selectedTeam.team)}</h3>
          <p>${selectedTeam.matches} partidos analizados · ${selectedTeam.as_home} local · ${selectedTeam.as_away} visitante</p>
          <p>Goal average: ${selectedTeam.goals_for}-${selectedTeam.goals_against} (${selectedTeam.goal_diff >= 0 ? '+' : ''}${selectedTeam.goal_diff}) · ${selectedTeam.points_per_match} pts/partido</p>
        </div>
        <div class="team-win-rate">${selectedTeam.win_pct}%<span>victorias</span></div>
      </div>
      <div class="team-split-grid">
        <div><strong>Como local</strong><span>${selectedTeam.home_wins}V · ${selectedTeam.home_draws}E · ${selectedTeam.home_losses}D</span><b>${selectedTeam.home_win_pct}% V</b></div>
        <div><strong>Como visitante</strong><span>${selectedTeam.away_wins}V · ${selectedTeam.away_draws}E · ${selectedTeam.away_losses}D</span><b>${selectedTeam.away_win_pct}% V</b></div>
      </div>
      <table class="team-recent-table">
        <thead><tr><th>Fecha</th><th>Pos</th><th>Partido</th><th>Marcador</th><th>Signo</th><th>Resultado</th></tr></thead>
        <tbody>${(data.recent_matches || []).map((m: any) => `
          <tr>
            <td>${m.date}</td>
            <td>P${m.position}</td>
            <td>${escapeHtml(m.home_team)} vs ${escapeHtml(m.away_team)}</td>
            <td>${m.score || '-'}</td>
            <td>${m.sign}</td>
            <td><span class="team-result ${m.result}">${resultLabel[m.result] || m.result}</span></td>
          </tr>`).join('')}</tbody>
      </table>
    </div>`;
}

// ── Boot / inicialización ──────────────────────────────────────────
function init() {
  const tabs = el('lotTabs');
  if (tabs) {
    tabs.innerHTML = Object.entries(LOTTERIES_META).map(([k, v]) =>
      `<div class="lot-tab${k === currentLot ? ' active' : ''}" data-key="${k}">${v.name}</div>`
    ).join('');
    tabs.addEventListener('click', (e) => {
      const tab = (e.target as HTMLElement).closest<HTMLElement>('.lot-tab');
      if (tab?.dataset.key) selectLottery(tab.dataset.key);
    });
  }

  document.querySelectorAll<HTMLElement>('.atab').forEach(tab => {
    tab.addEventListener('click', () => {
      const panel = tab.dataset.panel;
      if (panel) selectPanel(panel, tab);
    });
  });
  updateTeamsTabVisibility();

  el('btnSync')?.addEventListener('click',    syncCurrent);
  el('btnSyncAll')?.addEventListener('click', syncAll);
  el('btnImport')?.addEventListener('click',  () => el('csvFile')?.click());
  el<HTMLInputElement>('csvFile')?.addEventListener('change', importCSV);
  el('btnDiagnose')?.addEventListener('click', runDiagnosis);

  el('btnAnalyze')?.addEventListener('click', analyzeBet);
  el('btnClear')?.addEventListener('click',   clearBet);

  // ── Agente IA Quiniela ───────────────────────────────────────────
  el('btnRefreshAgent')?.addEventListener('click', () => {
    const section = el('qlAgentSection');
    if (!section || section.style.display === 'none') return;
    // Borrar caché para la fecha actual y recargar
    const targetDate = predDate || nextDrawDateISO('quiniela') || '';
    if (targetDate) {
      delete qlAgentCache[targetDate];
      loadQuinielaAgent(targetDate);
    }
  });

  document.querySelectorAll<HTMLElement>('#freqChips .chip').forEach(chip => {
    chip.addEventListener('click', () => {
      if (!chip.dataset.mode) return;
      freqMode = chip.dataset.mode;
      document.querySelectorAll('#freqChips .chip').forEach(c => c.classList.remove('active'));
      chip.classList.add('active');
      renderFreqChart();
    });
  });

  el('tlCount')?.addEventListener('change', renderTimeline);

  // ── Backtest: selector de fecha ──────────────────────────────────
  el('btnPredDate')?.addEventListener('click', () => {
    const input = el<HTMLInputElement>('predDate');
    const date  = input?.value || '';
    if (!date) { alert('Selecciona una fecha'); return; }
    predDate = date;
    const actual = el('predActualSection');
    const perf   = el('predPerfSection');
    if (actual) { actual.style.display = 'none'; actual.innerHTML = ''; }
    if (perf)   { perf.style.display   = 'none'; perf.innerHTML   = ''; }
    const status = el('predDateStatus');
    if (status) {
      status.textContent = `Calculando para el ${date}…`;
      status.className   = 'pred-date-status inf';
    }
    loadRecs().then(() => {
      if (status) {
        status.textContent = `Predicciones calculadas usando sorteos anteriores al ${date}`;
        status.className   = 'pred-date-status ok';
      }
    });
  });

  el('btnPredReset')?.addEventListener('click', () => {
    predDate = '';
    const input  = el<HTMLInputElement>('predDate');
    if (input) input.value = '';
    const status = el('predDateStatus');
    if (status) {
      status.textContent = 'Sin filtro de fecha — usando todo el historial';
      status.className   = 'pred-date-status inf';
    }
    const actual = el('predActualSection');
    const perf   = el('predPerfSection');
    if (actual) { actual.style.display = 'none'; actual.innerHTML = ''; }
    if (perf)   { perf.style.display   = 'none'; perf.innerHTML   = ''; }
    Object.keys(recsCache).filter(k => k.startsWith(currentLot + '|')).forEach(k => delete recsCache[k]);
    loadRecs();
  });

  // ── Inicializar Keycloak y arrancar la app ─────────────────────
  // El token provider se registra antes de la primera llamada API
  setTokenProvider(getToken);

  // Auth en paralelo con la carga de datos
  initAuth().then(() => {
    renderAuthSection();
    // Si el usuario estaba en un panel protegido sin auth, puede que ahora lo esté
    onAuthChange(() => {
      renderAuthSection();
      // Si el panel activo es protegido y la sesión caducó, mostrar gate
      const activePanel = document.querySelector('.apanel.active')?.id.replace('panel-', '');
      if (activePanel === 'bet' || activePanel === 'recs' || activePanel === 'teams') {
        if (!isAuthenticated()) {
          renderAuthGate(activePanel);
        } else if (activePanel === 'teams') {
          initTeamsPanel();
        }
      }
    });
  }).catch(() => {
    // Keycloak no disponible — la app funciona sin auth (solo sin paneles protegidos)
    renderAuthSection();
  });

  checkStatus().then(() => renderAll());
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
