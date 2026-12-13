/* Live camera card: shows the Pi's annotated MJPEG stream (served by pi/stream.py). */
const Camera = (() => {
  const $ = id => document.getElementById(id);
  const img = $('cam-img'), msg = $('cam-msg'), toggle = $('cam-toggle'), url = $('cam-url');
  let active = false, retryTimer = null;

  try { url.value = localStorage.getItem('camUrl') || ''; } catch (e) { /* storage blocked */ }
  url.placeholder = `http://${location.hostname}:8081`;

  const base = () => (url.value.trim() || url.placeholder).replace(/\/+$/, '');
  const view = () => document.querySelector('#cam-view .on').dataset.v;   // 'camera' | 'boxes'

  function start() {
    active = true;
    clearTimeout(retryTimer);
    try { localStorage.setItem('camUrl', url.value.trim()); } catch (e) { /* ignore */ }
    img.hidden = false;
    img.src = `${base()}/video?view=${view()}&t=${Date.now()}`;   // t= avoids a cached stream
    toggle.textContent = 'Stop camera view';
    msg.textContent = 'Green box = person counted (feet inside the teal waiting area). Orange = detected but outside it.';
  }

  function stop() {
    active = false;
    clearTimeout(retryTimer);
    img.removeAttribute('src');
    img.hidden = true;
    toggle.textContent = 'Start camera view';
    msg.textContent = 'Off. Start pi.main with --stream, then press Start.';
  }

  img.onerror = () => {
    if (!active) return;
    msg.textContent = `Can't reach ${base()}/video - is pi.main running with --stream? Retrying...`;
    retryTimer = setTimeout(() => active && start(), 3000);
  };

  toggle.onclick = () => (active ? stop() : start());
  $('cam-view').onclick = e => {
    const b = e.target.closest('button');
    if (!b) return;
    [...$('cam-view').children].forEach(x => x.classList.toggle('on', x === b));
    if (active) start();
  };
  url.onchange = () => { if (active) start(); };

  stop();
  return { start, stop };
})();