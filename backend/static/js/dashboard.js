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
    const stop = state.stop, live = state.live;
    const [trend, counts] = await Promise.all([
      Api.trend(stop, state.days),
      Api.records(stop, 8),
    ]);
    if (stop !== state.stop || live !== state.live) return;
    state.tz = trend.tz_offset_hours;
    state.trend = trend.hours;
    state.latest = counts.records.length ? counts.records[counts.records.length - 1].count : 0;
    state.recent = counts.records.slice().reverse();

    const { hour, people } = state;
    const rec = await Api.recommendation(stop, live ? {} : { people, atIso: atForHour(hour) });
    // A different bar or slider value may already have queued another refresh.
    if (stop !== state.stop || live !== state.live || hour !== state.hour || people !== state.people) return;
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
  Driver.select(state.stop);
}

/* ---------- 4. Rendering ---------- */
function render(rec) {
  $('presentation').hidden = !rec.presentation;
  const hour = state.live ? currentHour() : state.hour;
  renderStats(rec, hour);
  Driver.forecast(rec, state.live);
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
    ? `Live forecast · ${pad(hour)}:00`
    : `What-if · ${pad(hour)}:00 · ${rec.current_count} people`;
  if (pot == null) {
    $('note').textContent = 'No suggestion. ' + (rec.reason || 'No data');
  } else if (rec.method === 'arrival_rate') {
    const rate = `${rec.arrivals_per_minute.toFixed(3)} arrivals/min over ${rec.observation_minutes.toFixed(1)} observed minutes at this hour. `;
    let reason;
    if (pot === 0) {
      reason = `Fewer than one new arrival expected in ${rec.max_wait_min} min, so no extra wait.`;
    } else if (pot < rec.target_passengers) {
      reason = `The ${rec.max_wait_min}-minute forecast is +${rec.expected_arrivals.toFixed(2)}. ` +
        `With ${pot} of ${rec.target_passengers} target passengers, the wait is ${pot}/${rec.target_passengers} of ${rec.max_wait_min} min, rounded up.`;
    } else {
      reason = `The wait is the estimated time for ${rec.target_passengers} new arrivals, rounded up to whole minutes.`;
    }
    $('note').textContent = rate + reason + (state.live ? '' : ' People already waiting are excluded.');
  } else {
    $('note').textContent = `Occupancy estimate from ${rec.samples} snapshots. Typical count at ${pad(rec.hour_local)}:00 is ${rec.typical_count}.`;
  }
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
    const sides = [r.left_exits && `←${r.left_exits}`, r.right_exits && `${r.right_exits}→`]
      .filter(Boolean).join(' ');
    const newBoardings = r.boarded > 0 && r.additional_boarded != null
      ? ` <span class="directions">(${r.additional_boarded} new)</span>` : '';
    return `<tr><td>${time}</td><td>${r.count}</td><td>${r.entries ?? '–'}</td>` +
      `<td>${r.exits ?? '–'} <span class="directions">${sides}</span></td><td>${r.boarded ?? '–'}${newBoardings}</td></tr>`;
  });
  $('rows').innerHTML = rows.join('') || '<tr><td colspan="5" class="mut">No records yet</td></tr>';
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
  Driver.setPlanning(true);
  state.hour = hour === undefined ? (state.hour ?? currentHour()) : hour;
  $('pr').value = state.people;
  $('pv').textContent = state.people;
  refresh();
}

function backToLive() {
  state.live = true;
  state.hour = null;
  state.people = null;
  Driver.setPlanning(false);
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
$('stop').onchange = e => { state.stop = e.target.value; Driver.select(state.stop); backToLive(); };
$('up').onclick = () => simulateCamera(1);
$('dn').onclick = () => simulateCamera(-1);

/* ---------- Start ---------- */
refresh();
setInterval(refresh, REFRESH_MS);
