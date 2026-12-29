// Local miner history. Loaded after app.js.

const SERIES_VARS = [
  "--series-1", "--series-2", "--series-3", "--series-4",
  "--series-5", "--series-6", "--series-7", "--series-8",
];
const SVG_NS = "http://www.w3.org/2000/svg";
const HISTORY_REFRESH_MS = 60000;
const FILTER_KEY = "groundhog-history-filters";
const TIME_STEPS = [3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400, 2 * 86400, 7 * 86400, 14 * 86400, 30 * 86400];

const historyState = {
  view: "miners",
  ip: "",
  period: "7d",
  metric: "good_hashrate",
  data: null,
  loading: null,
  reload: false,
  timer: null,
  geometry: null,
  resizeTimer: null,
};

function readSavedFilters() {
  try {
    const saved = JSON.parse(localStorage.getItem(FILTER_KEY) || "{}");
    if (saved && typeof saved === "object") {
      if (typeof saved.ip === "string") historyState.ip = saved.ip;
      if (typeof saved.period === "string") historyState.period = saved.period;
      if (typeof saved.metric === "string") historyState.metric = saved.metric;
    }
  } catch (_error) {
    // Storage can be unavailable. The defaults stand.
  }
}

function saveFilters() {
  try {
    localStorage.setItem(FILTER_KEY, JSON.stringify({
      ip: historyState.ip,
      period: historyState.period,
      metric: historyState.metric,
    }));
  } catch (_error) {
    // Not saved this time. The screen still works.
  }
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function seriesColor(slot) {
  return cssVar(SERIES_VARS[Math.abs(slot || 0) % SERIES_VARS.length]);
}

function svg(tag, attrs, parent) {
  const element = document.createElementNS(SVG_NS, tag);
  Object.entries(attrs || {}).forEach(([key, value]) => element.setAttribute(key, value));
  if (parent) parent.appendChild(element);
  return element;
}

function finite(value) {
  return value != null && Number.isFinite(Number(value));
}

function formatValue(value, digits) {
  if (!finite(value)) return "–";
  return Number(value).toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatTemp(value) {
  return finite(value) ? `${formatValue(value, 1)} °C` : "–";
}

function pad2(value) {
  return String(value).padStart(2, "0");
}

function formatWhen(ts) {
  return new Date(ts * 1000).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatDate(ts) {
  return new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

// GH/s turns into TH/s once the numbers on screen pass 1,000.
function metricScale(data) {
  const { meta } = data;
  if (meta.unit === "GH/s") {
    const reachesTH = (value) => finite(value) && Number(value) >= 1000;
    if (reachesTH(data.best && data.best.value) || reachesTH(data.typical)
      || Object.values(data.series || {}).some((points) => points.some((point) => reachesTH(point[1])))) {
      return { div: 1000, unit: "TH/s", digits: 2 };
    }
  }
  return { div: 1, unit: meta.unit, digits: meta.digits };
}

function scaled(value, scale) {
  return finite(value) ? formatValue(Number(value) / scale.div, scale.digits) : "–";
}

function niceStep(range, count) {
  const raw = range / Math.max(count, 1);
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  const step = unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 2.5 ? 2.5 : unit <= 5 ? 5 : 10;
  return step * power;
}

function niceTicks(min, max, count, digits) {
  // Uneven buckets of identical readings can average to adjacent floats.
  // Give them the same padding as a flat line rather than stepping by roundoff.
  if (max - min <= Number.EPSILON * Math.abs(max) * count) {
    const pad = Math.abs(min) * 0.05 || 1;
    min -= pad;
    max += pad;
  }
  // Work in whole display increments, so neighboring labels stay distinct.
  const scale = 10 ** digits;
  const step = Math.max(1, Math.ceil(niceStep((max - min) * scale, count)));
  const first = Math.floor(min * scale / step);
  const last = Math.ceil(max * scale / step);
  const ticks = [];
  // At most count intervals plus one rounded out at each edge.
  for (let i = 0; i <= count + 2 && i <= last - first; i++) {
    ticks.push((first + i) * step / scale);
  }
  return { low: first * step / scale, high: last * step / scale, ticks, step: step / scale };
}

function timeTicks(t0, t1, maxTicks) {
  const span = Math.max(t1 - t0, 1);
  const step = TIME_STEPS.find((candidate) => span / candidate <= maxTicks) || TIME_STEPS[TIME_STEPS.length - 1];
  const cursor = new Date(t0 * 1000);
  if (step < 86400) {
    const hours = step / 3600;
    cursor.setMinutes(0, 0, 0);
    while (cursor.getTime() / 1000 < t0 || cursor.getHours() % hours) cursor.setHours(cursor.getHours() + 1);
  } else {
    cursor.setHours(0, 0, 0, 0);
    while (cursor.getTime() / 1000 < t0) cursor.setDate(cursor.getDate() + 1);
  }
  const ticks = [];
  while (cursor.getTime() / 1000 <= t1 && ticks.length < 60) {
    const ts = cursor.getTime() / 1000;
    let label;
    if (step < 86400) {
      label = span > 86400 && cursor.getHours() === 0
        ? cursor.toLocaleDateString(undefined, { weekday: "short", day: "numeric" })
        : `${pad2(cursor.getHours())}:00`;
    } else if (span <= 16 * 86400) {
      label = cursor.toLocaleDateString(undefined, { weekday: "short", day: "numeric" });
    } else {
      label = cursor.toLocaleDateString(undefined, { month: "short", day: "numeric" });
    }
    ticks.push({ ts, label });
    if (step < 86400) cursor.setHours(cursor.getHours() + step / 3600);
    else cursor.setDate(cursor.getDate() + step / 86400);
  }
  return ticks;
}

// Index of the point nearest to `ts` in a list sorted by time.
function nearestIndex(points, ts) {
  let low = 0;
  let high = points.length - 1;
  if (high < 0) return -1;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (points[middle][0] < ts) low = middle + 1;
    else high = middle;
  }
  if (low > 0 && Math.abs(points[low - 1][0] - ts) <= Math.abs(points[low][0] - ts)) return low - 1;
  return low;
}

function pathFor(points, x, y, gap) {
  let path = "";
  let previous = null;
  points.forEach(([ts, value]) => {
    if (!finite(value)) {
      previous = null;
      return;
    }
    const command = previous == null || ts - previous > gap ? "M" : "L";
    path += `${command}${x(ts).toFixed(1)},${y(value).toFixed(1)}`;
    previous = ts;
  });
  return path;
}

function typicalGap(points) {
  const gaps = [];
  for (let index = 1; index < points.length; index += 1) gaps.push(points[index][0] - points[index - 1][0]);
  if (!gaps.length) return 3600;
  gaps.sort((a, b) => a - b);
  return gaps[Math.floor(gaps.length / 2)];
}

function chartEmpty(container, message) {
  const note = document.createElement("p");
  note.className = "chart-empty";
  note.textContent = message;
  container.replaceChildren(note);
}

/* Tooltip */

function tipRow(parent, color, value, label) {
  const row = document.createElement("div");
  row.className = "tip-row";
  if (color) {
    const key = document.createElement("i");
    key.className = "tip-key";
    key.style.background = color;
    row.appendChild(key);
  }
  const strong = document.createElement("strong");
  strong.textContent = value;
  row.appendChild(strong);
  if (label) {
    const name = document.createElement("span");
    name.textContent = label;
    row.appendChild(name);
  }
  parent.appendChild(row);
}

function showTip(title, rows, clientX, clientY) {
  const tip = $("chart-tip");
  tip.replaceChildren();
  const head = document.createElement("div");
  head.className = "tip-title";
  head.textContent = title;
  tip.appendChild(head);
  rows.forEach((row) => tipRow(tip, row.color, row.value, row.label));
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  let left = clientX + 16;
  let top = clientY + 16;
  if (left + box.width > window.innerWidth - 8) left = clientX - box.width - 16;
  if (top + box.height > window.innerHeight - 8) top = clientY - box.height - 16;
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.max(8, top)}px`;
}

function hideTip() {
  $("chart-tip").hidden = true;
  const geometry = historyState.geometry;
  if (geometry) geometry.chart.hoverLayer.replaceChildren();
}

/* Filters and header */

function syncFilters(data) {
  const select = $("history-miner");
  const options = [{ ip: "", name: "All miners" }, ...(data.miners || [])];
  const key = options.map((miner) => `${miner.ip}|${miner.name}`).join(",");
  if (select.dataset.key !== key) {
    select.replaceChildren();
    options.forEach((miner) => {
      const option = document.createElement("option");
      option.value = miner.ip;
      option.textContent = miner.name;
      select.appendChild(option);
    });
    select.dataset.key = key;
  }
  const ip = data.filters.ip || "";
  const minerChanged = historyState.ip !== ip;
  select.value = ip;
  historyState.ip = ip;
  historyState.period = data.filters.period;
  historyState.metric = data.filters.metric;
  if (minerChanged) saveFilters();
  syncSegments();
}

function syncSegments() {
  document.querySelectorAll("#history-period button").forEach((button) => {
    button.setAttribute("aria-checked", button.dataset.period === historyState.period ? "true" : "false");
  });
  document.querySelectorAll("#history-metric button").forEach((button) => {
    button.setAttribute("aria-checked", button.dataset.metric === historyState.metric ? "true" : "false");
  });
}

function repasteKnown(data) {
  const repastes = data.repastes || {};
  return data.filters.ip ? finite(repastes[data.filters.ip]) : Object.keys(repastes).length > 0;
}

function renderNotice(data) {
  const notice = $("history-notice");
  let message = "";
  if (!data.sample_count) {
    message = `No samples in this period. With the app open, it saves one sample per online miner every ${data.sample_minutes} minutes.`;
  } else if (data.filters.period === "reset") {
    const resets = data.resets || {};
    const hasReset = data.filters.ip ? finite(resets[data.filters.ip]) : Object.keys(resets).length > 0;
    if (!hasReset) message = "No Reset to Baseline is recorded for this selection, so Since reset shows everything.";
  } else if (data.filters.period === "repaste" && !repasteKnown(data)) {
    message = data.filters.ip
      ? "This miner has no hardware change date, so Since change shows everything. Add it in Edit Miner Settings."
      : "No miner has a hardware change date yet, so Since change shows everything. Add one in Edit Miner Settings.";
  }
  notice.textContent = message;
  notice.hidden = !message;
}

/* Stat tiles */

function addKpi(parent, label, value, unit, sub, tone) {
  const tile = document.createElement("div");
  tile.className = "kpi";
  const name = document.createElement("span");
  name.className = "kpi-label";
  name.textContent = label;
  tile.appendChild(name);
  const figure = document.createElement("span");
  figure.className = tone ? `kpi-value ${tone}` : "kpi-value";
  figure.textContent = value;
  if (unit) {
    const small = document.createElement("small");
    small.textContent = unit;
    figure.appendChild(small);
  }
  tile.appendChild(figure);
  const note = document.createElement("span");
  note.className = "kpi-sub";
  note.textContent = sub || "";
  tile.appendChild(note);
  parent.appendChild(tile);
}

function conditionsText(best) {
  const parts = [formatWhen(best.ts)];
  if (finite(best.frequency) && finite(best.voltage)) {
    parts.push(`${formatValue(best.frequency, 0)} MHz / ${formatValue(best.voltage, 0)} mV`);
  }
  if (finite(best.asic_temp)) parts.push(`ASIC ${formatTemp(best.asic_temp)}`);
  return parts.join(" · ");
}

function bestLabel(data) {
  if (data.filters.ip) return `Best ${data.meta.label.toLowerCase()}`;
  if (data.metric === "good_hashrate") return "Best fleet total";
  if (data.metric === "efficiency") return "Best fleet efficiency";
  return "Best average clock";
}

function renderKpis(data, scale) {
  const row = $("history-kpis");
  row.replaceChildren();
  const meta = data.meta;
  if (data.best) {
    addKpi(row, bestLabel(data), scaled(data.best.value, scale), scale.unit, conditionsText(data.best), "good");
  } else {
    const needs = data.filters.ip
      ? "Needs a valid reading after 10 minutes running at the same clock and voltage."
      : "Needs settled readings from all saved miners in the same poll.";
    addKpi(row, bestLabel(data), "No result yet", "", needs, "quiet");
  }
  if (finite(data.typical)) {
    addKpi(
      row,
      "Typical",
      scaled(data.typical, scale),
      scale.unit,
      `Median of ${data.settled_count.toLocaleString()} settled samples${meta.higher_is_better ? "" : " · lower is better"}`,
    );
  } else {
    addKpi(row, "Typical", "No result yet", "", "The median of settled samples shows here.", "quiet");
  }
  addKpi(
    row,
    "Recorded",
    data.sample_count.toLocaleString(),
    data.sample_count === 1 ? "sample" : "samples",
    `${formatValue(data.hours, 1)} h of data${data.first ? ` since ${formatDate(data.first)}` : ""}`,
  );
}

/* Over-time chart */

function chartSeries(data) {
  const miners = data.miners || [];
  const list = [];
  miners.forEach((miner) => {
    const points = (data.series || {})[miner.ip];
    if (!Array.isArray(points) || !points.length) return;
    if (data.filters.ip && data.filters.ip !== miner.ip) return;
    list.push({ ip: miner.ip, name: miner.name, color: seriesColor(miner.slot), points });
  });
  return list;
}

function renderLegend(series) {
  const legend = $("trend-legend");
  legend.replaceChildren();
  if (series.length < 2) return;
  series.forEach((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.title = `Show only ${item.name}`;
    const key = document.createElement("i");
    key.className = "legend-key";
    key.style.background = item.color;
    button.appendChild(key);
    button.append(document.createTextNode(item.name));
    button.addEventListener("click", () => setHistoryFilter({ ip: item.ip }));
    legend.appendChild(button);
  });
}

function drawAxisX(group, ticks, x, top, bottom) {
  ticks.forEach((tick) => {
    const at = x(tick.ts);
    svg("line", { x1: at, x2: at, y1: top, y2: bottom }, group.grid);
    const label = svg("text", { x: at, y: bottom + 16, "text-anchor": "middle" }, group.ticks);
    label.textContent = tick.label;
  });
}

function drawLineChart(container, options) {
  let low = Infinity;
  let high = -Infinity;
  for (const { points } of options.series) {
    for (const [, value] of points) {
      if (!finite(value)) continue;
      low = Math.min(low, value);
      high = Math.max(high, value);
    }
  }
  if (low === Infinity) return null;
  const yTicks = niceTicks(low, high, options.yCount, options.digits);
  const width = Math.max(container.clientWidth, 320);
  const height = options.height;
  const margin = { top: 10, right: 18, bottom: 24, left: 58 };
  const plotRight = width - margin.right;
  const plotBottom = height - margin.bottom;
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", "aria-label": options.label });
  const grid = svg("g", { class: "grid" }, root);
  const ticksGroup = svg("g", { class: "tick" }, root);
  const x = (ts) => margin.left + ((ts - options.t0) / Math.max(options.t1 - options.t0, 1)) * (plotRight - margin.left);
  const y = (value) => plotBottom - ((value - yTicks.low) / Math.max(yTicks.high - yTicks.low, 1e-9)) * (plotBottom - margin.top);
  yTicks.ticks.forEach((tick) => {
    const at = y(tick);
    if (tick !== yTicks.low) svg("line", { x1: margin.left, x2: plotRight, y1: at, y2: at }, grid);
    const label = svg("text", { x: margin.left - 8, y: at + 4, "text-anchor": "end" }, ticksGroup);
    label.textContent = formatValue(tick, Number.isInteger(yTicks.step) && Math.abs(tick) >= 100 ? 0 : options.digits);
  });
  drawAxisX({ grid, ticks: ticksGroup }, options.xTicks, x, margin.top, plotBottom);
  svg("line", { class: "baseline", x1: margin.left, x2: plotRight, y1: plotBottom, y2: plotBottom }, root);
  options.series.forEach((item) => {
    const gap = Math.max(typicalGap(item.points) * 3, options.minGap);
    svg("path", { class: "series", d: pathFor(item.points, x, y, gap), stroke: item.color }, root);
    const lastPoint = [...item.points].reverse().find((point) => finite(point[1]));
    if (lastPoint) {
      svg("circle", { class: "hover-dot", cx: x(lastPoint[0]), cy: y(lastPoint[1]), r: 4, fill: item.color }, root);
    }
  });
  const hoverLayer = svg("g", {}, root);
  const overlay = svg("rect", {
    x: margin.left,
    y: margin.top,
    width: Math.max(plotRight - margin.left, 1),
    height: Math.max(plotBottom - margin.top, 1),
    fill: "transparent",
  }, root);
  container.replaceChildren(root);
  return { root, overlay, hoverLayer, x, y, margin, plotRight, plotBottom, t0: options.t0, t1: options.t1, width };
}

function drawTrend(data, scale) {
  const series = chartSeries(data);
  const trend = $("trend-chart");
  renderLegend(series);
  historyState.geometry = null;
  const meta = data.meta;
  $("trend-title").textContent = data.filters.ip
    ? `${meta.label} over time`
    : `${meta.label} by miner over time`;
  const repasted = data.filters.ip ? (data.repastes || {})[data.filters.ip] : null;
  $("trend-sub").textContent = data.filters.ip
    ? `${scale.unit}${meta.higher_is_better ? "" : ", lower is better"}${finite(repasted) ? ` · changed ${formatDate(repasted)}` : ""}`
    : `${scale.unit}${meta.higher_is_better ? "" : ", lower is better"}${series.length > 1 ? " · click a name to show one miner" : ""}`;
  if (!series.length || !data.first) {
    chartEmpty(trend, "Nothing recorded for this period yet.");
    return;
  }
  let t0 = data.first;
  let t1 = data.last;
  if (t1 - t0 < 3600) {
    t0 -= 1800;
    t1 += 1800;
  }
  const width = Math.max(trend.clientWidth, 320);
  const xTicks = timeTicks(t0, t1, Math.max(3, Math.floor((width - 80) / 96)));
  const minGap = (data.sample_minutes || 10) * 60 * 3;
  const scaledSeries = series.map((item) => ({
    ...item,
    points: item.points.map(([ts, value]) => [ts, finite(value) ? value / scale.div : null]),
  }));
  const main = drawLineChart(trend, {
    height: 240,
    series: scaledSeries,
    t0,
    t1,
    xTicks,
    yCount: 5,
    minGap,
    label: `${meta.label} over time`,
    digits: scale.digits,
  });
  if (!main) {
    chartEmpty(trend, `No ${meta.label.toLowerCase()} readings in this period yet.`);
    return;
  }
  drawRepasteMarks(main, series, data.repastes || {});
  historyState.geometry = { series: scaledSeries, scale, chart: main };
  main.overlay.addEventListener("pointermove", hoverTrend);
  main.overlay.addEventListener("pointerleave", hideTip);
}

// A dashed line in the miner's color where its paste was replaced, labelled once per day.
function drawRepasteMarks(chart, series, repastes) {
  const group = svg("g", { class: "repaste-marks" });
  const labelled = new Set();
  series.forEach((item) => {
    const ts = Number(repastes[item.ip]);
    if (!finite(repastes[item.ip]) || ts < chart.t0 || ts > chart.t1) return;
    const at = chart.x(ts);
    svg("line", { x1: at, x2: at, y1: chart.margin.top, y2: chart.plotBottom, stroke: item.color }, group);
    if (labelled.has(ts)) return;
    labelled.add(ts);
    // Near the right edge the label sits left of its line.
    const flip = at > chart.plotRight - 60;
    const label = svg("text", {
      x: flip ? at - 4 : at + 4,
      y: chart.margin.top + 10,
      "text-anchor": flip ? "end" : "start",
    }, group);
    label.textContent = "Repaste";
  });
  if (group.childNodes.length) chart.root.insertBefore(group, chart.hoverLayer);
}

function hoverTrend(event) {
  const geometry = historyState.geometry;
  if (!geometry) return;
  const { chart } = geometry;
  const box = chart.root.getBoundingClientRect();
  const px = ((event.clientX - box.left) / box.width) * chart.width;
  const ratio = (px - chart.margin.left) / Math.max(chart.plotRight - chart.margin.left, 1);
  const ts = chart.t0 + Math.min(Math.max(ratio, 0), 1) * (chart.t1 - chart.t0);
  const rows = [];
  let snapTs = null;
  geometry.series.forEach((item) => {
    const index = nearestIndex(item.points, ts);
    if (index < 0) return;
    const point = item.points[index];
    if (snapTs == null || Math.abs(point[0] - ts) < Math.abs(snapTs - ts)) snapTs = point[0];
  });
  if (snapTs == null) return;
  chart.hoverLayer.replaceChildren();
  const tolerance = Math.max(typicalGap(geometry.series[0].points) * 1.5, 900);
  geometry.series.forEach((item) => {
    const index = nearestIndex(item.points, snapTs);
    const point = index >= 0 ? item.points[index] : null;
    if (!point || !finite(point[1]) || Math.abs(point[0] - snapTs) > tolerance) return;
    svg("circle", { class: "hover-dot", cx: chart.x(point[0]), cy: chart.y(point[1]), r: 4.5, fill: item.color }, chart.hoverLayer);
    rows.push({ color: item.color, value: `${formatValue(point[1], geometry.scale.digits)} ${geometry.scale.unit}`, label: item.name, sort: point[1] });
  });
  rows.sort((a, b) => b.sort - a.sort);
  const x = chart.x(snapTs);
  svg("line", { class: "crosshair", x1: x, x2: x, y1: chart.margin.top, y2: chart.plotBottom }, chart.hoverLayer);
  showTip(formatWhen(snapTs), rows, event.clientX, event.clientY);
}

/* Loading and rendering */

function renderHistory(data, fresh = false) {
  const body = $("history-body");
  try {
    if (historyState.view === "history") {
      // Lay out the chart at its real width without exposing old or partial figures.
      body.style.visibility = "hidden";
      body.hidden = false;
      hideTip();
      const scale = metricScale(data);
      renderNotice(data);
      renderKpis(data, scale);
      drawTrend(data, scale);
    }
    if (fresh) {
      syncFilters(data);
      historyState.data = data;
      historyStatus("");
    }
    return true;
  } catch (_error) {
    // The DOM may be partly updated. Don't expose it or redraw the failed cache.
    body.hidden = true;
    historyState.data = null;
    historyState.geometry = null;
    historyStatus("History could not be displayed.", true);
    return false;
  } finally {
    body.style.visibility = "";
  }
}

function historyMatches({ ip, period, metric }) {
  return ip === historyState.ip && period === historyState.period && metric === historyState.metric;
}

function historyStatus(message, retry = false) {
  $("history-message").textContent = message;
  $("history-retry").hidden = !retry;
  $("history-status").hidden = !message;
}

async function loadHistory() {
  // Discard the previous selection before queueing a read. Tab switches and
  // resizes must not redraw its figures under the new filters either.
  if (historyState.data && !historyMatches(historyState.data.filters)) {
    hideTip();
    historyState.geometry = null;
    historyState.data = null;
    $("history-body").hidden = true;
  }
  if (!historyState.data) historyStatus("Loading history…");
  if (historyState.loading && !historyState.loading.slow) {
    historyState.reload = true;
    return;
  }
  const { ip, period, metric } = historyState;
  const filters = { ip, period, metric };
  const request = { slow: false };
  historyState.loading = request;
  historyState.reload = false;
  $("history-retry").disabled = true;
  $("history-body").classList.add("loading");
  const stale = () => historyState.data ? " Showing the last successful reading." : "";
  // A slow read may still succeed. Only a user request can supersede it;
  // the minute timer must not pile up calls if the bridge stops replying.
  const deadline = setTimeout(() => {
    request.slow = true;
    if (historyState.reload) {
      loadHistory();
      return;
    }
    historyStatus(`Still waiting for history.${stale()}`, true);
    $("history-retry").disabled = false;
  }, 15000);
  let result;
  try {
    const bridge = api();
    if (bridge) result = await bridge.get_history(filters);
  } catch (_error) {
    // A rejected read and an unavailable bridge both allow a fresh read.
  }
  clearTimeout(deadline);
  if (historyState.loading !== request) return;
  historyState.loading = null;
  $("history-retry").disabled = false;
  $("history-body").classList.remove("loading");
  if (historyMatches(filters)) {
    if (result && result.ok) {
      renderHistory(result, true);
    } else {
      const message = (result && result.message) || "History could not be read.";
      historyStatus(`${message}${stale()}`, true);
    }
  }
  if (historyState.reload) loadHistory();
}

function setHistoryFilter(change) {
  Object.assign(historyState, change);
  saveFilters();
  syncSegments();
  $("history-miner").value = historyState.ip;
  loadHistory();
}

function setView(view) {
  historyState.view = view;
  $("miners-view").hidden = view !== "miners";
  $("history-view").hidden = view !== "history";
  $("limits-view").hidden = view !== "limits";
  document.querySelectorAll(".view-tab").forEach((tab) => {
    tab.setAttribute("aria-selected", tab.dataset.view === view ? "true" : "false");
  });
  hideMenu();
  hideSettingsMenu();
  hideTip();
  clearInterval(historyState.timer);
  historyState.timer = null;
  if (view === "limits") loadLimits();
  if (view === "history") {
    if (!historyState.data || renderHistory(historyState.data)) loadHistory();
    historyState.timer = setInterval(() => {
      if (!historyState.loading) loadHistory();
    }, HISTORY_REFRESH_MS);
  }
}

function bindHistory() {
  readSavedFilters();
  const picker = $("history-miner");
  if (historyState.ip) {
    // Keep the saved selection visible until a successful read supplies the roster.
    picker.add(new Option(historyState.ip, historyState.ip));
    picker.value = historyState.ip;
  }
  syncSegments();
  document.querySelectorAll(".view-tab").forEach((tab) => {
    tab.addEventListener("click", () => setView(tab.dataset.view));
  });
  picker.addEventListener("change", () => setHistoryFilter({ ip: picker.value }));
  document.querySelectorAll("#history-period button").forEach((button) => {
    button.addEventListener("click", () => setHistoryFilter({ period: button.dataset.period }));
  });
  document.querySelectorAll("#history-metric button").forEach((button) => {
    button.addEventListener("click", () => setHistoryFilter({ metric: button.dataset.metric }));
  });
  $("history-retry").addEventListener("click", loadHistory);
  $("history-view").addEventListener("scroll", hideTip, { passive: true });
  window.addEventListener("resize", () => {
    clearTimeout(historyState.resizeTimer);
    historyState.resizeTimer = setTimeout(() => {
      if (historyState.view === "history" && historyState.data) renderHistory(historyState.data);
    }, 150);
  });
}

bindHistory();
