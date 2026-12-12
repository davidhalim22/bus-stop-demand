/* SVG bar chart: average people for each hour of day (0-23). Returns markup only. */
const HourChart = (() => {
  const BASE = 140;     // y of the bar bottoms
  const MAX_BAR = 115;  // tallest bar height
  const STEP = 19.6;    // distance between bars
  const BAR_W = 15;

  /**
   * @param hours        [{ hour, avg_count, samples }]  from /api/trend
   * @param highlight    hour drawn in the accent colour (now, or the what-if hour)
   * @param selected     hour drawn with an outline (what-if only), or null
   */
  function svg(hours, highlight, selected) {
    const max = Math.max(1, ...hours.map(h => h.avg_count || 0));
    const out = ['<svg viewBox="0 0 480 165" role="img" aria-label="Average people per hour of day">'];

    for (const h of hours) {
      const x = 6 + h.hour * STEP;
      const height = h.avg_count == null ? 2 : Math.max(2, (h.avg_count / max) * MAX_BAR);
      const cls = 'b' + (h.hour === highlight ? ' now' : '') + (h.hour === selected ? ' sel' : '');

      // invisible tall rectangle = easy to tap even for short bars
      out.push(`<rect class="hit" data-h="${h.hour}" x="${x - 2}" y="5" width="19" height="140"/>`);
      out.push(`<rect class="${cls}" data-h="${h.hour}" x="${x}" y="${BASE - height}" width="${BAR_W}" height="${height}" rx="3"/>`);
      if (h.hour % 3 === 0) {
        out.push(`<text x="${x + BAR_W / 2}" y="157" text-anchor="middle">${h.hour}</text>`);
      }
    }
    out.push('</svg>');
    return out.join('');
  }

  return { svg };
})();