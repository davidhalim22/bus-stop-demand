/* Every call to the Flask backend lives here. Each returns parsed JSON or throws. */
const Api = (() => {
  const enc = encodeURIComponent;

  async function request(url, options) {
    const res = await fetch(url, options);
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || `${res.status} ${url}`);
    }
    return res.json();
  }

  return {
    stops: () => request('/api/stops'),
    wait: stop => request(`/api/wait?stop_id=${enc(stop)}`, { signal: AbortSignal.timeout(3500) }),
    driverAction: (stop, action, session_id, boarding_side) => request('/api/wait', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ stop_id: stop, action, session_id, boarding_side }),
      signal: AbortSignal.timeout(5000),
    }),

    trend: (stop, days) => request(`/api/trend?stop_id=${enc(stop)}&days=${days}`),

    records: (stop, limit) => request(`/api/counts?stop_id=${enc(stop)}&limit=${limit}`),

    /** Live: call with no options. What-if: pass { people, atIso }. */
    recommendation: (stop, { people, atIso } = {}) => {
      let url = `/api/recommendation?stop_id=${enc(stop)}`;
      if (people != null) url += `&current=${people}`;
      if (atIso) url += `&at=${enc(atIso)}`;
      return request(url);
    },

    /** Simulated camera event: stores one real record (INT-01). */
    postCount: (stop, count) => request('/api/counts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        stop_id: stop,
        count,
        observed_at: new Date().toISOString().slice(0, 19) + 'Z',
      }),
    }),
  };
})();
