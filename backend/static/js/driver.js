/* One driver session per stop. The local clock animates the server's fixed deadline. */
const Driver = (() => {
  const el = id => document.getElementById(id);
  const mmss = seconds => [Math.floor(seconds / 60), seconds % 60]
    .map(n => String(n).padStart(2, '0')).join(':');
  let stop, session, rec, deadline, revision = 0;
  let planning = false, online = false, sending = false, polling = false;

  function display(current, potential, secondLine) {
    const first = ('Now:' + current + ' Soon:' + (potential == null ? 'NA' : '+' + potential))
      .replace('100 Soon:+100', '100 Soon+100');
    return first + '\n' + secondLine;
  }

  function render() {
    const s = session;
    const waiting = s?.phase === 'waiting';
    const active = s && s.phase !== 'idle';
    const left = waiting ? Math.max(0, Math.ceil((deadline - performance.now()) / 1000)) : 0;
    const enabled = s && online && !sending && !planning;
    const eligible = waiting && left > 0 && s.can_end_early &&
      (s.early_reason === 'boardings' || s.early_reason === 'empty');
    el('arrive').disabled = !enabled || active;
    el('end-early').disabled = !enabled || !eligible;
    el('depart').disabled = !enabled || s.phase !== 'complete';
    for (const side of ['left', 'right']) {
      const button = el('board-' + side);
      const selected = side === s?.boarding_side;
      button.disabled = !enabled || !s.boarding_side;
      button.classList.toggle('on', selected);
      button.setAttribute('aria-pressed', String(selected));
    }
    const total = active && s.boarding_side ? String(s.boarded) : '–';
    if (el('boarded').textContent !== total) el('boarded').textContent = total;
    el('boarding-note').textContent = !s ? 'Checking the camera…' :
      s.additional_boarded == null ? 'Restart the dashboard server to enable the new boarding rule.' :
      planning ? 'Choose Back to live to change the boarding side.' :
      !s.camera_online ? 'Waiting for the Pi. Choose the side as seen on camera.' :
      !s.directional_exits ? 'Update and restart the Pi program to detect exit directions.' :
      !s.timed_exits ? 'Update and restart the Pi program to track which passengers arrived after the bus.' :
      active ? 'Exits through the ' + s.boarding_side + ' edge count until Bus departed. Switching sides affects future exits only.' :
      'Choose the side as seen on camera. Counting starts when you press Bus arrived.';
    if (!s) return;

    const phase = !active ? 'Awaiting bus' : !left ? 'Wait complete' :
      eligible ? 'Early finish available' : 'Waiting';
    if (el('phase').textContent !== phase) el('phase').textContent = phase;
    el('driver').dataset.phase = eligible ? 'eligible' : s.phase;
    const current = s.live_count ?? rec?.current_count ?? 'NA';
    const potential = active ? s.potential_passengers : rec?.potential_passengers;
    const second = active ? (left ? 'Wait: ' + mmss(left) : 'Wait complete') :
      'Wait: ' + (rec?.suggested_wait_min == null ? 'NA' : rec.suggested_wait_min + ' min');
    el('lcd').textContent = display(current, potential, second);
    el('forecast-label').textContent = active && !planning ? 'estimate for a new bus' : 'suggested wait';
    if (!planning && rec) el('n').textContent = current;
    el('timer').textContent = active ? mmss(left) : '--:--';
    el('time-left').style.width = (s.duration_seconds ? 100 * left / s.duration_seconds : 0) + '%';
    el('entry-total').textContent = active ? 'New arrivals who boarded  ' + (s.additional_boarded ?? '–') + ' / ' + s.target :
      (s.camera_online ? 'Pi connected' : 'No Pi signal');
    el('quiet').textContent = left ? 'No new arrivals for ' + mmss(s.seconds_since_entry) : '';

    let note;
    if (planning) note = 'The stop display stays live. Return to live mode to use the controls.';
    else if (!active && !rec) note = 'Checking the demand forecast…';
    else if (!active) note = rec.suggested_wait_min > 0 ?
      'Tap Bus arrived to start a fixed wait of up to five minutes. Forecast updates cannot extend it.' :
      'No extra wait suggested. Bus arrived will go straight to Wait complete.';
    else if (!left) note = s.finished === 'no_wait' ? 'No extra wait suggested. Record departure when the bus leaves.' :
      (s.finished?.startsWith('driver_') ? 'You ended the wait early.' : 'The countdown has finished.') +
      ' Tap Bus departed when the bus leaves.';
    else if (eligible) note = (s.early_reason === 'boardings' ?
      s.additional_boarded + ' passengers arrived after the bus and boarded.' : 'The stop is empty and the quiet period has passed.') +
      ' End the wait early or let the countdown continue.';
    else note = 'You can end early when ' + s.target + ' people who arrived after the bus have boarded, or after ' +
      mmss(s.quiet_seconds) + ' without an arrival if the stop is empty.' +
      (s.live_count == null ? ' Empty-stop check needs a live camera count.' : '');
    el('driver-note').textContent = note;
  }

  function receive(data) {
    const limit = performance.now() + data.remaining_ms;
    deadline = data.session_id && data.session_id === session?.session_id
      ? Math.min(deadline, limit) : limit;
    session = data;
    online = true;
    el('driver-error').hidden = true;
  }

  function fail(message) {
    online = false;
    el('driver-error').textContent = message;
    el('driver-error').hidden = false;
  }

  async function poll() {
    if (!stop || polling || sending) return;
    const id = revision;
    polling = true;
    try {
      const data = await Api.wait(stop);
      if (id === revision) receive(data);
    } catch {
      if (id === revision) fail('Connection lost. Controls will resume when the server responds.');
    } finally {
      if (id === revision) { polling = false; render(); }
    }
  }

  async function action(name, side) {
    if (sending || !online || planning || !session) return;
    const id = ++revision;
    sending = true;
    polling = false;
    render();
    try {
      const data = await Api.driverAction(stop, name, session.session_id, side);
      if (id === revision) receive(data);
    } catch (error) {
      if (id === revision) fail(error.message);
    } finally {
      if (id === revision) { sending = false; render(); }
    }
  }

  el('arrive').onclick = () => action('arrive');
  el('end-early').onclick = () => action('end_early');
  el('depart').onclick = () => action('depart');
  el('board-left').onclick = () => action('set_side', 'left');
  el('board-right').onclick = () => action('set_side', 'right');
  setInterval(poll, 1000);
  setInterval(() => { if (session?.phase === 'waiting') render(); }, 250);
  return {
    select(id) {
      revision++;
      stop = id;
      rec = session = null;
      sending = polling = online = false;
      el('phase').textContent = 'Connecting';
      el('lcd').textContent = 'Connecting…';
      el('timer').textContent = '--:--';
      el('entry-total').textContent = 'Checking stop';
      el('quiet').textContent = '';
      el('driver-note').textContent = '';
      el('time-left').style.width = '0';
      render();
      poll();
    },
    forecast(data, live) {
      if (live && !planning && data.stop_id === stop) rec = data;
      if (!live) el('preview').textContent = display(data.current_count, data.potential_passengers,
        'Wait: ' + (data.suggested_wait_min == null ? 'NA' : data.suggested_wait_min + ' min'));
      render();
    },
    setPlanning(value) { planning = value; render(); },
  };
})();
