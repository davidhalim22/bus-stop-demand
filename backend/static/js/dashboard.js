/* =========================================================
   Smart Bus Stop dashboard
   1 state   2 helpers   3 loading   4 rendering   5 actions   6 events
   ========================================================= */

/* ---------- 1. State ---------- */
const state = {
  stop: null,       // selected stop id
  days: 7,          // history window for the chart
  live: true,       // true = live view, false = what-if planner
  hour: null,       // what-if hour (local), null when live
  people: null,     // what-if people count, null when live
  tz: 7,            // backend time-zone offset in hours (from /api/trend)
  trend: [],        // [{hour, avg_count, samples}]
  recent: [],       // latest records, newest first
  latest: 0,        // latest stored count for this stop
  tipHour: null,    // hour the mouse is hovering over
};
const REFRESH_MS = 3000;

/* ---------- 2. Helpers ---------- */
const $ = id => document.getElementById(id);
const pad = n => String(n).padStart(2, '0');
const fmtPotential = v => (v == null ? 'NA' : '+' + v);
const fmtWait = v => (v == null ? 'NA' : v + ' min');

/** Current hour of day (0-23) in the backend's time zone. */
const currentHour = () => (new Date().getUTCHours() + state.tz + 24) % 24;

/** UTC timestamp for "today at local hour h", so the backend can answer a what-if. */
function atForHour(h) {
  const local = new Date(Date.now() + state.tz * 3600e3);
  const utc = Date.UTC(local.getUTCFullYear(), local.getUTCMonth(), local.getUTCDate(), h - state.tz, 30);
  return new Date(utc).toISOString().slice(0, 19) + 'Z';
}

/* ---------- 3. Loading ---------- */
let loading = false;
let queued = false;   // a refresh was requested while one was running

async function refresh() {
  if (loading) { queued = true; return; }
  loading = true;
  try {
    await ensureStop();
    const [trend, counts] = await Promise.all([
      Api.trend(state.stop, state.days),
      Api.records(state.stop, 8),
    ]);
    state.tz = trend.tz_offset_hours;
    state.trend = trend.hours;
    state.latest = counts.records.length ? counts.records[counts.records.length - 1].count : 0;
    state.recent = counts.records.slice().reverse();

    const rec = await Api.recommendation(
      state.stop,
      state.live ? {} : { people: state.people, atIso: atForHour(state.hour) }
    );
    render(rec);
    renderStatus(true);
  } catch (err) {
    renderStatus(false);
  } finally {
    loading = false;
    if (queued) { queued = false; refresh(); }
  }
}

/** First load: fill the stop dropdown. A fresh database falls back to STOP-A. */
async function ensureStop() {
  if (state.stop) return;
  const { stops } = await Api.stops();
  state.stop = stops[0] || 'STOP-A';
  const select = $('stop');
  select.innerHTML = '';
  for (const s of (stops.length ? stops : [state.stop])) {
    const option = document.createElement('option');
    option.value = option.textContent = s;
    select.appendChild(option);
  }
  select.value = state.stop;
}

/* ---------- 4. Rendering ---------- */
function render(rec) {
  const hour = state.live ? currentHour() : state.hour;
  renderStats(rec, hour);
  renderLcd(rec);
  renderChart(hour);
  renderTip(hour);
  renderRecords();
  $('wi').hidden = state.live;
  $('try').hidden = !state.live;
}

function renderStats(rec, hour) {
  const pot = rec.potential_passengers;
  $('n').textContent = rec.current_count;
  $('p').textContent = fmtPotential(pot);
  $('w').textContent = fmtWait(rec.suggested_wait_min);
  $('ctx').textContent = state.live
    ? `Live · ${pad(hour)}:00`
    : `What-if · ${pad(hour)}:00 · ${rec.current_count} people`;
  if (pot == null) {
    $('note').textContent = 'No suggestion. ' + (rec.reason || 'No data');
  } else if (rec.method === 'arrival_rate') {
    $('note').textContent = `${rec.arrivals_per_minute.toFixed(2)} arrivals/min over ${rec.observation_minutes.toFixed(1)} observed minutes at this hour. ` +
      `Target +${rec.target_passengers} within ${rec.max_wait_min} min. Expected arrivals ${rec.expected_arrivals.toFixed(2)}.`;
  } else {
    $('note').textContent = `Occupancy estimate from ${rec.samples} snapshots. Typical count at ${pad(rec.hour_local)}:00 is ${rec.typical_count}.`;
  }
}

/** Same two lines the Arduino prints on the real 16x2 LCD. */
function renderLcd(rec) {
  const row0 = `Now:${rec.current_count} Soon:${fmtPotential(rec.potential_passengers)}`.replace('100 Soon:+100', '100 Soon+100');
  const row1 = `Wait: ${fmtWait(rec.suggested_wait_min)}`;
  $('lcd').textContent = row0.padEnd(16) + '\n' + row1.padEnd(16);
}

function renderChart(hour) {
  $('chart').innerHTML = HourChart.svg(state.trend, hour, state.live ? null : state.hour);
}

function renderTip(defaultHour) {
  const hour = state.tipHour ?? defaultHour;
  const x = state.trend[hour];
  if (!x) return;
  $('tip').textContent = `${pad(hour)}:00 - ` +
    (x.avg_count == null ? 'no data' : `average ${x.avg_count} people (${x.samples} records)`);
}

function renderRecords() {
  const rows = state.recent.map(r => {
    const time = new Date(r.observed_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    return `<tr><td>${time}</td><td>${r.count}</td><td>${r.entries ?? '–'}</td><td>${r.exits ?? '–'}</td></tr>`;
  });
  $('rows').innerHTML = rows.join('') || '<tr><td colspan="4" class="mut">No records yet</td></tr>';
  $('up').disabled = state.latest >= 100;
  $('dn').disabled = state.latest <= 0;
}

function renderStatus(online) {
  $('st').className = 'pill' + (online ? ' on' : '');
  $('st').querySelector('span').textContent = online
    ? 'Backend online · ' + new Date().toLocaleTimeString()
    : 'Backend offline - retrying';
}

/* ---------- 5. Actions ---------- */
/** Open the what-if planner. No hour given = start at the current hour. */
function enterWhatIf(hour) {
  if (state.live) {
    state.people = state.latest;
    $('pr').max = Math.max(30, state.latest);
  }
  state.live = false;
  state.hour = hour === undefined ? (state.hour ?? currentHour()) : hour;
  $('pr').value = state.people;
  $('pv').textContent = state.people;
  refresh();
}

function backToLive() {
  state.live = true;
  state.hour = null;
  state.people = null;
  refresh();
}

/** Simulated camera: person enters (+1) or leaves (-1). */
async function simulateCamera(delta) {
  const count = state.latest + delta;
  if (count < 0 || count > 100) return;
  try { await Api.postCount(state.stop, count); } catch (err) { /* shown by the status pill */ }
  refresh();
}

/* ---------- 6. Events ---------- */
const hourOf = e => {
  const el = e.target.closest('[data-h]');
  return el ? Number(el.dataset.h) : null;
};

$('chart').addEventListener('click', e => {
  const h = hourOf(e);
  if (h !== null) enterWhatIf(h);
});
$('chart').addEventListener('mouseover', e => {
  const h = hourOf(e);
  if (h !== null) { state.tipHour = h; renderTip(h); }
});
$('chart').addEventListener('mouseleave', () => { state.tipHour = null; });

$('try').onclick = () => enterWhatIf();
$('back').onclick = backToLive;
$('pr').oninput = e => {
  state.people = Number(e.target.value);
  $('pv').textContent = state.people;
  refresh();
};
$('days').onclick = e => {
  const button = e.target.closest('button');
  if (!button) return;
  state.days = Number(button.dataset.d);
  [...$('days').children].forEach(b => b.classList.toggle('on', b === button));
  refresh();
};
$('stop').onchange = e => { state.stop = e.target.value; backToLive(); };
$('up').onclick = () => simulateCamera(1);
$('dn').onclick = () => simulateCamera(-1);

/* ---------- Start ---------- */
refresh();
setInterval(refresh, REFRESH_MS);
