import './style.css';
import { aggregate, runBacktest, type BacktestResult, type BacktestStats } from '../core/backtest.js';
import { createExchange } from '../core/exchange.js';
import { WARMUP_BARS } from '../core/features.js';
import { trackOutcome, type OutcomeStatus } from '../core/outcome.js';
import { formatPrice, scan, type ScanResult, type WatchItem } from '../core/scanner.js';
import { DEFAULT_SETTINGS, TIMEFRAMES, isTimeframe, timeframeMs, validateSettings, type AppSettings } from '../core/settings.js';
import type { Signal } from '../core/types.js';
import { journalId, store, type JournalEntry } from './storage.js';

type Tab = 'signals' | 'journal' | 'backtest' | 'settings';
type ScanSignal = Signal & { tickSize: number };

const state = {
  tab: 'signals' as Tab,
  settings: store.loadSettings(),
  lastScan: store.loadLastScan(),
  journal: store.loadJournal(),
  scanning: false,
  progress: 0,
  scanError: '',
  journalBusy: false,
  bt: {
    running: false,
    progress: 0,
    status: '',
    symbols: 'BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT',
    days: 180,
    results: [] as BacktestResult[],
    portfolio: null as BacktestStats | null,
    error: '',
  },
};

let autoTimer: ReturnType<typeof setTimeout> | undefined;

/* --------------------------------- helpers --------------------------------- */

const $ = <T extends Element = HTMLElement>(sel: string) => document.querySelector(sel) as T | null;

function esc(v: unknown): string {
  return String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
}

const fmtNum = (v: number, d = 2) => (Number.isFinite(v) ? v.toLocaleString('ro-RO', { maximumFractionDigits: d, minimumFractionDigits: d }) : '∞');
const fmtR = (r: number) => `${r >= 0 ? '+' : ''}${r.toFixed(2)}R`;
const fmtTime = (t: number) => new Date(t).toLocaleString('ro-RO', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
const sideCls = (s: string) => (s === 'LONG' ? 'long' : 'short');
const scoreColor = (s: number) => (s >= 80 ? 'var(--long)' : s >= 65 ? 'var(--accent)' : s >= 50 ? 'var(--warn)' : 'var(--muted)');

function toast(msg: string) {
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

function tvLink(symbol: string) {
  const ex = state.settings.exchange === 'bybit' ? 'BYBIT' : 'BINANCE';
  return `https://www.tradingview.com/chart/?symbol=${ex}:${symbol}.P`;
}

function signalText(s: ScanSignal) {
  const p = (x: number) => formatPrice(x, s.tickSize);
  const lines = [
    `${s.side === 'LONG' ? '🟢' : '🔴'} ${s.symbol} ${s.side} (${s.setup}) — scor ${s.score}/100`,
    `TF ${s.timeframe} / trend ${s.htfTimeframe}`,
    `Intrare: ${p(s.entry)}`,
    `Stop: ${p(s.stopLoss)}`,
    `TP1: ${p(s.takeProfits[0])} | TP2: ${p(s.takeProfits[1])} | TP3: ${p(s.takeProfits[2])}`,
  ];
  if (s.sizing) lines.push(`Levier ${s.sizing.leverage}x izolat · risc ${s.sizing.riskPct}% (${fmtNum(s.sizing.riskAmount)} USDT)`);
  return lines.join('\n');
}

/* ------------------------------- notifications ------------------------------ */

async function ensureNotifyPermission(): Promise<boolean> {
  if (!('Notification' in window)) return false;
  if (Notification.permission === 'granted') return true;
  if (Notification.permission === 'denied') return false;
  return (await Notification.requestPermission()) === 'granted';
}

async function notify(title: string, body: string) {
  if (!state.settings.notifications || !('Notification' in window) || Notification.permission !== 'granted') return;
  try {
    const reg = await navigator.serviceWorker?.getRegistration();
    if (reg) await reg.showNotification(title, { body, icon: 'icons/icon-192.png', badge: 'icons/icon-192.png', tag: title });
    else new Notification(title, { body });
  } catch {
    /* ignore */
  }
}

/* ----------------------------------- scan ---------------------------------- */

async function runScan() {
  if (state.scanning) return;
  const errs = validateSettings(state.settings);
  if (errs.length) {
    state.scanError = errs.join(' ');
    render();
    return;
  }
  state.scanning = true;
  state.progress = 0;
  state.scanError = '';
  render();
  try {
    const ex = createExchange(state.settings.exchange);
    const res = await scan(ex, state.settings, (d, t) => {
      state.progress = d / t;
      const bar = $<HTMLDivElement>('#scan-progress > div');
      if (bar) bar.style.width = `${Math.round(state.progress * 100)}%`;
    });
    if (res.scanned > 0 && res.errors.length === res.scanned) throw new Error(res.errors[0].message);
    state.lastScan = res;
    store.saveLastScan(res);
    // Journal + notify only genuinely new signals.
    const known = new Set(state.journal.map((j) => j.id));
    const fresh = res.signals.filter((s) => !known.has(journalId(s)));
    if (fresh.length) {
      state.journal = [...fresh.map((s) => ({ id: journalId(s), exchange: state.settings.exchange, signal: s })), ...state.journal];
      store.saveJournal(state.journal);
      for (const s of fresh) await notify(`${s.symbol} ${s.side} · scor ${s.score}`, signalText(s));
    }
  } catch (e) {
    state.scanError = e instanceof Error ? e.message : String(e);
  } finally {
    state.scanning = false;
    render();
    scheduleAutoScan();
  }
}

/** Re-scan shortly after each trigger-timeframe candle closes, while the app is open. */
function scheduleAutoScan() {
  clearTimeout(autoTimer);
  if (!state.settings.autoScan) return;
  const tf = timeframeMs(state.settings.timeframe);
  const now = Date.now();
  const nextClose = Math.floor(now / tf) * tf + tf;
  autoTimer = setTimeout(() => void runScan(), nextClose - now + 15_000);
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible' || !state.settings.autoScan) return;
  const tf = timeframeMs(state.settings.timeframe);
  const last = state.lastScan?.time ?? 0;
  if (Math.floor(last / tf) < Math.floor((Date.now() - 15_000) / tf)) void runScan();
});

/* --------------------------------- journal --------------------------------- */

async function refreshJournal() {
  if (state.journalBusy) return;
  state.journalBusy = true;
  render();
  const exchanges = new Map<string, ReturnType<typeof createExchange>>();
  const toCheck = state.journal.filter((j) => !j.outcome?.closed).slice(0, 40);
  for (const entry of toCheck) {
    try {
      const exId = entry.exchange === 'bybit' ? 'bybit' : 'binance';
      if (!exchanges.has(exId)) exchanges.set(exId, createExchange(exId));
      const ex = exchanges.get(exId)!;
      const s = entry.signal;
      const tf = timeframeMs(s.timeframe);
      const barsSince = Math.ceil((Date.now() - s.time) / tf) + 2;
      const need = Math.min(barsSince, state.settings.execution.maxBarsInTrade + 2, 1000);
      const candles = await ex.recentCandles(s.symbol, s.timeframe, need);
      entry.outcome = trackOutcome(s, candles, state.settings.execution);
      entry.checkedAt = Date.now();
    } catch {
      /* keep previous outcome */
    }
  }
  store.saveJournal(state.journal);
  state.journalBusy = false;
  render();
}

/* --------------------------------- backtest -------------------------------- */

async function runBacktestUi() {
  const bt = state.bt;
  if (bt.running) return;
  const s = state.settings;
  const symbols = bt.symbols.split(',').map((x) => x.trim().toUpperCase()).filter(Boolean).slice(0, 10);
  if (!symbols.length) return;
  bt.running = true;
  bt.error = '';
  bt.results = [];
  bt.portfolio = null;
  bt.progress = 0;
  render();
  const ex = createExchange(s.exchange);
  const end = Date.now();
  const start = end - bt.days * 86_400_000;
  try {
    for (let k = 0; k < symbols.length; k++) {
      const sym = symbols[k];
      bt.status = `${sym}: descarc istoricul…`;
      render();
      // Extra history before `start` so indicators are warm on the first tested bar.
      const ltfStart = start - WARMUP_BARS * timeframeMs(s.timeframe);
      const htfStart = start - (WARMUP_BARS + 10) * timeframeMs(s.htfTimeframe);
      const [ltf, htf] = await Promise.all([
        ex.history(sym, s.timeframe, ltfStart, end, (p) => {
          bt.progress = (k + p * 0.9) / symbols.length;
          const bar = $<HTMLDivElement>('#bt-progress > div');
          if (bar) bar.style.width = `${Math.round(bt.progress * 100)}%`;
        }),
        ex.history(sym, s.htfTimeframe, htfStart, end),
      ]);
      if (ltf.length < WARMUP_BARS + 50) {
        bt.error += `${sym}: istoric insuficient. `;
        continue;
      }
      bt.status = `${sym}: simulez…`;
      render();
      await new Promise((r) => setTimeout(r, 0));
      bt.results.push(runBacktest({ symbol: sym, ltf, htf, timeframe: s.timeframe, htfTimeframe: s.htfTimeframe, strategy: s.strategy, risk: s.risk, execution: s.execution }));
      bt.progress = (k + 1) / symbols.length;
    }
    bt.portfolio = aggregate(bt.results, s.risk.equity, s.risk.riskPct);
    bt.status = '';
  } catch (e) {
    bt.error = e instanceof Error ? e.message : String(e);
  } finally {
    bt.running = false;
    render();
  }
}

/* ---------------------------------- views ---------------------------------- */

function viewSignalCard(s: ScanSignal): string {
  const p = (x: number) => esc(formatPrice(x, s.tickSize));
  const sz = s.sizing;
  const cls = sideCls(s.side);
  return `
  <article class="card ${cls}">
    <div class="head">
      <span class="sym">${esc(s.symbol)}</span>
      <span class="badge ${cls}">${s.side}</span>
      <span class="badge neutral">${s.setup === 'pullback' ? 'Pullback' : 'Breakout'}</span>
    </div>
    <div class="row" style="justify-content:space-between"><small style="color:var(--muted)">${esc(fmtTime(s.time))} · ${s.timeframe}/${s.htfTimeframe}</small><span class="score" style="flex:0;color:${scoreColor(s.score)}">${s.score}/100</span></div>
    <div class="scorebar"><div style="width:${s.score}%;background:${scoreColor(s.score)}"></div></div>
    <div class="levels">
      <div><span class="k">Intrare</span><span class="v">${p(s.entry)}</span></div>
      <div class="sl"><span class="k">Stop loss</span><span class="v">${p(s.stopLoss)}</span></div>
      <div><span class="k">Risc / unit</span><span class="v">${esc(fmtNum((s.riskPerUnit / s.entry) * 100))}%</span></div>
      ${s.takeProfits.map((t, i) => `<div class="tp"><span class="k">TP${i + 1} · ${state.settings.strategy.tpR[i]}R</span><span class="v">${p(t)}</span></div>`).join('')}
    </div>
    ${sz ? `
    <div class="kv">
      <span>Cantitate</span><span>${esc(fmtNum(sz.quantity, 4))}</span>
      <span>Valoare poziție</span><span>${esc(fmtNum(sz.notional))} USDT</span>
      <span>Levier (izolat)</span><span>${sz.leverage}x</span>
      <span>Marjă</span><span>${esc(fmtNum(sz.marginRequired))} USDT</span>
      <span>Risc dacă lovește SL</span><span class="neg">−${esc(fmtNum(sz.riskAmount))} USDT (${sz.riskPct}%)</span>
      <span>Lichidare estimată</span><span>${p(sz.liquidationPrice)}</span>
    </div>
    ${sz.warnings.map((w) => `<div class="warn">⚠ ${esc(w)}</div>`).join('')}` : ''}
    <details>
      <summary>De ce acest semnal?</summary>
      ${viewBreakdown(s.breakdown)}
      <p class="hint">Plan: închide 1/3 la fiecare TP; după TP1 mută stopul la intrare (breakeven). Ieșire forțată după ${state.settings.execution.maxBarsInTrade} bare.</p>
    </details>
    <div class="actions">
      <a href="${tvLink(s.symbol)}" target="_blank" rel="noopener">📈 Grafic</a>
      <button data-copy="${esc(journalId(s))}">📋 Copiază</button>
    </div>
  </article>`;
}

function viewBreakdown(items: { name: string; points: number; note: string }[]): string {
  return `<ul class="breakdown">${items
    .map((b) => `<li><span class="p ${b.points > 0 ? 'pos' : b.points < 0 ? 'neg' : ''}">${b.points > 0 ? '+' : ''}${b.points}</span><span class="n">${esc(b.name)}<small>${esc(b.note)}</small></span></li>`)
    .join('')}</ul>`;
}

function viewWatch(w: WatchItem): string {
  return `<details class="watch" style="display:block">
    <summary style="display:flex;align-items:center;gap:10px;list-style:none">
      <span class="sym">${esc(w.symbol)}<small>${esc(w.reason ?? 'Sub pragul minim')}</small></span>
      <span class="badge ${sideCls(w.side)}">${w.side}</span>
      <span class="score" style="color:${scoreColor(w.score)}">${w.score}</span>
    </summary>
    ${viewBreakdown(w.breakdown)}
  </details>`;
}

function viewSignals(): string {
  const s = state.settings;
  const last = state.lastScan;
  const disclaimer = store.disclaimerAccepted()
    ? ''
    : `<div class="disclaimer"><b>Important:</b> semnalele sunt generate automat din analiză tehnică și <b>nu garantează profit</b>. Futures cu levier pot duce la pierderea întregii marje. Testează mai întâi în Backtest și cu sume mici. Nu e sfat financiar.
      <button class="btn small secondary" id="accept-disclaimer">Am înțeles</button></div>`;
  let body = '';
  if (state.scanError) body += `<div class="errors">⚠ ${esc(state.scanError)}</div>`;
  if (!last) {
    body += `<div class="empty">Apasă <b>Scanează piața</b> pentru primele semnale.<br><small>${s.symbols.length ? s.symbols.length + ' monede din listă' : 'Top ' + s.topN + ' după volum'} · ${s.timeframe} cu trend pe ${s.htfTimeframe} · ${s.exchange}</small></div>`;
  } else {
    body += `<div class="section-title">Semnale active (${last.signals.length})</div>`;
    body += last.signals.length
      ? last.signals.map((x) => viewSignalCard(x)).join('')
      : `<div class="empty">Niciun setup de calitate acum. Asta e normal: botul preferă să stea pe loc decât să forțeze trade-uri slabe.</div>`;
    const near = last.watch.filter((w) => w.score >= 40).slice(0, 12);
    if (near.length) body += `<div class="section-title">Aproape de semnal</div>${near.map(viewWatch).join('')}`;
    if (last.errors.length) body += `<p class="hint">${last.errors.length} monede nu au putut fi analizate (${esc(last.errors.slice(0, 3).map((e) => e.symbol).join(', '))}…).</p>`;
  }
  return `${disclaimer}
    <button class="btn" id="scan" ${state.scanning ? 'disabled' : ''}>${state.scanning ? 'Scanez…' : '🔍 Scanează piața'}</button>
    ${state.scanning ? `<div class="progress" id="scan-progress"><div style="width:${Math.round(state.progress * 100)}%"></div></div>` : ''}
    ${body}`;
}

const STATUS_LABEL: Record<OutcomeStatus, string> = {
  pending: 'Așteaptă',
  open: 'Deschis',
  tp1: 'TP1 atins',
  tp2: 'TP2 atins',
  tp3: 'TP3 ✓',
  stop: 'Stop',
  breakeven: 'Breakeven',
  time: 'Expirat (timp)',
  skipped: 'Sărit (gap)',
};

function viewJournal(): string {
  const j = state.journal;
  const closed = j.filter((e) => e.outcome?.closed && e.outcome.status !== 'skipped');
  const wins = closed.filter((e) => (e.outcome?.rMultiple ?? 0) > 0);
  const totalR = closed.reduce((s, e) => s + (e.outcome?.rMultiple ?? 0), 0);
  const stats = `<div class="stats">
    <div class="stat"><div class="k">Semnale închise</div><div class="v">${closed.length}</div></div>
    <div class="stat"><div class="k">Rată câștig</div><div class="v">${closed.length ? Math.round((wins.length / closed.length) * 100) : 0}%</div></div>
    <div class="stat"><div class="k">Total</div><div class="v ${totalR >= 0 ? 'pos' : 'neg'}">${fmtR(totalR)}</div></div>
    <div class="stat"><div class="k">Medie / trade</div><div class="v ${totalR >= 0 ? 'pos' : 'neg'}">${closed.length ? fmtR(totalR / closed.length) : '—'}</div></div>
  </div>`;
  const rows = j
    .slice(0, 100)
    .map((e: JournalEntry) => {
      const o = e.outcome;
      const r = o && o.status !== 'pending' && o.status !== 'skipped' ? `<span class="${o.rMultiple >= 0 ? 'pos' : 'neg'}">${fmtR(o.rMultiple)}</span>` : '—';
      return `<tr><td><b>${esc(e.signal.symbol)}</b><br><small class="${sideCls(e.signal.side)}" style="color:var(--${sideCls(e.signal.side)})">${e.signal.side}</small> <small style="color:var(--muted)">${esc(fmtTime(e.signal.time))}</small></td>
        <td>${e.signal.score}</td><td>${o ? STATUS_LABEL[o.status] : '—'}</td><td>${r}</td></tr>`;
    })
    .join('');
  return `<p class="hint" style="margin-top:0">Fiecare semnal live e urmărit cu aceleași reguli ca în backtest (1/3 la fiecare TP, breakeven după TP1). Așa vezi performanța reală, nu doar pe cea istorică.</p>
    ${stats}
    <div style="margin:12px 0"><button class="btn secondary" id="refresh-journal" ${state.journalBusy ? 'disabled' : ''}>${state.journalBusy ? 'Actualizez…' : '🔄 Actualizează rezultatele'}</button></div>
    ${j.length ? `<div class="card" style="padding:6px 10px"><table><thead><tr><th>Monedă</th><th>Scor</th><th>Status</th><th>R</th></tr></thead><tbody>${rows}</tbody></table></div>
      <button class="btn small secondary" id="clear-journal" style="margin-top:8px">Șterge jurnalul</button>` : '<div class="empty">Încă nu există semnale în jurnal.</div>'}`;
}

function equitySvg(results: BacktestResult[], startEquity: number, riskPct: number): string {
  const trades = results.flatMap((r) => r.trades).sort((a, b) => a.exitTime - b.exitTime);
  if (trades.length < 2) return '';
  let eq = startEquity;
  const pts = [startEquity, ...trades.map((t) => (eq += t.rMultiple * ((eq * riskPct) / 100)))];
  const min = Math.min(...pts);
  const max = Math.max(...pts);
  const W = 600;
  const Hh = 160;
  const y = (v: number) => Hh - 10 - ((v - min) / (max - min || 1)) * (Hh - 20);
  const d = pts.map((v, i) => `${i ? 'L' : 'M'}${((i / (pts.length - 1)) * W).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const color = pts[pts.length - 1] >= startEquity ? 'var(--long)' : 'var(--short)';
  return `<svg class="chart" viewBox="0 0 ${W} ${Hh}" preserveAspectRatio="none" role="img" aria-label="Curba de capital">
    <line x1="0" x2="${W}" y1="${y(startEquity)}" y2="${y(startEquity)}" stroke="var(--line)" stroke-dasharray="4 4"/>
    <path d="${d}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`;
}

function viewBacktest(): string {
  const bt = state.bt;
  const s = state.settings;
  const p = bt.portfolio;
  const statCard = (k: string, v: string, cls = '') => `<div class="stat"><div class="k">${k}</div><div class="v ${cls}">${v}</div></div>`;
  let results = '';
  if (p) {
    results = `<div class="section-title">Rezultat portofoliu</div>
    <div class="stats">
      ${statCard('Randament', `${p.returnPct >= 0 ? '+' : ''}${fmtNum(p.returnPct, 1)}%`, p.returnPct >= 0 ? 'pos' : 'neg')}
      ${statCard('Drawdown maxim', `${fmtNum(p.maxDrawdownPct, 1)}%`, 'neg')}
      ${statCard('Trade-uri', String(p.trades))}
      ${statCard('Rată câștig', `${Math.round(p.winRate * 100)}%`)}
      ${statCard('Profit factor', fmtNum(p.profitFactor))}
      ${statCard('Medie / trade', fmtR(p.avgR), p.avgR >= 0 ? 'pos' : 'neg')}
    </div>
    ${equitySvg(bt.results, s.risk.equity, s.risk.riskPct)}
    <div class="card" style="padding:6px 10px"><table><thead><tr><th>Monedă</th><th>Trades</th><th>Win</th><th>PF</th><th>Total</th></tr></thead><tbody>
      ${bt.results.map((r) => `<tr><td>${esc(r.trades[0]?.symbol ?? '')}</td><td>${r.stats.trades}</td><td>${Math.round(r.stats.winRate * 100)}%</td><td>${fmtNum(r.stats.profitFactor)}</td><td class="${r.stats.totalR >= 0 ? 'pos' : 'neg'}">${fmtR(r.stats.totalR)}</td></tr>`).join('')}
    </tbody></table></div>
    <p class="hint">Include comisioane (${(s.execution.takerFee * 100).toFixed(3)}%/execuție) și slippage. Funding-ul și open interest nu sunt incluse în backtest. Rezultatele trecute nu garantează rezultate viitoare; un profit factor sub 1.2 sau sub 30 de trade-uri nu e o dovadă solidă.</p>`;
  }
  return `<form class="settings" id="bt-form" onsubmit="return false">
      <label><span>Monede (max 10, separate prin virgulă)</span><input type="text" id="bt-symbols" value="${esc(bt.symbols)}" autocapitalize="characters"></label>
      <label><span>Perioadă</span><select id="bt-days">${[30, 90, 180, 365, 730].map((d) => `<option value="${d}" ${bt.days === d ? 'selected' : ''}>${d} zile</option>`).join('')}</select></label>
      <p class="hint">Folosește setările curente: ${s.timeframe}/${s.htfTimeframe}, scor minim ${s.strategy.minScore}, risc ${s.risk.riskPct}%/trade, ${s.exchange}.</p>
      <button class="btn" id="bt-run" ${bt.running ? 'disabled' : ''}>${bt.running ? 'Rulează…' : '▶ Rulează backtest'}</button>
    </form>
    ${bt.running ? `<div class="progress" id="bt-progress"><div style="width:${Math.round(bt.progress * 100)}%"></div></div><p class="hint">${esc(bt.status)}</p>` : ''}
    ${bt.error ? `<div class="errors">⚠ ${esc(bt.error)}</div>` : ''}
    ${results}`;
}

function viewSettings(): string {
  const s = state.settings;
  const tfOpts = (sel: string) => TIMEFRAMES.map((t) => `<option ${t === sel ? 'selected' : ''}>${t}</option>`).join('');
  const n = (id: string, label: string, v: number, step: string, hint = '') =>
    `<label><span>${label}</span><input type="number" inputmode="decimal" id="${id}" value="${v}" step="${step}">${hint ? `<div class="hint">${hint}</div>` : ''}</label>`;
  return `<form class="settings" id="settings-form" onsubmit="return false">
    <div class="section-title" style="margin-top:4px">Piață</div>
    <label><span>Exchange (date publice, fără chei API)</span><select id="exchange">
      <option value="binance" ${s.exchange === 'binance' ? 'selected' : ''}>Binance USDT-M</option>
      <option value="bybit" ${s.exchange === 'bybit' ? 'selected' : ''}>Bybit Linear</option></select></label>
    <div class="grid2">
      <label><span>Timeframe semnal</span><select id="timeframe">${tfOpts(s.timeframe)}</select></label>
      <label><span>Timeframe trend</span><select id="htf">${tfOpts(s.htfTimeframe)}</select></label>
    </div>
    <label><span>Listă monede (gol = top după volum)</span><input type="text" id="symbols" value="${esc(s.symbols.join(','))}" placeholder="BTCUSDT,ETHUSDT" autocapitalize="characters"></label>
    ${n('topN', 'Top N monede după volum', s.topN, '1')}
    <div class="section-title">Strategie</div>
    ${n('minScore', 'Scor minim pentru semnal (0–100)', s.strategy.minScore, '1', 'Mai mare = mai puține semnale, de calitate mai bună. Recomandat 65–80.')}
    <div class="section-title">Risc</div>
    <div class="grid2">
      ${n('equity', 'Capital (USDT)', s.risk.equity, 'any')}
      ${n('riskPct', 'Risc / trade (%)', s.risk.riskPct, '0.1')}
    </div>
    ${n('maxLeverage', 'Levier maxim', s.risk.maxLeverage, '1', 'Levierul sugerat e cel mai mic care încape în marjă, cu lichidarea mult după stop.')}
    <div class="grid2">
      ${n('takerFee', 'Comision taker (%)', +(s.execution.takerFee * 100).toFixed(4), '0.001')}
      ${n('maxBars', 'Ieșire după (bare)', s.execution.maxBarsInTrade, '1')}
    </div>
    <div class="section-title">Aplicație</div>
    <label class="toggle"><span>Scanare automată la închiderea fiecărei lumânări (cât timp aplicația e deschisă)</span><input type="checkbox" id="autoScan" ${s.autoScan ? 'checked' : ''}></label>
    <label class="toggle"><span>Notificări pentru semnale noi</span><input type="checkbox" id="notifications" ${s.notifications ? 'checked' : ''}></label>
    <div class="errors" id="settings-errors"></div>
    <div class="row"><button class="btn" id="save-settings">Salvează</button><button class="btn secondary" id="reset-settings">Implicite</button></div>
  </form>`;
}

function readSettingsForm(): AppSettings {
  const v = (id: string) => ($<HTMLInputElement>(`#${id}`)?.value ?? '').trim();
  const num = (id: string, fb: number) => {
    const x = Number(v(id));
    return Number.isFinite(x) && v(id) !== '' ? x : fb;
  };
  const s = state.settings;
  const tf = v('timeframe');
  const htf = v('htf');
  return {
    ...s,
    exchange: v('exchange') === 'bybit' ? 'bybit' : 'binance',
    timeframe: isTimeframe(tf) ? tf : s.timeframe,
    htfTimeframe: isTimeframe(htf) ? htf : s.htfTimeframe,
    symbols: v('symbols').split(',').map((x) => x.trim().toUpperCase()).filter(Boolean),
    topN: Math.round(num('topN', s.topN)),
    autoScan: $<HTMLInputElement>('#autoScan')?.checked ?? s.autoScan,
    notifications: $<HTMLInputElement>('#notifications')?.checked ?? s.notifications,
    strategy: { ...s.strategy, minScore: num('minScore', s.strategy.minScore) },
    risk: { ...s.risk, equity: num('equity', s.risk.equity), riskPct: num('riskPct', s.risk.riskPct), maxLeverage: num('maxLeverage', s.risk.maxLeverage) },
    execution: { ...s.execution, takerFee: num('takerFee', s.execution.takerFee * 100) / 100, maxBarsInTrade: Math.round(num('maxBars', s.execution.maxBarsInTrade)) },
  };
}

/* --------------------------------- render ---------------------------------- */

const TABS: { id: Tab; ico: string; label: string }[] = [
  { id: 'signals', ico: '⚡', label: 'Semnale' },
  { id: 'journal', ico: '📒', label: 'Jurnal' },
  { id: 'backtest', ico: '🧪', label: 'Backtest' },
  { id: 'settings', ico: '⚙️', label: 'Setări' },
];

function render() {
  const app = document.getElementById('app')!;
  const last = state.lastScan;
  const meta = last ? `Ultima scanare ${fmtTime(last.time)}<br>${last.scanned} monede` : state.settings.exchange;
  const view = { signals: viewSignals, journal: viewJournal, backtest: viewBacktest, settings: viewSettings }[state.tab]();
  // Preserve open <details> across re-renders.
  const open = new Set([...document.querySelectorAll('details[open] summary')].map((s) => s.textContent));
  app.innerHTML = `
    <header class="top"><h1>⚡ Semnale Futures</h1><div class="meta">${meta}</div></header>
    <main>${view}</main>
    <nav class="tabs">${TABS.map((t) => `<button data-tab="${t.id}" class="${state.tab === t.id ? 'active' : ''}"><span class="ico">${t.ico}</span>${t.label}</button>`).join('')}</nav>`;
  document.querySelectorAll('details summary').forEach((s) => {
    if (open.has(s.textContent)) s.parentElement?.setAttribute('open', '');
  });
}

document.addEventListener('click', async (ev) => {
  const t = ev.target as HTMLElement;
  const tabBtn = t.closest<HTMLElement>('[data-tab]');
  if (tabBtn) {
    state.tab = tabBtn.dataset.tab as Tab;
    render();
    window.scrollTo(0, 0);
    return;
  }
  const copy = t.closest<HTMLElement>('[data-copy]');
  if (copy) {
    const sig = state.lastScan?.signals.find((s) => journalId(s) === copy.dataset.copy);
    if (sig) {
      try {
        await navigator.clipboard.writeText(signalText(sig));
        toast('Copiat ✓');
      } catch {
        toast('Nu am putut copia');
      }
    }
    return;
  }
  switch (t.id) {
    case 'scan':
      if (state.settings.notifications) void ensureNotifyPermission();
      void runScan();
      break;
    case 'accept-disclaimer':
      store.acceptDisclaimer();
      render();
      break;
    case 'refresh-journal':
      void refreshJournal();
      break;
    case 'clear-journal':
      if (confirm('Ștergi tot jurnalul de semnale?')) {
        state.journal = [];
        store.saveJournal([]);
        render();
      }
      break;
    case 'bt-run':
      state.bt.symbols = $<HTMLInputElement>('#bt-symbols')?.value ?? state.bt.symbols;
      state.bt.days = Number($<HTMLSelectElement>('#bt-days')?.value ?? state.bt.days);
      void runBacktestUi();
      break;
    case 'save-settings': {
      const next = readSettingsForm();
      const errs = validateSettings(next);
      const box = $('#settings-errors');
      if (errs.length) {
        if (box) box.textContent = errs.join(' ');
        return;
      }
      if (next.notifications && !(await ensureNotifyPermission())) {
        toast('Notificările nu sunt permise în browser');
      }
      state.settings = next;
      store.saveSettings(next);
      scheduleAutoScan();
      toast('Setări salvate ✓');
      break;
    }
    case 'reset-settings':
      state.settings = structuredClone(DEFAULT_SETTINGS);
      store.saveSettings(state.settings);
      render();
      toast('Setări implicite');
      break;
  }
});

/* ---------------------------------- boot ----------------------------------- */

if ('serviceWorker' in navigator && import.meta.env.PROD) {
  window.addEventListener('load', () => void navigator.serviceWorker.register('sw.js'));
}

render();
scheduleAutoScan();
if (state.settings.autoScan && document.visibilityState === 'visible') {
  const tf = timeframeMs(state.settings.timeframe);
  if (!state.lastScan || Math.floor(state.lastScan.time / tf) < Math.floor(Date.now() / tf)) void runScan();
}

export type { ScanResult };
