// Minimal SVG charts for the Trends page: multi-line with crosshair tooltip, and diverging columns.
// Spec: 2px lines, >=8px markers with a 2px surface ring, hairline solid grid, <=24px columns with
// 4px rounded data-ends, legend for >=2 series, selective end labels, a table view for every chart.

const NS = 'http://www.w3.org/2000/svg';
const T = {
  surface: '#fcfcfb', ink: '#0b0b0b', ink2: '#52514e', muted: '#898781',
  grid: '#e1e0d9', axis: '#c3c2b7',
};
const nf = new Intl.NumberFormat('cs-CZ', { maximumFractionDigits: 0 });
export const fmt = v => (v == null ? '–' : nf.format(v));
export const fmtDate = iso => { const [, m, d] = iso.split('-').map(Number); return `${d}. ${m}.`; };

function svgEl(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}
function htmlEl(tag, attrs = {}, parent, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}

function niceTicks(min, max, count = 4) {
  if (min === max) { min -= 1; max += 1; }
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v * 1e6) / 1e6);
  return { lo, hi, ticks };
}

function frame(root, { legend, caption }) {
  root.textContent = '';
  root.classList.add('chart');
  if (legend && legend.length >= 2) {
    const lg = htmlEl('div', { class: 'chart-legend' }, root);
    for (const item of legend) {
      const it = htmlEl('span', { class: 'chart-legend-item' }, lg);
      htmlEl('span', { class: `key ${item.kind}`, style: `--c:${item.color}` }, it);
      htmlEl('span', {}, it, item.name);
    }
  }
  const wrap = htmlEl('div', { class: 'chart-plot' }, root);
  const tip = htmlEl('div', { class: 'chart-tip', role: 'status', hidden: '' }, wrap);
  const table = htmlEl('details', { class: 'chart-table' }, root);
  htmlEl('summary', {}, table, 'Show as table');
  return { wrap, tip, table, caption };
}

function fillTable(details, headers, rows) {
  const t = htmlEl('table', { class: 'striped' }, details);
  const tr = htmlEl('tr', {}, htmlEl('thead', {}, t));
  headers.forEach(h => htmlEl('th', {}, tr, h));
  const tb = htmlEl('tbody', {}, t);
  rows.forEach(r => { const row = htmlEl('tr', {}, tb); r.forEach(c => htmlEl('td', {}, row, c)); });
}

function showTip(tip, wrap, x, title, rows) {
  tip.textContent = '';
  htmlEl('div', { class: 'tip-title' }, tip, title);
  for (const r of rows) {
    const line = htmlEl('div', { class: 'tip-row' }, tip);
    htmlEl('span', { class: `key ${r.kind || 'line'}`, style: `--c:${r.color}` }, line);
    htmlEl('strong', {}, line, r.value);
    htmlEl('span', { class: 'tip-name' }, line, r.name);
  }
  tip.hidden = false;
  const w = wrap.clientWidth, tw = tip.offsetWidth;
  tip.style.left = `${Math.min(Math.max(x + 12, 0), w - tw - 4)}px`;
  if (x + 12 + tw > w) tip.style.left = `${Math.max(x - tw - 12, 0)}px`;
}

function keyboard(svg, n, move, hide) {
  let idx = n - 1;
  svg.setAttribute('tabindex', '0');
  svg.addEventListener('focus', () => move(idx));
  svg.addEventListener('blur', hide);
  svg.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') idx = Math.max(0, idx - 1);
    else if (e.key === 'ArrowRight') idx = Math.min(n - 1, idx + 1);
    else return;
    e.preventDefault();
    move(idx);
  });
  return i => { idx = i; };
}

// ---------------------------------------------------------------------------------------------
// Line chart: dates on x, one or more series on a single y axis.
// opts: { dates: ['2026-12-03', ...], series: [{name, short, color, values}], unit, zero, area, label }
export function lineChart(root, opts) {
  const { wrap, tip, table } = frame(root, {
    legend: opts.series.map(s => ({ name: s.name, color: s.color, kind: 'line' })),
  });
  fillTable(table, ['Date', ...opts.series.map(s => s.name + (opts.unit ? ` (${opts.unit})` : ''))],
    opts.dates.map((d, i) => [fmtDate(d), ...opts.series.map(s => fmt(s.values[i]))]));

  const draw = () => {
    wrap.querySelector('svg')?.remove();
    wrap.querySelector('p.muted')?.remove();
    const W = wrap.clientWidth || 600, H = 240;
    const endLabels = opts.series.length <= 4;
    const m = { l: 52, r: endLabels ? 92 : 16, t: 12, b: 28 };
    const all = opts.series.flatMap(s => s.values).filter(v => v != null);
    if (!all.length) { htmlEl('p', { class: 'muted' }, wrap, 'Not enough data yet.'); return; }
    const y = niceTicks(opts.zero ? 0 : Math.min(...all), Math.max(...all));
    const n = opts.dates.length;
    const px = i => m.l + (n === 1 ? (W - m.l - m.r) / 2 : (i * (W - m.l - m.r)) / (n - 1));
    const py = v => m.t + (1 - (v - y.lo) / (y.hi - y.lo)) * (H - m.t - m.b);

    const svg = svgEl('svg', { width: W, height: H, role: 'img', 'aria-label': opts.label || '' });
    wrap.prepend(svg);
    for (const tv of y.ticks) {
      svgEl('line', { x1: m.l, x2: W - m.r, y1: py(tv), y2: py(tv), stroke: tv === y.lo ? T.axis : T.grid, 'stroke-width': 1 }, svg);
      const t = svgEl('text', { x: m.l - 8, y: py(tv) + 4, 'text-anchor': 'end', class: 'tick' }, svg);
      t.textContent = fmt(tv);
    }
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - m.l - m.r) / 70))));
    opts.dates.forEach((d, i) => {
      if (i % every && i !== n - 1) return;
      if (i !== n - 1 && n - 1 - i < every / 2) return;  // keep the last label clear
      const t = svgEl('text', { x: px(i), y: H - 8, 'text-anchor': 'middle', class: 'tick' }, svg);
      t.textContent = fmtDate(d);
    });

    for (const s of opts.series) {
      let d = '', pen = false;
      s.values.forEach((v, i) => {
        if (v == null) { pen = false; return; }
        d += `${pen ? 'L' : 'M'}${px(i)},${py(v)}`;
        pen = true;
      });
      if (opts.area && opts.series.length === 1 && d) {
        const idx = s.values.map((v, i) => (v == null ? null : i)).filter(i => i != null);
        svgEl('path', { d: `${d}L${px(idx.at(-1))},${py(y.lo)}L${px(idx[0])},${py(y.lo)}Z`, fill: s.color, 'fill-opacity': 0.1, stroke: 'none' }, svg);
      }
      svgEl('path', { d, fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
    }

    // End markers + direct end labels (skipped when they would collide; the legend covers it).
    const ends = opts.series.map(s => {
      const i = s.values.findLastIndex(v => v != null);
      return i < 0 ? null : { s, i, y: py(s.values[i]) };
    }).filter(Boolean);
    const collide = ends.some((a, j) => ends.some((b, k) => j < k && Math.abs(a.y - b.y) < 14));
    for (const e of ends) {
      svgEl('circle', { cx: px(e.i), cy: e.y, r: 4, fill: e.s.color, stroke: T.surface, 'stroke-width': 2 }, svg);
      if (endLabels && !collide) {
        const t = svgEl('text', { x: px(e.i) + 9, y: e.y + 4, class: 'end-label' }, svg);
        t.textContent = `${opts.series.length > 1 ? (e.s.short || e.s.name) + ' ' : ''}${fmt(e.s.values[e.i])}`;
      }
    }

    // Hover layer: crosshair snaps to the nearest date; one tooltip lists every series.
    const cross = svgEl('line', { y1: m.t, y2: H - m.b, stroke: T.axis, 'stroke-width': 1, visibility: 'hidden' }, svg);
    const dots = opts.series.map(s => svgEl('circle', { r: 4, fill: s.color, stroke: T.surface, 'stroke-width': 2, visibility: 'hidden' }, svg));
    const move = i => {
      cross.setAttribute('x1', px(i)); cross.setAttribute('x2', px(i)); cross.setAttribute('visibility', 'visible');
      opts.series.forEach((s, k) => {
        const v = s.values[i];
        dots[k].setAttribute('visibility', v == null ? 'hidden' : 'visible');
        if (v != null) { dots[k].setAttribute('cx', px(i)); dots[k].setAttribute('cy', py(v)); }
      });
      showTip(tip, wrap, px(i), fmtDate(opts.dates[i]), opts.series.map(s => ({
        color: s.color, name: s.name, value: fmt(s.values[i]) + (opts.unit && s.values[i] != null ? ` ${opts.unit}` : ''),
      })));
    };
    const hide = () => { cross.setAttribute('visibility', 'hidden'); dots.forEach(d => d.setAttribute('visibility', 'hidden')); tip.hidden = true; };
    const setIdx = keyboard(svg, n, move, hide);
    const hit = svgEl('rect', { x: m.l - 12, y: 0, width: W - m.l - m.r + 24, height: H, fill: 'transparent' }, svg);
    hit.addEventListener('pointermove', e => {
      const x = e.clientX - svg.getBoundingClientRect().left;
      const i = n === 1 ? 0 : Math.max(0, Math.min(n - 1, Math.round(((x - m.l) / (W - m.l - m.r)) * (n - 1))));
      setIdx(i); move(i);
    });
    hit.addEventListener('pointerleave', hide);
  };
  draw();
  new ResizeObserver(() => draw()).observe(wrap);
}

// ---------------------------------------------------------------------------------------------
// Diverging columns per period: `up` above the baseline, `down` below it.
// opts: { labels, ranges, up: {name, color, values}, down: {...}, extra: {name, values}, label }
export function divergingColumns(root, opts) {
  const { wrap, tip, table } = frame(root, {
    legend: [opts.up, opts.down].map(s => ({ name: s.name, color: s.color, kind: 'rect' })),
  });
  const headers = ['Week', opts.up.name, opts.down.name].concat(opts.extra ? [opts.extra.name] : []);
  fillTable(table, headers, opts.labels.map((_, i) =>
    [opts.ranges[i], fmt(opts.up.values[i]), fmt(opts.down.values[i])].concat(opts.extra ? [fmt(opts.extra.values[i])] : [])));

  const draw = () => {
    wrap.querySelector('svg')?.remove();
    const W = wrap.clientWidth || 600, H = 240, m = { l: 40, r: 12, t: 12, b: 28 };
    const n = opts.labels.length;
    const maxUp = Math.max(1, ...opts.up.values), maxDown = Math.max(1, ...opts.down.values);
    const y = niceTicks(-maxDown, maxUp, 4);
    const py = v => m.t + (1 - (v - y.lo) / (y.hi - y.lo)) * (H - m.t - m.b);
    const band = (W - m.l - m.r) / n;
    const cw = Math.min(24, band * 0.5);
    const cx = i => m.l + band * i + band / 2;

    const svg = svgEl('svg', { width: W, height: H, role: 'img', 'aria-label': opts.label || '' });
    wrap.prepend(svg);
    for (const tv of y.ticks) {
      svgEl('line', { x1: m.l, x2: W - m.r, y1: py(tv), y2: py(tv), stroke: tv === 0 ? T.axis : T.grid, 'stroke-width': 1 }, svg);
      const t = svgEl('text', { x: m.l - 8, y: py(tv) + 4, 'text-anchor': 'end', class: 'tick' }, svg);
      t.textContent = fmt(Math.abs(tv));
    }
    // Rounded 4px at the data end, square at the baseline.
    const column = (i, v, dir, color) => {
      if (!v) return null;
      // 1px off the baseline on each side: a 2px surface gap between the up and down columns.
      const x0 = cx(i) - cw / 2, x1 = cx(i) + cw / 2, base = py(0) - dir, end = py(dir * v);
      const r = Math.min(4, Math.abs(base - end), cw / 2), s = dir > 0 ? 1 : -1;
      const d = `M${x0},${base}L${x0},${end + s * r}Q${x0},${end} ${x0 + r},${end}L${x1 - r},${end}Q${x1},${end} ${x1},${end + s * r}L${x1},${base}Z`;
      return svgEl('path', { d, fill: color }, svg);
    };
    const groups = opts.labels.map((label, i) => {
      const t = svgEl('text', { x: cx(i), y: H - 8, 'text-anchor': 'middle', class: 'tick' }, svg);
      t.textContent = label;
      return [column(i, opts.up.values[i], 1, opts.up.color), column(i, opts.down.values[i], -1, opts.down.color)].filter(Boolean);
    });

    const move = i => {
      groups.forEach((g, k) => g.forEach(p => p.setAttribute('opacity', k === i ? 1 : 0.45)));
      const rows = [
        { kind: 'rect', color: opts.up.color, name: opts.up.name, value: fmt(opts.up.values[i]) },
        { kind: 'rect', color: opts.down.color, name: opts.down.name, value: fmt(opts.down.values[i]) },
      ];
      if (opts.extra) rows.push({ kind: 'none', color: 'transparent', name: opts.extra.name, value: fmt(opts.extra.values[i]) });
      showTip(tip, wrap, cx(i), opts.ranges[i], rows);
    };
    const hide = () => { groups.forEach(g => g.forEach(p => p.setAttribute('opacity', 1))); tip.hidden = true; };
    const setIdx = keyboard(svg, n, move, hide);
    opts.labels.forEach((_, i) => {
      const hit = svgEl('rect', { x: m.l + band * i, y: 0, width: band, height: H, fill: 'transparent' }, svg);
      hit.addEventListener('pointerenter', () => { setIdx(i); move(i); });
      hit.addEventListener('pointerleave', hide);
    });
  };
  draw();
  new ResizeObserver(() => draw()).observe(wrap);
}
