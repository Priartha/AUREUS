/* =========================================================================
   AUREUS — Quant & Market Structure Terminal
   Interactive SVG visualizations, live Delta Exchange India WS feed,
   chart layer toggles, click-to-locate levels, and command palette.
   ========================================================================= */

const state = {
  tf: "5m",
  data: null,
  chart: null,
  candleSeries: null,
  volumeSeries: null,
  chartTf: null,
  candleCount: 0,
  lastCandle: null,
  lastPrice: null,
  overlays: {},
  priceLines: [],
  scenarioLines: [],
  zoneLines: [],
  focusLine: null,
  selectedScenario: 0,
  layers: {
    emas: true,
    vwap: true,
    levels: true,
    zones: true,
    plan: true,
    markers: true,
  },
  filters: {
    view: "all",
    assetGroup: "all",
    ledgerTag: "all",
    newsSent: "all",
    journalState: "all",
  },
  journalCache: null,
  countdown: 60,
  timer: null,
  loading: false,
  lastLoad: 0,
  liveSocket: null,
  liveConnected: false,
  liveTrades: [],
  liveBook: null,
};

const TF_LABEL = {
  "1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m",
  "1h": "1H", "2h": "2H", "4h": "4H", "6h": "6H", "12h": "12H", "1d": "1D",
};

const $ = (id) => document.getElementById(id);

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function num(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  return Number(value).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function price(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  return Number(value).toLocaleString("en-US", { maximumFractionDigits: 1 });
}

function signed(value, digits = 2, suffix = "%") {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const v = Number(value);
  return `${v > 0 ? "+" : ""}${v.toFixed(digits)}${suffix}`;
}

function money(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const v = Number(value);
  const abs = Math.abs(v);
  const sign = v < 0 ? "-" : "";
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
  return `${sign}$${abs.toFixed(0)}`;
}

function clock(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function hhmm(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}

function shortDate(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

function dirClass(value) {
  if (value === "bullish" || value === "up" || value === "long" || value === "buy" || Number(value) > 0) return "up";
  if (value === "bearish" || value === "down" || value === "short" || value === "sell" || Number(value) < 0) return "down";
  return "flat";
}

function toast(message) {
  const el = $("toast");
  if (!el) return;
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 3400);
}

function md(text) {
  if (!text) return "—";
  const lines = String(text).split("\n");
  let html = "";
  let inList = false;
  const closeList = () => { if (inList) { html += "</ul>"; inList = false; } };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) { closeList(); continue; }
    if (line.startsWith("#### ")) { closeList(); html += `<h3>${inline(line.slice(5))}</h3>`; }
    else if (line.startsWith("### ")) { closeList(); html += `<h3>${inline(line.slice(4))}</h3>`; }
    else if (line.startsWith("## ")) { closeList(); html += `<h2>${inline(line.slice(3))}</h2>`; }
    else if (line.startsWith("# ")) { closeList(); html += `<h2>${inline(line.slice(2))}</h2>`; }
    else if (/^[-*]\s/.test(line)) {
      if (!inList) { html += "<ul>"; inList = true; }
      html += `<li>${inline(line.slice(2))}</li>`;
    } else { closeList(); html += `<p>${inline(line)}</p>`; }
  }
  closeList();
  return html;
}

function inline(text) {
  return esc(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|\s)\*([^*]+)\*/g, "$1<em>$2</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

/* ------------------------------------------------------------------ floating tooltip */
function bindTooltips(container) {
  const tip = $("viz-tooltip");
  if (!container || !tip) return;
  container.querySelectorAll("[data-tip]").forEach((el) => {
    el.addEventListener("mouseenter", (e) => {
      tip.innerHTML = el.dataset.tip;
      tip.hidden = false;
      moveTooltip(e);
    });
    el.addEventListener("mousemove", moveTooltip);
    el.addEventListener("mouseleave", () => { tip.hidden = true; });
  });
}

function moveTooltip(e) {
  const tip = $("viz-tooltip");
  if (!tip || tip.hidden) return;
  const pad = 14;
  const x = Math.min(window.innerWidth - tip.offsetWidth - 12, e.clientX + pad);
  const y = Math.min(window.innerHeight - tip.offsetHeight - 12, e.clientY + pad);
  tip.style.left = `${Math.max(8, x)}px`;
  tip.style.top = `${Math.max(8, y)}px`;
}

/* ------------------------------------------------------------------ chart */
function initChart() {
  const container = $("chart");
  if (!container || !window.LightweightCharts) return;

  const chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height: container.clientHeight || 440,
    layout: {
      background: { type: "solid", color: "#070b11" },
      textColor: "#8b9bb0",
      fontFamily: "JetBrains Mono, Consolas, monospace",
      fontSize: 10,
    },
    grid: {
      vertLines: { color: "rgba(148,175,214,0.045)" },
      horzLines: { color: "rgba(148,175,214,0.055)" },
    },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: { color: "rgba(240,190,89,0.5)", width: 1, style: 2, labelBackgroundColor: "#c9922c" },
      horzLine: { color: "rgba(240,190,89,0.5)", width: 1, style: 2, labelBackgroundColor: "#c9922c" },
    },
    rightPriceScale: {
      borderColor: "rgba(148,175,214,0.08)",
      scaleMargins: { top: 0.09, bottom: 0.22 },
    },
    timeScale: {
      borderColor: "rgba(148,175,214,0.08)",
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 7,
      barSpacing: 6,
      tickMarkFormatter: (time) =>
        typeof time === "number"
          ? new Date(time * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
          : String(time),
    },
    localization: {
      priceFormatter: (p) => Number(p).toLocaleString("en-US", { maximumFractionDigits: 1 }),
      timeFormatter: (time) =>
        typeof time === "number"
          ? new Date(time * 1000).toLocaleString("en-GB", {
              day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit",
            })
          : String(time),
    },
  });

  const candleSeries = chart.addCandlestickSeries({
    upColor: "#2ee59d",
    downColor: "#ff5d73",
    borderUpColor: "#2ee59d",
    borderDownColor: "#ff5d73",
    wickUpColor: "rgba(46,229,157,0.65)",
    wickDownColor: "rgba(255,93,115,0.65)",
    priceLineVisible: true,
    priceLineColor: "rgba(240,190,89,0.7)",
    priceLineStyle: 2,
    lastValueVisible: true,
  });

  const volumeSeries = chart.addHistogramSeries({
    priceFormat: { type: "volume" },
    priceScaleId: "vol",
    lastValueVisible: false,
    priceLineVisible: false,
  });
  chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });

  const colors = { ema21: "#f0be59", ema50: "#58b0ff", ema200: "#a78bfa", vwap: "#2ee59d" };
  const styles = { ema21: 0, ema50: 0, ema200: 0, vwap: 2 };
  const overlays = {};
  for (const key of ["ema21", "ema50", "ema200", "vwap"]) {
    overlays[key] = chart.addLineSeries({
      color: colors[key],
      lineWidth: 1.5,
      lineStyle: styles[key],
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
  }

  state.chart = chart;
  state.candleSeries = candleSeries;
  state.volumeSeries = volumeSeries;
  state.overlays = overlays;

  chart.subscribeCrosshairMove((param) => {
    const bar = param?.seriesData?.get(candleSeries);
    if (bar) {
      updateHud(bar, param.time);
    } else if (state.data?.candles?.length) {
      const latest = state.data.candles[state.data.candles.length - 1];
      updateHud(latest, latest.time, true);
    }
  });

  const observer = new ResizeObserver(() => {
    const range = chart.timeScale().getVisibleLogicalRange();
    chart.applyOptions({ width: container.clientWidth, height: container.clientHeight || 440 });
    if (range) chart.timeScale().setVisibleLogicalRange(range);
  });
  observer.observe(container);
}

function updateHud(bar, ts, isLive = false) {
  if (!bar) return;
  const open = Number(bar.open);
  const close = Number(bar.close);
  const pct = open ? ((close / open - 1) * 100) : 0;
  $("hud-time").textContent = isLive ? "LATEST" : shortDate(ts);
  $("hud-o").textContent = price(open);
  $("hud-h").textContent = price(bar.high);
  $("hud-l").textContent = price(bar.low);
  $("hud-c").textContent = price(close);
  const chgEl = $("hud-chg");
  chgEl.textContent = signed(pct, 2);
  chgEl.className = `hud-chg ${pct >= 0 ? "up" : "down"}`;
  const match = (state.data?.candles || []).find((c) => c.time === ts);
  $("hud-v").textContent = match ? num(match.volume, 0) : "—";
}

function focusChartPrice(targetPrice, label = "FOCUS") {
  if (!state.candleSeries || !Number.isFinite(Number(targetPrice))) return;
  if (state.focusLine) {
    state.candleSeries.removePriceLine(state.focusLine);
    state.focusLine = null;
  }
  state.focusLine = state.candleSeries.createPriceLine({
    price: Number(targetPrice),
    color: "#38d9f5",
    lineWidth: 2,
    lineStyle: 0,
    axisLabelVisible: true,
    title: label,
  });
  toast(`Focused ${label} @ ${price(targetPrice)}`);
}

function focusChartTime(ts) {
  if (!state.chart || !state.data?.candles?.length) return;
  const idx = state.data.candles.findIndex((c) => c.time === ts);
  if (idx < 0) return;
  const from = Math.max(0, idx - 35);
  const to = Math.min(state.data.candles.length + 4, idx + 35);
  state.chart.timeScale().setVisibleLogicalRange({ from, to });
}

function applyChartAnnotations(data) {
  if (!state.chart || !state.candleSeries || !data) return;

  // Overlays visibility
  for (const key of ["ema21", "ema50", "ema200"]) {
    state.overlays[key]?.applyOptions({ visible: state.layers.emas });
  }
  state.overlays.vwap?.applyOptions({ visible: state.layers.vwap });

  // Markers
  if (state.layers.markers) {
    const times = new Set((data.candles || []).map((c) => c.time));
    const markers = [];
    for (const swing of (data.structure?.swings || []).slice(-14)) {
      if (!times.has(swing.time)) continue;
      markers.push({
        time: swing.time,
        position: swing.type === "high" ? "aboveBar" : "belowBar",
        color: swing.type === "high" ? "rgba(255,93,115,0.85)" : "rgba(46,229,157,0.85)",
        shape: "circle",
        text: swing.label || "",
      });
    }
    for (const event of (data.structure?.events || []).slice(-22)) {
      if (!times.has(event.time)) continue;
      const bull = event.direction === "bullish";
      markers.push({
        time: event.time,
        position: bull ? "belowBar" : "aboveBar",
        color: bull ? "#2ee59d" : "#ff5d73",
        shape: bull ? "arrowUp" : "arrowDown",
        text: event.text || event.type,
      });
    }
    markers.sort((a, b) => a.time - b.time);
    state.candleSeries.setMarkers(markers.slice(-40));
  } else {
    state.candleSeries.setMarkers([]);
  }

  // Key levels
  for (const line of state.priceLines) state.candleSeries.removePriceLine(line);
  state.priceLines = [];
  if (state.layers.levels) {
    const palette = {
      swing: "#f0be59", liquidity: "#f0be59", pdh: "#f5a647", pdl: "#f5a647",
      pwh: "#f5a647", pwl: "#f5a647", poc: "#58b0ff", vah: "#58b0ff",
      val: "#58b0ff", vwap: "#2ee59d", ema: "#4b5766", round: "#6f7d90",
      session: "#5b6675", open: "#a78bfa",
    };
    const chosen = pickLevels(data);
    chosen.forEach((level, index) => {
      const line = state.candleSeries.createPriceLine({
        price: level.price,
        color: palette[level.kind] || "#5b6675",
        lineWidth: 1,
        lineStyle: level.kind === "ema" ? 2 : 1,
        axisLabelVisible: index < 5,
        title: shortLabel(level.label),
      });
      state.priceLines.push(line);
    });
  }

  // Scenario plan lines
  for (const line of state.scenarioLines) state.candleSeries.removePriceLine(line);
  state.scenarioLines = [];
  const spot = Number(data.price);
  const scenarios = data.scenarios || [];
  const activeScenario = scenarios[state.selectedScenario] || scenarios.find((s) => s.type === "primary") || scenarios[0];
  if (state.layers.plan && activeScenario) {
    const addScenarioLine = (value, color, style, title) => {
      const level = Number(value);
      if (!Number.isFinite(level) || !Number.isFinite(spot) || !spot) return;
      if (Math.abs(level / spot - 1) > 0.08) return;
      const line = state.candleSeries.createPriceLine({
        price: level,
        color,
        lineWidth: 1,
        lineStyle: style,
        axisLabelVisible: true,
        title,
      });
      state.scenarioLines.push(line);
    };
    const side = activeScenario.direction === "long" ? "L" : "S";
    addScenarioLine(activeScenario.entry, "#f0be59", 0, `${side} entry`);
    addScenarioLine(activeScenario.invalidation, "#ff5d73", 2, `${side} stop`);
    (activeScenario.targets || []).slice(0, 2).forEach((target, index) => {
      addScenarioLine(target.price, "#2ee59d", 1, `${side} T${index + 1}`);
    });
  }

  // Order blocks & FVGs
  for (const line of state.zoneLines) state.candleSeries.removePriceLine(line);
  state.zoneLines = [];
  if (state.layers.zones) {
    const addZoneLine = (value, color, style, title) => {
      const level = Number(value);
      if (!Number.isFinite(level) || !Number.isFinite(spot) || !spot) return;
      if (Math.abs(level / spot - 1) > 0.035) return;
      const line = state.candleSeries.createPriceLine({
        price: level,
        color,
        lineWidth: 1,
        lineStyle: style,
        axisLabelVisible: false,
        title,
      });
      state.zoneLines.push(line);
    };
    for (const zone of (data.structure?.order_blocks || []).filter((z) => z.low && z.high).slice(-2)) {
      const color = zone.kind === "bullish" ? "rgba(46,229,157,0.55)" : "rgba(255,93,115,0.55)";
      addZoneLine(zone.low, color, 2, "OB");
      addZoneLine(zone.high, color, 2, "OB");
    }
    for (const zone of (data.structure?.fvgs || []).filter((z) => z.low && z.high).slice(-2)) {
      addZoneLine(zone.low, "rgba(167,139,250,0.55)", 3, "FVG");
      addZoneLine(zone.high, "rgba(167,139,250,0.55)", 3, "FVG");
    }
  }
}

function renderChart(data) {
  if (!state.chart || !data.candles || !data.candles.length) return;
  const sameTf = state.chartTf === data.timeframe;
  const previousRange = sameTf ? state.chart.timeScale().getVisibleLogicalRange() : null;
  const previousLength = state.candleCount || 0;
  const lastCandle = data.candles[data.candles.length - 1];
  const candleChanged =
    !sameTf ||
    !state.lastCandle ||
    state.lastCandle.time !== lastCandle.time ||
    state.lastCandle.close !== lastCandle.close ||
    previousLength !== data.candles.length;

  $("chart-empty").classList.add("hide");

  if (candleChanged) {
    state.candleSeries.setData(data.candles);
    state.volumeSeries.setData(
      data.candles.map((c) => ({
        time: c.time,
        value: c.volume,
        color: c.close >= c.open ? "rgba(46,229,157,0.34)" : "rgba(255,93,115,0.34)",
      }))
    );
    for (const key of ["ema21", "ema50", "ema200", "vwap"]) {
      const line = (data.overlays || {})[key];
      if (line && line.length) state.overlays[key].setData(line);
    }
    state.lastCandle = lastCandle;
    updateHud(lastCandle, lastCandle.time, true);
  }

  applyChartAnnotations(data);

  if (!sameTf) {
    const count = Math.min(160, data.candles.length);
    state.chart.timeScale().setVisibleLogicalRange({
      from: data.candles.length - count,
      to: data.candles.length + 3,
    });
  } else if (previousRange && data.candles.length > previousLength) {
    const added = data.candles.length - previousLength;
    state.chart.timeScale().setVisibleLogicalRange({
      from: previousRange.from + added,
      to: previousRange.to + added,
    });
  }

  state.chartTf = data.timeframe;
  state.candleCount = data.candles.length;

  renderRangeRail(data);
  renderSparkline(data.candles.slice(-40));
}

function renderRangeRail(data) {
  const r = data.structure?.range;
  const profile = data.auction?.profile || {};
  const viz = $("rail-viz");
  const stats = $("rail-stats");
  if (!viz || !stats || !r || !r.high || r.high <= r.low) return;

  const pct = Math.max(0, Math.min(100, Number(r.position_pct || 50)));
  const yFromVal = (v) => {
    const frac = (Number(v) - r.low) / (r.high - r.low);
    return Math.max(4, Math.min(216, 220 - frac * 220));
  };
  const spotY = yFromVal(data.price);
  const vahY = profile.vah ? yFromVal(profile.vah) : null;
  const valY = profile.val ? yFromVal(profile.val) : null;
  const pocY = profile.poc ? yFromVal(profile.poc) : null;

  viz.innerHTML = `
    <svg viewBox="0 0 74 224" width="74" height="224" aria-label="Dealing range gauge">
      <defs>
        <linearGradient id="rangeGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="rgba(255,93,115,0.45)"/>
          <stop offset="50%" stop-color="rgba(240,190,89,0.22)"/>
          <stop offset="100%" stop-color="rgba(46,229,157,0.45)"/>
        </linearGradient>
      </defs>
      <rect x="28" y="4" width="18" height="216" rx="6" fill="url(#rangeGrad)" stroke="rgba(148,175,214,0.2)"/>
      <line x1="22" y1="112" x2="52" y2="112" stroke="rgba(255,255,255,0.28)" stroke-dasharray="2 2"/>
      <text x="4" y="115" fill="#7d8b9e" font-size="8" font-family="JetBrains Mono">EQ</text>
      ${vahY != null && valY != null ? `<rect x="30" y="${Math.min(vahY, valY)}" width="14" height="${Math.max(4, Math.abs(valY - vahY))}" fill="rgba(88,176,255,0.28)" rx="2"/>` : ""}
      ${pocY != null ? `<line x1="24" y1="${pocY}" x2="50" y2="${pocY}" stroke="#58b0ff" stroke-width="2"/><text x="53" y="${pocY + 3}" fill="#58b0ff" font-size="7.5" font-family="JetBrains Mono">POC</text>` : ""}
      <circle cx="37" cy="${spotY}" r="5.5" fill="#f0be59" stroke="#05070b" stroke-width="1.5"/>
      <text x="52" y="${spotY + 3}" fill="#f0be59" font-size="8" font-family="JetBrains Mono" font-weight="700">${pct.toFixed(0)}%</text>
    </svg>
  `;

  stats.innerHTML = `
    <div class="rail-stat"><span>HI</span><b>${price(r.high)}</b></div>
    <div class="rail-stat"><span>EQ</span><b>${price(r.equilibrium)}</b></div>
    <div class="rail-stat"><span>LO</span><b>${price(r.low)}</b></div>
    <div class="rail-stat"><span>ZONE</span><b class="${r.zone === "premium" ? "down" : r.zone === "discount" ? "up" : "gold"}">${esc(r.zone)}</b></div>
  `;
}

function renderSparkline(candles) {
  const svg = $("q-spark");
  if (!svg || !candles || candles.length < 4) return;
  const closes = candles.map((c) => c.close);
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = Math.max(max - min, 1e-6);
  const w = 110, h = 26;
  const pts = closes.map((v, i) => {
    const x = (i / (closes.length - 1)) * w;
    const y = h - 3 - ((v - min) / span) * (h - 6);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const up = closes[closes.length - 1] >= closes[0];
  const color = up ? "#2ee59d" : "#ff5d73";
  const lastPt = pts[pts.length - 1].split(",");
  svg.innerHTML = `
    <defs>
      <linearGradient id="sparkFill" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${color}" stop-opacity="0.32"/>
        <stop offset="100%" stop-color="${color}" stop-opacity="0"/>
      </linearGradient>
    </defs>
    <polygon points="0,${h} ${pts.join(" ")} ${w},${h}" fill="url(#sparkFill)"/>
    <polyline points="${pts.join(" ")}" fill="none" stroke="${color}" stroke-width="1.5" stroke-linejoin="round"/>
    <circle cx="${lastPt[0]}" cy="${lastPt[1]}" r="2.5" fill="${color}"/>
  `;
}

function pickLevels(data) {
  const all = (data.levels?.all || []).filter((l) => Math.abs(l.distance_pct) <= 5);
  const nearest = [data.levels?.nearest_resistance, data.levels?.nearest_support]
    .filter(Boolean)
    .filter((l) => Math.abs(l.distance_pct) <= 5);
  const ranked = [...all].sort((a, b) => {
    if (b.priority !== a.priority) return b.priority - a.priority;
    return Math.abs(a.distance_pct) - Math.abs(b.distance_pct);
  });
  const out = [];
  const seen = new Set();
  for (const level of [...nearest, ...ranked]) {
    const key = Math.round(level.price * 2) / 2;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(level);
    if (out.length >= 11) break;
  }
  return out;
}

function shortLabel(label) {
  return String(label || "")
    .replace("Value area high", "VAH")
    .replace("Value area low", "VAL")
    .replace("Prior day high", "PDH")
    .replace("Prior day low", "PDL")
    .replace("Prior week high", "PWH")
    .replace("Prior week low", "PWL")
    .replace(" round", "");
}

/* ------------------------------------------------------------------ header */
function flashPrice(newVal) {
  const el = $("q-price");
  const badge = $("q-flash");
  if (!el || !Number.isFinite(Number(newVal))) return;
  const val = Number(newVal);
  if (state.lastPrice != null && val !== state.lastPrice) {
    const diff = val - state.lastPrice;
    const up = diff > 0;
    el.classList.remove("flash-up", "flash-down");
    void el.offsetWidth;
    el.classList.add(up ? "flash-up" : "flash-down");
    clearTimeout(el._ft);
    el._ft = setTimeout(() => el.classList.remove("flash-up", "flash-down"), 380);
    if (badge) {
      badge.textContent = `${up ? "▲" : "▼"} ${Math.abs(diff).toFixed(1)}`;
      badge.className = `tick-flash show ${up ? "up" : "down"}`;
      clearTimeout(badge._ft);
      badge._ft = setTimeout(() => badge.classList.remove("show"), 950);
    }
  }
  state.lastPrice = val;
  el.textContent = price(val);
}

function renderHeader(data) {
  const chg = data.change_24h_pct;
  flashPrice(data.price);
  const change = $("q-change");
  change.textContent = `${signed(chg)} 24h`;
  change.className = `chg ${dirClass(chg)}`;
  $("q-mark").textContent = `mark ${price(data.positioning?.mark_price)}`;
  $("q-spot").textContent = `spot ${price(data.positioning?.spot_price)}`;

  const regime = data.regime || "—";
  const bias = data.bias || "neutral";
  $("t-regime").textContent = regime;
  $("t-bias").textContent = bias.toUpperCase();
  $("t-bias").className = dirClass(bias);
  $("t-score").textContent = signed(data.score, 1, "");
  $("t-score").className = dirClass(data.score);
  $("t-conf").textContent = `${num(data.confidence, 0)} / 100`;
  $("t-conf").className = "gold";

  const risk = Number(data.trap?.risk_score || 0);
  $("t-trap").textContent = `${risk} · ${data.trap?.risk_label || "—"}`;
  $("t-trap").className = risk >= 65 ? "down" : risk >= 40 ? "gold" : "up";

  const oi = data.positioning?.oi_change_6h_pct;
  $("t-oi").textContent = oi == null ? "—" : signed(oi);
  $("t-oi").className = dirClass(oi);

  // funding_rate_pct is already expressed in percent (e.g. -0.000648 -> -0.0006% -> * 1095 = -0.71% APR)
  const funding = data.positioning?.funding_rate_pct;
  $("t-funding").textContent = funding == null ? "—" : `${Number(funding).toFixed(4)}%`;
  $("t-funding").className = funding > 0.015 ? "down" : funding < -0.015 ? "up" : "";

  $("t-risk").textContent = `${data.cross_asset?.risk_regime || "—"} (${data.cross_asset?.risk_score ?? "—"})`;
  $("t-risk").className = data.cross_asset?.risk_regime === "risk-on" ? "up" : data.cross_asset?.risk_regime === "risk-off" ? "down" : "gold";

  $("t-session").textContent = data.session_stats?.current || data.cross_asset?.session?.name || "—";

  const score = Number(data.data_quality?.score ?? 0);
  const dot = $("dq-dot");
  const text = $("dq-text");
  dot.className = `dot ${score >= 85 ? "ok" : score >= 60 ? "warn" : "bad"}`;
  text.textContent = `feed ${score}% · ${data.data_quality?.stale ? "stale" : "ok"}`;
  $("dq-pill").title = (data.data_quality?.errors || []).join("\n") || "All primary feeds healthy.";

  $("chart-sub").textContent = `BTCUSD perpetual · ${TF_LABEL[data.timeframe] || data.timeframe} · ${data.candles.length} bars · tape, L2 book & derivatives fused`;
  $("ws-updated").textContent = `Snapshot ${clock(data.generated_at)} · ${TF_LABEL[data.timeframe] || data.timeframe}`;
}

/* ------------------------------------------------------------------ decision & SVG dial */
function renderConfluenceDial(score, conf, bias) {
  const wrap = $("confluence-dial");
  if (!wrap) return;
  const clamped = Math.max(-100, Math.min(100, Number(score || 0)));
  const angle = (clamped / 100) * 110; // -110deg to +110deg
  const rad = ((angle - 90) * Math.PI) / 180;
  const cx = 63, cy = 62, r = 46;
  const nx = cx + Math.cos(rad) * (r - 9);
  const ny = cy + Math.sin(rad) * (r - 9);
  const col = bias === "bullish" ? "#2ee59d" : bias === "bearish" ? "#ff5d73" : "#f5a647";
  const confFrac = Math.max(0, Math.min(1, Number(conf || 0) / 100));
  const arcLen = 2 * Math.PI * 35;

  wrap.innerHTML = `
    <svg viewBox="0 0 126 112" width="126" height="112">
      <defs>
        <linearGradient id="dialArc" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#ff5d73"/>
          <stop offset="50%" stop-color="#f5a647"/>
          <stop offset="100%" stop-color="#2ee59d"/>
        </linearGradient>
      </defs>
      <path d="M 19 82 A 46 46 0 1 1 107 82" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="7" stroke-linecap="round"/>
      <path d="M 19 82 A 46 46 0 1 1 107 82" fill="none" stroke="url(#dialArc)" stroke-width="7" stroke-linecap="round" opacity="0.85"/>
      <circle cx="${cx}" cy="${cy}" r="35" fill="none" stroke="rgba(240,190,89,0.12)" stroke-width="2"/>
      <circle cx="${cx}" cy="${cy}" r="35" fill="none" stroke="#f0be59" stroke-width="2"
        stroke-dasharray="${(arcLen * confFrac).toFixed(1)} ${arcLen.toFixed(1)}"
        transform="rotate(-90 ${cx} ${cy})" opacity="0.75"/>
      <line x1="${cx}" y1="${cy}" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="${col}" stroke-width="2.5" stroke-linecap="round"/>
      <circle cx="${cx}" cy="${cy}" r="4.5" fill="${col}"/>
      <text x="${cx}" y="83" text-anchor="middle" fill="${col}" font-family="JetBrains Mono" font-size="18" font-weight="700">${signed(clamped, 1, "")}</text>
      <text x="${cx}" y="97" text-anchor="middle" fill="#7d8b9e" font-family="JetBrains Mono" font-size="8.5" letter-spacing="1">CONFLUENCE</text>
    </svg>
  `;
}

function renderDecision(data) {
  const f = data.forward || {};
  const bias = data.bias || "neutral";
  const scoreClass = dirClass(bias);
  const conf = Number(data.confidence || 0);

  renderConfluenceDial(data.score, conf, bias);

  $("d-bias").textContent = `${bias} bias`;
  $("d-bias").className = `bias-big ${scoreClass}`;
  $("decision-tag").textContent = data.regime || "—";

  $("d-conf").textContent = `${conf.toFixed(0)}/100 · ${data.confidence_label || ""}`;
  $("d-conf-bar").style.width = `${Math.max(0, Math.min(100, conf))}%`;
  $("d-conf-note").textContent =
    conf >= 70 ? "Multiple independent engines agree. Still probabilistic." :
    conf >= 52 ? "Mixed signal alignment across feeds. Size accordingly." :
    "Low-conviction tape: treat levels as provisional.";

  const segs = [
    { key: "up", label: "UP", value: Number(f.p_up || 0) },
    { key: "flat", label: "RANGE", value: Number(f.p_range || 0) },
    { key: "down", label: "DOWN", value: Number(f.p_down || 0) },
  ];
  $("prob-bar").innerHTML = segs
    .map((s) => `<div class="prob-seg ${s.key}" style="width:${s.value}%">${s.value >= 12 ? s.value.toFixed(1) + "%" : ""}</div>`)
    .join("");
  $("prob-legend").innerHTML = segs
    .map((s) => `<span><i style="background:${s.key === "up" ? "#2ee59d" : s.key === "flat" ? "#6f7d90" : "#ff5d73"}"></i>${s.label} ${s.value.toFixed(1)}%</span>`)
    .join("");
  $("d-horizon").textContent = f.horizon_label || "";

  $("d-best").textContent = f.structure_label || f.best_label || "—";
  $("d-best").title = f.best_label || "";
  $("d-confirm").textContent = f.confirm || "";
  $("d-trigger").textContent = price(f.trigger);
  $("d-inv-long").textContent = price(f.invalidation_long);
  $("d-inv-short").textContent = price(f.invalidation_short);
  $("d-exp").textContent = `${price(f.expected_low)} – ${price(f.expected_high)} (${num(f.expected_move_pct, 2)}%)`;
  $("d-ev").textContent = f.ev_pct == null ? "—" : signed(f.ev_pct, 3);
  $("d-ev").className = f.ev_pct == null ? "" : dirClass(f.ev_pct);
  $("d-kelly").textContent = f.kelly_fraction_pct == null ? "—" : `${num(f.kelly_fraction_pct, 1)}%`;

  const scenarios = data.scenarios || [];
  if (state.selectedScenario >= scenarios.length) state.selectedScenario = 0;

  $("scenarios").innerHTML = scenarios
    .map((s, idx) => {
      const dir = dirClass(s.direction);
      const probText = Number.isFinite(Number(s.probability)) ? `${Number(s.probability).toFixed(1)}%` : "—";
      const targets = (s.targets || [])
        .map((t) => `<div class="tgt"><span>${esc(shortLabel(t.label))} ${price(t.price)}</span><span>${t.rr ? `${t.rr.toFixed(2)}R` : ""}</span></div>`)
        .join("");
      return `
        <div class="scenario ${s.type === "primary" ? "primary" : ""} ${idx === state.selectedScenario ? "selected" : ""}" data-sidx="${idx}">
          <h4><span>${esc(s.title)}</span><span class="${dir}">${probText}</span></h4>
          <div class="trig">${esc(s.trigger || "")}</div>
          <div class="inv">entry ${price(s.entry)} · invalid ${price(s.invalidation)}</div>
          <div class="targets">${targets}</div>
        </div>`;
    })
    .join("");

  $("scenarios").querySelectorAll(".scenario").forEach((card) => {
    card.addEventListener("click", () => {
      state.selectedScenario = Number(card.dataset.sidx || 0);
      $("scenarios").querySelectorAll(".scenario").forEach((c) => c.classList.remove("selected"));
      card.classList.add("selected");
      applyChartAnnotations(state.data);
      toast("Chart updated to selected scenario plan");
    });
  });

  $("tree").innerHTML = (f.tree || [])
    .map((item) => `
      <div class="tree-item">
        <span class="cond">${esc(item.condition)}</span>
        <span class="prob">${Number(item.probability).toFixed(1)}%</span>
        <span class="then">${esc(item.then)}</span>
      </div>`)
    .join("");
}

/* ------------------------------------------------------------------ quant & patterns */
function renderQuantAndPatterns(data) {
  const patTag = $("pat-tag");
  const list = $("pattern-list");
  if (!data.quant || !data.patterns) {
    $("q-wyckoff-tag").textContent = "data unavailable";
    $("q-wyckoff-note").textContent = "The analysis API did not return quant and pattern results; restart/update the backend.";
    $("quant-source-note").textContent = "No analysis data was received for this panel.";
    patTag.textContent = "API mismatch";
    patTag.className = "tag down";
    list.innerHTML = `<p class="note">Pattern results are missing from the server response. This is not a “no patterns found” result.</p>`;
    return;
  }
  const q = data.quant || {};
  const p = data.patterns || {};
  const wyckoff = q.wyckoff || {};
  $("q-wyckoff-tag").textContent = wyckoff.phase || "—";
  $("q-wyckoff-note").textContent = wyckoff.note || "Wyckoff phase from exchange OHLCV candles";

  const hurst = q.hurst;
  $("q-hurst").textContent = hurst == null ? "—" : `${num(hurst, 3)} · VR ${num(q.variance_ratio_5, 2)}`;
  $("q-hurst").className = hurst >= 0.56 ? "up" : hurst <= 0.44 ? "gold" : "";
  $("q-memory").textContent = q.memory_regime || "—";

  const vol = q.volatility || {};
  $("q-gk").textContent = vol.garman_klass == null ? "—" : `${num(vol.garman_klass, 1)}% (CC ${num(vol.close_to_close, 1)}%)`;
  $("q-chop").textContent = `CHOP ${num(q.choppiness, 1)} · KER ${num(q.efficiency_ratio, 2)}`;

  const kalman = q.kalman || {};
  const vb = q.vwap_bands || {};
  $("q-kalman").textContent = kalman.fair_value ? `${price(kalman.fair_value)} (${signed(kalman.velocity_bp, 1, "bp")})` : "—";
  $("q-vwapz").textContent = vb.z == null ? "—" : `VWAP ${signed(vb.z, 2, "σ")} · Kalman ${signed(kalman.z_stretch, 2, "σ")}`;

  const micro = q.microstructure || {};
  const sq = q.squeeze || {};
  $("q-vpin").textContent = micro.available ? `${num(micro.vpin, 2)} · λ ${signed(micro.kyle_lambda, 2, "")}` : "unavailable";
  $("q-vpin").className = micro.available && (micro.vpin >= 0.65 || micro.lambda_z >= 1.5) ? "gold" : "";
  const tapeLabel = micro.available ? `${micro.trades} trades / ${micro.vpin_buckets} buckets` : `${micro.trades || 0} trades · sample too small`;
  $("q-squeeze").textContent = `${sq.squeeze ? `SQUEEZE ON (${sq.ratio}×)` : `BB/KC ${num(sq.ratio, 2)}×`} · Entropy ${num(q.entropy, 2)} · ${tapeLabel}${micro.available ? ` · λz ${signed(micro.lambda_z, 2, "")}` : ""}`;

  const quality = data.data_quality || {};
  const observations = quality.observations || {};
  const methods = quality.methodology || {};
  $("quant-source-note").textContent =
    `${quality.candles || 0} ${data.timeframe || ""} exchange candles; ` +
    `${observations.trades || 0} signed exchange trades; ` +
    `VPIN/Kyle use the trade tape when sample is sufficient. ` +
    `${methods.vwap_bands || ""}; ${methods.bar_delta_and_cvd || ""}.`;

  const svgWrap = $("vwap-band-svg");
  if (svgWrap && vb.upper_2 > vb.lower_2) {
    const low = vb.lower_2, high = vb.upper_2, span = Math.max(high - low, 1e-6);
    const w = 320, h = 62, pad = 16;
    const mapX = (val) => pad + Math.max(0, Math.min(1, (val - low) / span)) * (w - pad * 2);
    const xSpot = mapX(data.price);
    const xVwap = mapX(vb.vwap);
    const xKal = kalman.fair_value ? mapX(kalman.fair_value) : xVwap;
    const xL1 = mapX(vb.lower_1), xU1 = mapX(vb.upper_1);
    svgWrap.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}">
        <rect x="${pad}" y="22" width="${w - pad * 2}" height="10" rx="5" fill="rgba(148,175,214,0.10)"/>
        <rect x="${xL1.toFixed(1)}" y="22" width="${Math.max(4, xU1 - xL1).toFixed(1)}" height="10" rx="3" fill="rgba(88,176,255,0.22)"/>
        <line x1="${xVwap.toFixed(1)}" y1="16" x2="${xVwap.toFixed(1)}" y2="38" stroke="#2ee59d" stroke-width="2" data-tip="VWAP ${price(vb.vwap)}"/>
        <line x1="${xKal.toFixed(1)}" y1="18" x2="${xKal.toFixed(1)}" y2="36" stroke="#a78bfa" stroke-width="1.8" stroke-dasharray="2 2" data-tip="Kalman Fair ${price(kalman.fair_value)}"/>
        <circle cx="${xSpot.toFixed(1)}" cy="27" r="5" fill="#f0be59" stroke="#05070b" stroke-width="1.5" data-tip="Spot ${price(data.price)} (${signed(vb.z, 2, "σ")})"/>
        <text x="${pad}" y="52" fill="#2ee59d" font-size="8" font-family="JetBrains Mono">-2σ ${price(low)}</text>
        <text x="${w / 2}" y="52" text-anchor="middle" fill="#8b9bb0" font-size="8" font-family="JetBrains Mono">VWAP ${price(vb.vwap)}</text>
        <text x="${w - pad}" y="52" text-anchor="end" fill="#ff5d73" font-size="8" font-family="JetBrains Mono">+2σ ${price(high)}</text>
      </svg>
    `;
    bindTooltips(svgWrap);
  }

  patTag.textContent = `${p.count ?? 0} active · ${p.bias || "neutral"}`;
  patTag.className = `tag ${dirClass(p.bias)}`;

  list.innerHTML = (p.active || [])
    .map((item) => `
      <div class="signal ${dirClass(item.direction)} ${item.target || item.invalidation ? "clickable" : ""}" data-target="${item.target || ""}" data-label="${esc(item.name)}" data-ts="${item.time || ""}">
        <div class="sig-head"><b>${esc(item.name)}</b><span class="sev">${item.strength ?? ""}</span></div>
        <p>${esc(item.detail || "")}</p>
        <span class="cat">${esc(item.category)}${item.target ? ` · T ${price(item.target)}` : ""}${item.invalidation ? ` · INV ${price(item.invalidation)}` : ""}</span>
      </div>`)
    .join("") || `<p class="note">No dominant candlestick or geometric BTC pattern on the current bar.</p>`;

  list.querySelectorAll(".signal").forEach((el) => {
    el.addEventListener("click", () => {
      if (el.dataset.ts) focusChartTime(Number(el.dataset.ts));
      if (el.dataset.target) focusChartPrice(Number(el.dataset.target), el.dataset.label);
    });
  });
}

/* ------------------------------------------------------------------ factor attribution & analogs */
function renderFactorsAndAnalogs(data) {
  const factors = [...(data.factors || [])].sort((a, b) => Math.abs(b.contribution) - Math.abs(a.contribution));
  const maxAbs = Math.max(0.08, ...factors.map((f) => Math.abs(Number(f.contribution || 0))));
  const wf = $("factor-waterfall");
  if (wf) {
    wf.innerHTML = factors.length
      ? factors
          .map((f) => {
            const c = Number(f.contribution || 0);
            const pct = Math.min(50, (Math.abs(c) / maxAbs) * 48);
            const pos = c >= 0;
            const left = pos ? 50 : 50 - pct;
            const tip = `<b>${esc(f.name)}</b><br/>Score: ${signed(f.score, 2, "")}<br/>Base wt: ${f.base_weight} · Adaptive: ${f.weight}×<br/>Contribution: ${signed(c * 100, 1, " pts")}<br/>${esc(f.note || "")}`;
            return `
              <div class="wf-row" data-tip="${esc(tip)}">
                <span class="wf-name">${esc(f.name)}</span>
                <div class="wf-track">
                  <div class="wf-center"></div>
                  <div class="wf-bar ${pos ? "pos" : "neg"}" style="left:${left.toFixed(1)}%;width:${pct.toFixed(1)}%"></div>
                </div>
                <span class="wf-contrib ${pos ? "up" : "down"}">${signed(c * 100, 1, "")}</span>
                <span class="wf-weight">${Number(f.weight || 1).toFixed(2)}×</span>
              </div>`;
          })
          .join("")
      : `<p class="note">Factor breakdown unavailable.</p>`;
    bindTooltips(wf);
  }

  const analog = data.analog || {};
  $("analog-tag").textContent = analog.samples ? `${analog.samples} analogs · ${analog.up_rate}% up` : "analogs warming";
  const env = $("analog-envelope");
  if (env) {
    env.innerHTML = analog.samples
      ? `
        <div class="analog-metric"><span>25th pct</span><b class="${dirClass(analog.p25_return_pct)}">${signed(analog.p25_return_pct, 2)}</b></div>
        <div class="analog-metric"><span>Median</span><b class="${dirClass(analog.median_return_pct)}">${signed(analog.median_return_pct, 2)}</b></div>
        <div class="analog-metric"><span>75th pct</span><b class="${dirClass(analog.p75_return_pct)}">${signed(analog.p75_return_pct, 2)}</b></div>`
      : `<div class="analog-metric" style="grid-column:span 3"><span>Status</span><b>Collecting history…</b></div>`;
  }
  const matches = analog.matches || [];
  $("analog-matches").innerHTML = matches.length
    ? matches
        .map((m) => `
          <div class="analog-match">
            <span>${shortDate(m.time)}</span>
            <span>d=${num(m.distance, 2)}</span>
            <b class="${dirClass(m.forward_return_pct)}">${signed(m.forward_return_pct, 2)}</b>
          </div>`)
        .join("")
    : `<p class="note">No nearest-neighbor matches resolved yet.</p>`;
  $("analog-note").textContent = analog.note || "—";
}

/* ------------------------------------------------------------------ levels & zones */
function renderLevels(data) {
  const levels = data.levels || {};
  const build = (items, side) =>
    (items || [])
      .filter((level) => Math.abs(level.distance_pct) <= 8)
      .slice(0, 7)
      .map((level) => `
        <div class="lvl ${level.priority >= 5 ? "hot" : ""}" data-price="${level.price}" data-label="${esc(shortLabel(level.label))}">
          <span class="price">${price(level.price)}</span>
          <span class="dist">${signed(level.distance_pct)}</span>
          <span class="name">${esc(level.label)}</span>
          <span class="dist">${level.kind}</span>
          <span class="note">${esc(level.note || "")}</span>
        </div>`)
      .join("") || `<p class="note">No ${side} levels mapped.</p>`;

  $("levels-above").innerHTML = build(levels.above, "resistance");
  $("levels-below").innerHTML = build(levels.below, "support");

  document.querySelectorAll(".lvl[data-price]").forEach((row) => {
    row.addEventListener("click", () => focusChartPrice(row.dataset.price, row.dataset.label));
  });

  const dw = levels.day_week || {};
  $("levels-sub").textContent = dw.prior_day
    ? `Prior day ${dw.prior_day} · PDH ${price(dw.pdh)} / PDL ${price(dw.pdl)} · click to mark`
    : "Nearest first · click to mark on chart";

  const obs = (data.structure?.order_blocks || []).slice(-3).map((z) => `
    <span class="zone-chip ${z.kind === "bullish" ? "bull" : "bear"}" data-price="${(z.low + z.high) / 2}" data-label="${z.kind === "bullish" ? "Bull OB" : "Bear OB"}">
      ${z.kind === "bullish" ? "Bull OB" : "Bear OB"} ${price(z.low)}–${price(z.high)}
    </span>`);
  const fvgs = (data.structure?.fvgs || []).slice(-3).map((z) => `
    <span class="zone-chip fvg" data-price="${(z.low + z.high) / 2}" data-label="FVG">
      FVG ${price(z.low)}–${price(z.high)} (${num(z.fill_pct, 0)}%)
    </span>`);
  $("zones-strip").innerHTML = [...obs, ...fvgs].join("");
  $("zones-strip").querySelectorAll(".zone-chip").forEach((chip) => {
    chip.addEventListener("click", () => focusChartPrice(chip.dataset.price, chip.dataset.label));
  });

  const sessions = levels.sessions || {};
  const chips = Object.values(sessions)
    .map((s) => `<span class="session-chip">${esc(s.name)} H <b>${price(s.high)}</b> L <b>${price(s.low)}</b></span>`)
    .join("");
  const rounds = (levels.round_numbers || []).slice(0, 3)
    .map((r) => `<span class="session-chip">ROUND <b>${price(r.price)}</b></span>`)
    .join("");
  $("session-strip").innerHTML = chips + rounds;
}

/* ------------------------------------------------------------------ SVG: Depth & Profile */
function renderDepthSvg(bookData, orderflowBook) {
  const wrap = $("depth-svg-wrap");
  if (!wrap) return;
  const book = state.liveBook && state.liveBook.bids?.length && state.liveBook.asks?.length
    ? state.liveBook
    : null;
  const bids = book ? book.bids : [];
  const asks = book ? book.asks : [];
  const slip = orderflowBook?.slippage_bp || {};

  if ($("slippage-strip")) {
    $("slippage-strip").innerHTML = orderflowBook?.slippage_bp
      ? `
        <div class="slip-pill"><span>Buy 1M</span><b>${num(slip.buy_1m, 1)}bp</b></div>
        <div class="slip-pill"><span>Sell 1M</span><b>${num(slip.sell_1m, 1)}bp</b></div>
        <div class="slip-pill"><span>Buy 5M</span><b>${num(slip.buy_5m, 1)}bp</b></div>
        <div class="slip-pill"><span>Sell 5M</span><b>${num(slip.sell_5m, 1)}bp</b></div>`
      : `<div class="slip-pill" style="grid-column:span 2"><span>Depth bands</span><b>${bookData?.spread_bp ? `${num(bookData.spread_bp, 2)}bp spread` : "awaiting L2"}</b></div>`;
  }

  if (!bids.length || !asks.length) {
    // Fallback: draw depth bands from REST orderflow.book.depth
    const depth = orderflowBook?.depth || bookData?.depth;
    if (!depth) {
      wrap.innerHTML = `<p class="note">L2 depth stream warming up…</p>`;
      return;
    }
    const keys = Object.keys(depth);
    const maxVal = Math.max(1, ...keys.flatMap((k) => [depth[k].bid || 0, depth[k].ask || 0]));
    const w = 260, h = 112;
    const rowH = 20;
    const bars = keys.map((k, i) => {
      const y = 12 + i * (rowH + 4);
      const bw = ((depth[k].bid || 0) / maxVal) * 100;
      const aw = ((depth[k].ask || 0) / maxVal) * 100;
      return `
        <text x="130" y="${y + 13}" text-anchor="middle" fill="#7d8b9e" font-size="8.5" font-family="JetBrains Mono">${esc(k)}</text>
        <rect x="${108 - bw}" y="${y + 2}" width="${bw}" height="14" rx="2" fill="rgba(46,229,157,0.65)" data-tip="${esc(k)} Bids: ${money(depth[k].bid)}"/>
        <rect x="152" y="${y + 2}" width="${aw}" height="14" rx="2" fill="rgba(255,93,115,0.65)" data-tip="${esc(k)} Asks: ${money(depth[k].ask)}"/>
      `;
    }).join("");
    wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}">${bars}</svg>`;
    bindTooltips(wrap);
    return;
  }

  const bestBid = Number(bids[0].price);
  const bestAsk = Number(asks[0].price);
  const mid = (bestBid + bestAsk) / 2;
  const band = mid * 0.008;

  const bidPts = [];
  let cumBid = 0;
  for (const l of bids) {
    const p = Number(l.price);
    if (mid - p > band) break;
    cumBid += p * Number(l.size) * 0.001;
    bidPts.push({ p, cum: cumBid });
  }
  const askPts = [];
  let cumAsk = 0;
  for (const l of asks) {
    const p = Number(l.price);
    if (p - mid > band) break;
    cumAsk += p * Number(l.size) * 0.001;
    askPts.push({ p, cum: cumAsk });
  }

  const maxCum = Math.max(1, cumBid, cumAsk);
  const w = 260, h = 118, padB = 18;
  const mapX = (p) => ((p - (mid - band)) / (2 * band)) * w;
  const mapY = (c) => h - padB - (c / maxCum) * (h - padB - 10);

  const bidPoly = bidPts.length
    ? `${mapX(bidPts[0].p).toFixed(1)},${h - padB} ` +
      bidPts.map((pt) => `${mapX(pt.p).toFixed(1)},${mapY(pt.cum).toFixed(1)}`).join(" ") +
      ` ${mapX(bidPts[bidPts.length - 1].p).toFixed(1)},${h - padB}`
    : "";
  const askPoly = askPts.length
    ? `${mapX(askPts[0].p).toFixed(1)},${h - padB} ` +
      askPts.map((pt) => `${mapX(pt.p).toFixed(1)},${mapY(pt.cum).toFixed(1)}`).join(" ") +
      ` ${mapX(askPts[askPts.length - 1].p).toFixed(1)},${h - padB}`
    : "";

  wrap.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}">
      <line x1="${w / 2}" y1="4" x2="${w / 2}" y2="${h - padB}" stroke="rgba(240,190,89,0.55)" stroke-dasharray="2 2"/>
      ${bidPoly ? `<polygon points="${bidPoly}" fill="rgba(46,229,157,0.28)" stroke="#2ee59d" stroke-width="1.4" data-tip="Bid depth ±0.8%: ${money(cumBid)}"/>` : ""}
      ${askPoly ? `<polygon points="${askPoly}" fill="rgba(255,93,115,0.28)" stroke="#ff5d73" stroke-width="1.4" data-tip="Ask depth ±0.8%: ${money(cumAsk)}"/>` : ""}
      <text x="4" y="${h - 4}" fill="#2ee59d" font-size="8.5" font-family="JetBrains Mono">${price(mid - band)}</text>
      <text x="${w / 2}" y="${h - 4}" text-anchor="middle" fill="#f0be59" font-size="8.5" font-family="JetBrains Mono">${price(mid)}</text>
      <text x="${w - 4}" y="${h - 4}" text-anchor="end" fill="#ff5d73" font-size="8.5" font-family="JetBrains Mono">${price(mid + band)}</text>
    </svg>
  `;
  bindTooltips(wrap);
}

function renderProfileSvg(profile, footprint) {
  const wrap = $("profile-svg-wrap");
  if (!wrap) return;
  const fpBins = footprint?.bins || [];
  const vpBins = profile?.bins || [];
  const useFootprint = fpBins.length >= 6;
  const rows = useFootprint ? fpBins.slice(-18).reverse() : vpBins.filter((_, i) => i % 2 === 0).slice(0, 18);

  if (!rows.length) {
    wrap.innerHTML = `<p class="note">Profile histogram unavailable.</p>`;
    return;
  }

  const w = 260, h = 136;
  const rowH = Math.floor((h - 14) / rows.length);

  if (useFootprint) {
    const maxTot = Math.max(1, ...rows.map((r) => r.total || 1));
    const bars = rows.map((r, i) => {
      const y = 4 + i * rowH;
      const bw = ((r.buy || 0) / maxTot) * 86;
      const sw = ((r.sell || 0) / maxTot) * 86;
      const isPoc = Math.abs(r.mid - Number(footprint.poc || 0)) < 1;
      const tip = `${price(r.mid)} · Buy ${money(r.buy)} / Sell ${money(r.sell)} · Δ ${signed(r.delta_pct, 1)}`;
      return `
        <g data-tip="${esc(tip)}">
          <rect x="0" y="${y}" width="${w}" height="${rowH}" fill="transparent"/>
          <rect x="${132 - sw}" y="${y + 1}" width="${sw}" height="${Math.max(3, rowH - 2)}" rx="1" fill="rgba(255,93,115,0.75)"/>
          <rect x="134" y="${y + 1}" width="${bw}" height="${Math.max(3, rowH - 2)}" rx="1" fill="rgba(46,229,157,0.75)"/>
          <text x="4" y="${y + rowH - 2}" fill="${isPoc ? "#f0be59" : "#7d8b9e"}" font-size="7.5" font-family="JetBrains Mono">${price(r.mid)}</text>
        </g>`;
    }).join("");
    wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}">${bars}</svg>`;
  } else {
    const maxVol = Math.max(1, ...rows.map((r) => r.volume || 1));
    const bars = rows.map((r, i) => {
      const y = 4 + i * rowH;
      const bw = ((r.volume || 0) / maxVol) * 180;
      const col = r.is_poc ? "#f0be59" : r.in_value_area ? "rgba(88,176,255,0.72)" : "rgba(125,139,158,0.35)";
      const tip = `${price(r.price)} · Vol ${num(r.volume, 0)} (${num(r.pct, 1)}%)`;
      return `
        <g data-tip="${esc(tip)}">
          <rect x="64" y="${y + 1}" width="${bw}" height="${Math.max(3, rowH - 2)}" rx="1.5" fill="${col}"/>
          <text x="4" y="${y + rowH - 2}" fill="${r.is_poc ? "#f0be59" : "#7d8b9e"}" font-size="7.5" font-family="JetBrains Mono">${price(r.price)}</text>
        </g>`;
    }).join("");
    wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}">${bars}</svg>`;
  }
  bindTooltips(wrap);
}

/* ------------------------------------------------------------------ order flow */
function updateTakerPressure(buyNotional, sellNotional) {
  const total = buyNotional + sellNotional;
  const buyPct = total ? (buyNotional / total) * 100 : 50;
  const sellPct = 100 - buyPct;
  $("f-pressure-buy").style.width = `${buyPct.toFixed(1)}%`;
  $("f-pressure-sell").style.width = `${sellPct.toFixed(1)}%`;
  $("f-buy-label").textContent = `Buy ${money(buyNotional)} (${buyPct.toFixed(0)}%)`;
  $("f-sell-label").textContent = `Sell ${money(sellNotional)} (${sellPct.toFixed(0)}%)`;
  $("f-delta-center").textContent = `Net ${money(buyNotional - sellNotional)}`;
}

function renderFlow(data) {
  const auction = data.auction || {};
  const trades = auction.trades || {};
  const book = auction.orderbook || {};
  const profile = auction.profile || {};
  const flow = data.orderflow || {};
  const flowTape = flow.tape || trades;
  const flowCvd = flow.cvd || {};
  const depth = flow.book || book;
  const footprint = flow.footprint || {};

  const delta = Number(trades.delta_pct ?? 0);
  $("f-delta").textContent = trades.available ? signed(delta, 1) : "—";
  $("f-delta").className = dirClass(delta);
  $("f-delta-note").textContent = trades.available ? `${trades.dominant} · ${money(trades.delta_notional)}` : "tape unavailable";

  if (trades.available) {
    updateTakerPressure(Number(trades.buy_notional || 0), Number(trades.sell_notional || 0));
  }

  $("f-buyratio").textContent = trades.available ? `${num(trades.buy_ratio, 1)}%` : "—";
  $("f-prints").textContent = trades.available ? `${trades.trades} prints / ${trades.window_seconds}s` : "—";

  const cvd = Number(auction.cvd_slope_20 ?? 0);
  $("f-cvd").textContent = signed(cvd, 1, "");
  $("f-cvd").className = dirClass(cvd);
  $("f-absorb").textContent = auction.absorption ? "passive absorption active" : "no absorption signature";

  const imb = Number(book.imbalance ?? 0);
  $("f-imbalance").textContent = signed(imb, 1);
  $("f-imbalance").className = dirClass(imb);
  $("f-spread").textContent = `${num(book.spread_bp, 2)}bp spread`;

  $("f-volz").textContent = num(auction.volume_z, 2);
  $("f-volz").className = Number(auction.volume_z) > 1.2 ? "up" : Number(auction.volume_z) < -0.8 ? "down" : "";
  $("f-rvol").textContent = `${num(auction.relative_volume, 2)}× median volume`;

  $("f-poc").textContent = price(profile.poc);
  $("f-value").textContent = `${price(profile.val)} – ${price(profile.vah)}`;

  const blockShare = Number(flowTape.block_share_pct ?? 0);
  const blockDelta = Number(flowTape.block_delta_pct ?? 0);
  $("f-blocks").textContent = flowTape.available ? `${num(blockShare, 1)}%` : "—";
  $("f-blocks").className = blockShare > 0 ? dirClass(blockDelta) : "";
  $("f-blocks-note").textContent = flowTape.available
    ? blockShare > 0
      ? `${flowTape.block_side} · ${signed(blockDelta, 1)} net`
      : "no block prints in window"
    : "tape unavailable";

  const divergence = flowCvd.active_divergence || "none";
  $("f-divergence").textContent = divergence === "none" ? "none" : divergence;
  $("f-divergence").className = divergence === "bullish" ? "up" : divergence === "bearish" ? "down" : "";
  $("f-divergence-note").textContent =
    divergence === "none"
      ? `delta z ${signed(flowCvd.delta_z, 2, "")}`
      : `${(flowCvd.active_windows || []).join("/")}-bar · delta z ${signed(flowCvd.delta_z, 2, "")}`;

  const thin = depth.thin_side || "balanced";
  const slip = depth.slippage_bp || {};
  $("f-liquidity").textContent = thin === "balanced" ? "balanced" : `${thin} thin`;
  $("f-liquidity").className = thin === "ask" ? "up" : thin === "bid" ? "down" : "";
  $("f-liquidity-note").textContent =
    thin === "balanced"
      ? `${num(depth.spread_bp, 2)}bp spread`
      : `1M slip ${num(thin === "ask" ? slip.buy_1m : slip.sell_1m, 1)}bp`;

  const absorption = footprint.absorption || "none";
  $("f-footprint").textContent = absorption === "none" ? "balanced" : absorption.replace(" absorption", "");
  $("f-footprint").className = absorption === "bid absorption" ? "up" : absorption === "ask absorption" ? "down" : "";
  $("f-footprint-note").textContent = footprint.poc
    ? `POC ${price(footprint.poc)} · ${num(footprint.poc_share_pct, 0)}% share`
    : "no footprint";

  renderDepthSvg(book, flow.book);
  renderProfileSvg(profile, footprint);

  $("flow-signals").innerHTML = (flow.signals || [])
    .slice(0, 6)
    .map((signal) => `
      <div class="signal ${dirClass(signal.direction)} ${signal.price ? "clickable" : ""}" ${signal.price ? `data-price="${signal.price}" data-label="${esc(signal.category)}"` : ""}>
        <div class="sig-head"><b>${esc(signal.name)}</b><span class="sev">${signal.strength ?? ""}</span></div>
        <p>${esc(signal.evidence)}</p>
        <span class="cat">${esc(signal.category)}</span>
      </div>`)
    .join("") || `<p class="note">No decisive order-flow footprint in the current window.</p>`;

  $("flow-signals").querySelectorAll(".signal.clickable").forEach((el) => {
    el.addEventListener("click", () => focusChartPrice(el.dataset.price, el.dataset.label));
  });

  if (!state.liveBook) {
    $("walls").innerHTML = (book.walls || [])
      .slice(0, 6)
      .map((wall) => `
        <div class="wall">
          <span class="side ${wall.side}">${wall.side}</span>
          <span class="notional">${money(wall.notional)} @ ${price(wall.price)}</span>
          <span class="dist">${signed(wall.distance_pct)}</span>
        </div>`)
      .join("") || `<p class="note">No outsized book walls inside 1%.</p>`;
  }

  if (!state.liveTrades.length) {
    $("prints").innerHTML = (trades.large_prints || [])
      .slice(0, 8)
      .map((print) => `
        <div class="print">
          <span class="tap ${print.side}">${print.side}</span>
          <span>${price(print.price)} · ${num(print.size, 0)} @ ${money(print.notional)}</span>
          <span class="when">${clock(print.time)}</span>
        </div>`)
      .join("") || `<p class="note">No large prints in the current tape window.</p>`;
  }

  const box = $("divergence");
  const div = auction.divergence || "none";
  if (div && div !== "none") {
    box.className = "divergence warn";
    box.textContent = `Candle-flow proxy divergence: ${div.replace(/_/g, " ")}. Confirm with signed trade-tape delta before treating this as order flow.`;
  } else {
    box.className = "divergence";
    box.textContent = `Candle-flow proxy ${signed(auction.cvd, 0, "")} across the loaded history. ${auction.expansion ? "Range expansion active." : "Auction is balanced / rotational."}`;
  }

  $("flow-tag").textContent = trades.available ? "live tape" : "degraded";
}

/* ------------------------------------------------------------------ trap radar */
function renderTrapRadarSvg(risk, bias, count) {
  const wrap = $("trap-radar-svg");
  if (!wrap) return;
  const col = risk >= 65 ? "#ff5d73" : risk >= 40 ? "#f5a647" : "#2ee59d";
  const r = 10 + (risk / 100) * 42;
  const activeSweep = risk >= 35
    ? `<g class="radar-sweep"><path d="M60 60 L60 10 A50 50 0 0 1 103 35 Z" fill="${col}" opacity="0.22"/></g>`
    : "";
  wrap.innerHTML = `
    <svg viewBox="0 0 120 120" width="120" height="120">
      <circle cx="60" cy="60" r="50" fill="rgba(7,11,17,0.8)" stroke="rgba(148,175,214,0.16)" stroke-width="1"/>
      <circle cx="60" cy="60" r="34" fill="none" stroke="rgba(148,175,214,0.12)" stroke-dasharray="2 3"/>
      <circle cx="60" cy="60" r="18" fill="none" stroke="rgba(148,175,214,0.12)"/>
      <line x1="10" y1="60" x2="110" y2="60" stroke="rgba(148,175,214,0.1)"/>
      <line x1="60" y1="10" x2="60" y2="110" stroke="rgba(148,175,214,0.1)"/>
      ${activeSweep}
      <circle cx="60" cy="60" r="${r.toFixed(1)}" fill="${col}" opacity="0.16" stroke="${col}" stroke-width="1.5"/>
      <text x="60" y="64" text-anchor="middle" fill="${col}" font-family="JetBrains Mono" font-size="16" font-weight="700">${risk}</text>
      <text x="60" y="76" text-anchor="middle" fill="#8b9bb0" font-family="JetBrains Mono" font-size="8">${count} SIGS</text>
    </svg>
  `;
}

function renderTrap(data) {
  const trap = data.trap || {};
  const risk = Number(trap.risk_score || 0);
  const badge = $("trap-badge");
  badge.textContent = `${trap.risk_label || "contained"} · ${risk}/100`;
  badge.className = `risk-badge ${risk >= 65 ? "high" : risk >= 40 ? "med" : "low"}`;

  renderTrapRadarSvg(risk, trap.bias, trap.count ?? 0);

  $("trap-gauge").style.width = `${Math.min(100, risk)}%`;
  $("trap-score").textContent = String(risk);
  $("trap-narrative").textContent = trap.narrative || "—";
  $("trap-posture").textContent = trap.posture || "—";
  $("trap-side").textContent = trap.threatened_side || "—";
  $("trap-count").textContent = String(trap.count ?? 0);
  $("trap-corr").textContent = `${trap.corroboration ?? 0}%`;

  $("trap-list").innerHTML = (trap.active || [])
    .map((item) => `
      <div class="signal ${dirClass(item.direction)} ${item.level ? "clickable" : ""}" ${item.level ? `data-price="${item.level}" data-label="${esc(item.kind || "TRAP")}"` : ""}>
        <div class="sig-head"><b>${esc(item.title)}</b><span class="sev">${item.severity ?? ""}</span></div>
        <p>${esc(item.evidence || "")}</p>
      </div>`)
    .join("") || `<p class="note">No dominant trap signature right now. Structure and flow lead.</p>`;

  $("trap-list").querySelectorAll(".signal.clickable").forEach((el) => {
    el.addEventListener("click", () => focusChartPrice(el.dataset.price, el.dataset.label));
  });
}

/* ------------------------------------------------------------------ mtf */
function renderMTF(data) {
  const mtf = data.mtf || {};
  const rows = mtf.rows || [];
  $("mtf-bars").innerHTML = rows
    .map((row) => `
      <div class="mtf-pill">
        <div class="tf">${esc(row.label)}</div>
        <div class="sc ${dirClass(row.score)}">${signed(row.score, 2, "")}</div>
        <div class="tr ${dirClass(row.trend)}">${esc(row.trend)}</div>
      </div>`)
    .join("");

  $("mtf-table").querySelector("tbody").innerHTML = rows
    .map((row) => `
      <tr>
        <td class="name">${esc(row.label)}</td>
        <td class="${dirClass(row.trend)}">${esc(row.trend)}</td>
        <td class="${dirClass(row.score)}">${signed(row.score, 2, "")}</td>
        <td>${num(row.rsi, 1)}</td>
        <td class="${dirClass(row.vwap_distance_pct)}">${signed(row.vwap_distance_pct)}</td>
        <td class="name">${esc(row.last_event || "—")}</td>
      </tr>`)
    .join("");

  const tag = $("mtf-tag");
  tag.textContent = `${mtf.alignment || "—"} · ${signed(mtf.score, 2, "")}`;
  tag.className = `tag ${dirClass(mtf.score)}`;
  $("mtf-note").textContent = mtf.note || "—";
}

/* ------------------------------------------------------------------ derivatives */
function renderOiAreaSvg(history) {
  const wrap = $("oi-chart");
  if (!wrap) return;
  if (!history || history.length < 2) {
    wrap.innerHTML = `<p class="note">OI history unavailable.</p>`;
    return;
  }
  const values = history.map((h) => Number(h.value));
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = Math.max(max - min, 1e-9);
  const w = 320, h = 74;
  const pts = history.map((item, i) => {
    const x = (i / (history.length - 1)) * w;
    const y = h - 8 - ((item.value - min) / span) * (h - 18);
    return { x, y, item };
  });
  const line = pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const up = values[values.length - 1] >= values[0];
  const stroke = up ? "#58b0ff" : "#f5a647";
  const dots = pts
    .filter((_, i) => i % 4 === 0 || i === pts.length - 1)
    .map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="2.8" fill="${stroke}" opacity="0.85" data-tip="${shortDate(p.item.time)}<br/>OI: <b>${num(p.item.value, 0)}</b>"/>`)
    .join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}">
      <defs>
        <linearGradient id="oiFill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${stroke}" stop-opacity="0.32"/>
          <stop offset="100%" stop-color="${stroke}" stop-opacity="0"/>
        </linearGradient>
      </defs>
      <polygon points="0,${h - 4} ${line} ${w},${h - 4}" fill="url(#oiFill)"/>
      <polyline points="${line}" fill="none" stroke="${stroke}" stroke-width="1.6"/>
      ${dots}
    </svg>
  `;
  bindTooltips(wrap);
}

function renderDerivatives(data) {
  const p = data.positioning || {};
  $("p-oi").textContent = p.oi ? `${num(p.oi, 0)}` : "—";
  $("p-oi-chg").textContent = `6h ${signed(p.oi_change_6h_pct)} · 24h ${signed(p.oi_change_24h_pct)}`;

  $("p-funding").textContent = p.funding_rate_pct == null ? "—" : `${Number(p.funding_rate_pct).toFixed(4)}%`;
  $("p-funding-note").textContent = p.funding_rate_pct == null ? "unavailable" : `${p.funding_percentile}th pct · ${signed(p.funding_annualized_pct, 1)} APR`;

  $("p-basis").textContent = p.basis_bp == null ? "—" : `${signed(p.basis_bp, 1)} bp`;
  $("p-basis-note").textContent = p.basis_bp > 0 ? "perp premium to spot" : p.basis_bp < 0 ? "perp discount to spot" : "flat";

  $("p-mark").textContent = price(p.mark_price);
  $("p-spot").textContent = `spot ${price(p.spot_price)}`;

  const tag = $("matrix-tag");
  tag.textContent = p.matrix || "—";
  tag.className = `tag ${p.matrix === "new longs" || p.matrix === "short covering" ? "up" : p.matrix === "new shorts" || p.matrix === "long liquidation" ? "down" : ""}`;
  $("matrix-note").textContent = p.matrix_note || "—";

  document.querySelectorAll("#oi-quadrant .quad").forEach((q) => {
    q.classList.toggle("active", q.dataset.matrix === p.matrix);
  });

  renderOiAreaSvg(p.oi_history || []);
}

/* ------------------------------------------------------------------ cross asset */
function renderCrossScatter(assets) {
  const wrap = $("cross-scatter-wrap");
  if (!wrap) return;
  const pts = (assets || []).filter((a) => a.corr_30d != null && a.change_5d_pct != null);
  if (!pts.length) {
    wrap.innerHTML = `<p class="note">Correlation scatter awaiting cross-asset feeds.</p>`;
    return;
  }
  const w = 320, h = 118, pad = 22;
  const maxMove = Math.max(4, ...pts.map((a) => Math.abs(a.change_5d_pct)));
  const mapX = (corr) => pad + ((corr + 1) / 2) * (w - pad * 2);
  const mapY = (chg) => h / 2 - (chg / maxMove) * (h / 2 - 14);

  const circles = pts.map((a) => {
    const cx = mapX(a.corr_30d);
    const cy = mapY(a.change_5d_pct);
    const col = a.group === "crypto" ? "#2ee59d" : a.group === "equity" ? "#58b0ff" : "#f0be59";
    const lbl = a.symbol.replace("BUSD", "").replace("=X", "").replace("^", "");
    const tip = `<b>${esc(a.name)}</b> (${esc(lbl)})<br/>24h: ${signed(a.change_24h_pct, 1)} · 5d: ${signed(a.change_5d_pct, 1)}<br/>ρ30: ${a.corr_30d?.toFixed(2)} · β30: ${a.beta_30d?.toFixed(2) ?? "—"}`;
    return `
      <g data-tip="${esc(tip)}">
        <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="4.5" fill="${col}" fill-opacity="0.75" stroke="#05070b" stroke-width="1"/>
        <text x="${cx.toFixed(1)}" y="${(cy - 6).toFixed(1)}" text-anchor="middle" fill="#cbd6e4" font-size="7.5" font-family="JetBrains Mono">${esc(lbl)}</text>
      </g>`;
  }).join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}">
      <line x1="${pad}" y1="${h / 2}" x2="${w - pad}" y2="${h / 2}" stroke="rgba(148,175,214,0.18)" stroke-dasharray="2 2"/>
      <line x1="${w / 2}" y1="6" x2="${w / 2}" y2="${h - 14}" stroke="rgba(148,175,214,0.18)" stroke-dasharray="2 2"/>
      ${circles}
      <text x="${pad}" y="${h - 2}" fill="#5b697d" font-size="7.5" font-family="JetBrains Mono">ρ -1.0</text>
      <text x="${w / 2}" y="${h - 2}" text-anchor="middle" fill="#5b697d" font-size="7.5" font-family="JetBrains Mono">5D % vs BTC ρ30</text>
      <text x="${w - pad}" y="${h - 2}" text-anchor="end" fill="#5b697d" font-size="7.5" font-family="JetBrains Mono">ρ +1.0</text>
    </svg>
  `;
  bindTooltips(wrap);
}

function renderCross(data) {
  const x = data.cross_asset || {};
  $("x-breadth").textContent = `${num(x.breadth_pct, 0)}%`;
  $("x-dom").textContent = x.btc_dominance == null ? "—" : `${num(x.btc_dominance, 1)}%`;
  const fng = x.fear_greed || {};
  $("x-fng").textContent = fng.value == null ? "—" : `${fng.value} · ${fng.classification}`;
  $("x-session").textContent = `${x.session?.name || "—"}${x.session?.low_liquidity ? " (thin)" : ""}`;
  const sessionStats = data.session_stats || {};
  $("x-session-note").textContent = sessionStats.available ? sessionStats.note : "Session base rate unavailable.";

  const tag = $("risk-tag");
  tag.textContent = `${x.risk_regime || "—"} ${x.risk_score ?? ""}`;
  tag.className = `tag ${x.risk_regime === "risk-on" ? "up" : x.risk_regime === "risk-off" ? "down" : "gold"}`;

  const box = $("x-divergence");
  if (x.divergence_flag) {
    box.className = "divergence warn";
    box.textContent = x.divergence_text || "BTC is diverging from its risk complex.";
  } else if (x.session?.sweep_text) {
    box.className = "divergence";
    box.textContent = x.session.sweep_text;
  } else {
    box.className = "divergence";
    box.textContent = (x.risk_reasons || []).slice(0, 4).join(" · ");
  }

  const assets = x.assets || [];
  renderCrossScatter(assets);

  const filter = state.filters.assetGroup;
  const visible = assets.filter((a) => {
    if (filter === "all") return true;
    if (filter === "macro") return ["fx", "rates", "commodity"].includes(a.group);
    return a.group === filter;
  });

  $("asset-table").querySelector("tbody").innerHTML = visible
    .map((a) => `
      <tr>
        <td class="name" title="${esc(a.name)}">${esc(a.symbol.replace("BUSD", ""))}</td>
        <td class="${dirClass(a.change_24h_pct)}">${signed(a.change_24h_pct, 1)}</td>
        <td class="${dirClass(a.change_5d_pct)}">${signed(a.change_5d_pct, 1)}</td>
        <td>${a.corr_30d == null ? "—" : a.corr_30d.toFixed(2)}</td>
        <td>${a.beta_30d == null ? "—" : a.beta_30d.toFixed(2)}</td>
        <td class="${dirClass(a.trend)}">${esc(a.trend)}</td>
      </tr>`)
    .join("") || `<tr><td colspan="6">No assets in filter.</td></tr>`;

  const leaders = (x.leaders || []).map((a) => `<span class="leader">+${esc(a.symbol.replace("BUSD", ""))} ${signed(a.change_24h_pct, 1)}</span>`);
  const laggards = (x.laggards || []).map((a) => `<span class="leader lag">${esc(a.symbol.replace("BUSD", ""))} ${signed(a.change_24h_pct, 1)}</span>`);
  $("x-leaders").innerHTML = [...leaders, ...laggards].join("");
}

/* ------------------------------------------------------------------ hidden, brief, ledger, news */
function renderHidden(data) {
  $("hidden-list").innerHTML = (data.hidden || [])
    .map((signal) => `
      <div class="signal ${dirClass(signal.direction)}">
        <div class="sig-head"><b>${esc(signal.title)}</b><span class="sev">${signal.severity ?? ""}</span></div>
        <p>${esc(signal.detail)}</p>
        <span class="cat">${esc(signal.category)}</span>
      </div>`)
    .join("") || `<p class="note">No hidden-footprint anomalies detected in this window.</p>`;
}

function renderBrief(data) {
  $("brief").innerHTML = md(data.brief || "No research note available.");
}

function renderLedger(data) {
  const filter = state.filters.ledgerTag;
  const rows = [...(data.move_ledger || [])]
    .filter((row) => {
      const tags = row.tags || [];
      if (filter === "tagged") return tags.length > 0;
      if (filter === "SWEEP") return tags.includes("SWEEP") || tags.includes("FAILED BREAK");
      if (filter === "BOS") return tags.includes("BOS") || tags.includes("CHoCH");
      return true;
    })
    .slice(-45)
    .reverse();

  $("ledger-table").querySelector("tbody").innerHTML = rows
    .map((row) => {
      const tags = (row.tags || []).join(" · ");
      return `
      <tr class="clickable" data-ts="${row.time}">
        <td>${hhmm(row.time)}</td>
        <td>${price(row.open)}</td>
        <td>${price(row.high)}</td>
        <td>${price(row.low)}</td>
        <td>${price(row.close)}</td>
        <td class="${Number(row.volume_z) > 1.4 ? "up" : Number(row.volume_z) < -1 ? "down" : ""}">${num(row.volume_z, 1)}</td>
        <td class="name">${esc(tags || "—")}</td>
        <td class="name">${esc(row.note || "")}</td>
      </tr>`;
    })
    .join("") || `<tr><td colspan="8">No bars match filter.</td></tr>`;

  $("ledger-table").querySelectorAll("tbody tr.clickable").forEach((tr) => {
    tr.addEventListener("click", () => {
      focusChartTime(Number(tr.dataset.ts));
      toast(`Jumped to ${hhmm(Number(tr.dataset.ts))} bar on chart`);
    });
  });
}

function renderNews(data) {
  const news = data.news || {};
  const tone = $("news-tone");
  tone.textContent = `${news.tone || "mixed"} · ${news.bullish_count ?? 0}↑ / ${news.bearish_count ?? 0}↓`;
  tone.className = `tag ${news.tone === "constructive" ? "up" : news.tone === "defensive" ? "down" : ""}`;

  const sent = state.filters.newsSent;
  const items = (news.items || []).filter((item) => {
    if (sent === "important") return Number(item.importance || 0) >= 8;
    if (sent === "bullish" || sent === "bearish") return item.sentiment === sent;
    return true;
  });

  $("news-list").innerHTML = items
    .slice(0, 22)
    .map((item) => `
      <div class="news-item ${item.sentiment}">
        <div class="bar"></div>
        <div>
          <a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a>
          <div class="news-meta">
            <span>${esc(item.source)}</span>
            <span>${hhmm(item.ts)} local</span>
            <span class="imp">imp ${item.importance ?? 0}</span>
            <span>${esc(item.sentiment)}</span>
          </div>
        </div>
      </div>`)
    .join("") || `<p class="note">No catalyst items match the selected filter.</p>`;
}

/* ------------------------------------------------------------------ learning & calibration SVG */
function renderCalibrationSvg(calRows) {
  const wrap = $("cal-svg-wrap");
  if (!wrap) return;
  if (!calRows || !calRows.length) {
    wrap.innerHTML = `<p class="note">Calibration curve renders once forecast buckets accumulate.</p>`;
    return;
  }
  const w = 280, h = 132, padL = 26, padR = 12, padT = 10, padB = 20;
  const x = (v) => padL + (Math.max(0, Math.min(100, v)) / 100) * (w - padL - padR);
  const y = (v) => h - padB - (Math.max(0, Math.min(100, v)) / 100) * (h - padT - padB);
  const sorted = [...calRows].sort((a, b) => a.predicted - b.predicted);
  const poly = sorted.map((c) => `${x(c.predicted).toFixed(1)},${y(c.actual).toFixed(1)}`).join(" ");
  const dots = sorted.map((c) => {
    const tip = `${esc(c.bucket)}<br/>Predicted: ${c.predicted}% · Realised: ${c.actual}%<br/>n = ${c.samples}`;
    return `<circle cx="${x(c.predicted).toFixed(1)}" cy="${y(c.actual).toFixed(1)}" r="4" fill="#38d9f5" stroke="#05070b" stroke-width="1.2" data-tip="${esc(tip)}"/>`;
  }).join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}">
      <line x1="${padL}" y1="${h - padB}" x2="${w - padR}" y2="${padT}" stroke="rgba(240,190,89,0.45)" stroke-dasharray="3 3"/>
      <line x1="${padL}" y1="${h - padB}" x2="${w - padR}" y2="${h - padB}" stroke="rgba(148,175,214,0.2)"/>
      <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${h - padB}" stroke="rgba(148,175,214,0.2)"/>
      <polyline points="${poly}" fill="none" stroke="#38d9f5" stroke-width="1.8"/>
      ${dots}
      <text x="${padL}" y="${h - 4}" fill="#7d8b9e" font-size="8" font-family="JetBrains Mono">0% pred</text>
      <text x="${w - padR}" y="${h - 4}" text-anchor="end" fill="#7d8b9e" font-size="8" font-family="JetBrains Mono">100% pred · dashed = ideal</text>
    </svg>
  `;
  bindTooltips(wrap);
}

function renderLearning(data) {
  const l = data.learning || {};
  $("learn-status").textContent = l.status || "warming up";
  $("l-resolved").textContent = l.resolved ?? 0;
  $("l-hit").textContent = l.hit_rate == null ? "—" : `${l.hit_rate}%`;
  $("l-pending").textContent = l.pending ?? 0;
  $("l-brier").textContent = l.brier_score == null ? "—" : l.brier_score.toFixed(3);
  $("l-avg").textContent = l.avg_return_pct == null ? "—" : signed(l.avg_return_pct, 3);

  const bt = data.backtest || {};
  $("bt-samples").textContent = bt.available ? bt.samples : "—";
  $("bt-hit").textContent = bt.available ? `${bt.hit_rate}%` : "—";
  $("bt-edge").textContent = bt.available ? signed(bt.edge, 1) : "—";
  $("bt-brier").textContent = bt.available && bt.brier_score != null ? bt.brier_score.toFixed(3) : "—";
  $("bt-long").textContent = bt.available ? `${bt.long_share_pct}%` : "—";
  $("bt-strategy").textContent = bt.available ? signed(bt.strategy_return_pct, 2) : "—";
  $("bt-strategy").className = bt.available ? dirClass(bt.strategy_return_pct) : "";
  $("bt-dd").textContent = bt.available ? `${num(bt.max_drawdown_pct, 2)}%` : "—";
  $("bt-note").textContent = bt.note || "Walk-forward replay warms up as bars accumulate.";

  const transitions = bt.regime_transitions || [];
  $("bt-transitions").innerHTML = transitions.length
    ? transitions.slice(0, 4).map((row) => {
        const top = (row.to || [])[0] || {};
        return `
          <div class="factor">
            <span class="fname">${esc(row.from)}</span>
            <span class="fbar"><i style="width:${top.probability ?? 0}%"></i></span>
            <span class="fval">${top.probability ?? 0}%</span>
            <span class="facc">→ ${esc(top.regime || "—")}</span>
          </div>`;
      }).join("")
    : `<p class="note">Regime transition sample is still small.</p>`;

  const btFactors = bt.factor_accuracy || {};
  const btWeights = bt.factor_weights || {};
  const btRows = Object.keys(btFactors);
  $("bt-factors").innerHTML = btRows.length
    ? btRows.map((name) => {
        const accuracy = btFactors[name];
        const weight = Number(btWeights[name] ?? 1);
        const width = accuracy == null ? 4 : Math.max(4, Math.min(100, accuracy));
        return `
          <div class="factor">
            <span class="fname">${esc(name)}</span>
            <span class="fbar"><i style="width:${width}%"></i></span>
            <span class="fval">${weight.toFixed(2)}×</span>
            <span class="facc">${accuracy == null ? "—" : `${accuracy}%`}</span>
          </div>`;
      }).join("")
    : `<p class="note">No walk-forward sample yet.</p>`;

  const factors = l.factors || [];
  $("factor-list").innerHTML = factors.length
    ? factors.map((f) => {
        const weight = Number(f.weight || 1);
        const width = Math.max(4, Math.min(100, ((weight - 0.35) / 1.3) * 100));
        return `
          <div class="factor">
            <span class="fname">${esc(f.factor)}</span>
            <span class="fbar"><i style="width:${width}%"></i></span>
            <span class="fval">${weight.toFixed(2)}×</span>
            <span class="facc">${f.accuracy == null ? "—" : `${f.accuracy}%`} / ${f.trials}</span>
          </div>`;
      }).join("")
    : `<p class="note">No resolved outcomes yet. Weights stay neutral until forward results resolve.</p>`;

  const cal = l.calibration || [];
  const btCal = bt.calibration || [];
  const calRows = cal.length
    ? cal.map((c) => ({ bucket: c.bucket, predicted: c.predicted_up_pct, actual: c.actual_up_pct, samples: c.samples }))
    : btCal.map((c) => ({ bucket: `${c.bucket}%`, predicted: c.predicted, actual: c.actual, samples: c.samples }));

  renderCalibrationSvg(calRows);

  $("calibration").innerHTML = calRows.length
    ? calRows.map((c) => `
        <div class="cal-row">
          <span>${esc(c.bucket)}</span>
          <span class="cbar"><i class="pred" style="width:${c.predicted}%"></i></span>
          <span class="cbar"><i class="act" style="width:${c.actual}%"></i></span>
          <span>n=${c.samples}</span>
        </div>`).join("")
    : `<p class="note">Calibration appears after resolved predictions.</p>`;

  const lessons = l.lessons || [];
  const derivedLessons = Object.entries(btFactors)
    .filter(([, accuracy]) => accuracy != null)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 3)
    .map(([name, accuracy]) => ({
      title: `${name} factor: ${accuracy}% directional accuracy`,
      detail: `Walk-forward replay over ${bt.samples} bars. Weight prior ${Number(btWeights[name] ?? 1).toFixed(2)}× until live outcomes take over.`,
    }));
  const lessonRows = lessons.length ? lessons : derivedLessons;
  $("lessons").innerHTML = lessonRows.length
    ? lessonRows.slice(0, 4).map((lesson) => `
        <div class="lesson">
          <b>${esc(lesson.title)}</b>
          <p>${esc(lesson.detail)}</p>
        </div>`).join("")
    : `<p class="note">Lessons are written only after measured outcomes.</p>`;
}

/* ------------------------------------------------------------------ journal */
function renderJournalTable() {
  const data = state.journalCache;
  if (!data) return;
  const pending = data.pending || [];
  const resolved = data.resolved || [];
  const pendingTotal = data.pending_total ?? pending.length;
  const resolvedTotal = data.resolved_total ?? resolved.length;
  $("journal-tag").textContent = `${pendingTotal} pending / ${resolvedTotal} resolved`;

  const mode = state.filters.journalState;
  const rows = mode === "resolved" ? resolved : mode === "pending" ? pending : [...resolved, ...pending];
  $("journal-table").querySelector("tbody").innerHTML = rows.length
    ? rows.map((row) => {
        const outcome = row.resolved ? row.outcome : "pending";
        const ret = row.outcome_return_pct == null ? "—" : signed(row.outcome_return_pct, 3);
        const cls = row.outcome === "win" ? "up" : row.outcome === "loss" ? "down" : "";
        return `
        <tr>
          <td>${shortDate(row.created_at)}</td>
          <td>${esc(row.timeframe)}</td>
          <td class="${dirClass(row.bias)}">${esc(row.bias)}</td>
          <td>${num(row.score, 1)}</td>
          <td>${price(row.price)}</td>
          <td class="${cls}">${esc(outcome)}</td>
          <td class="${cls}">${ret}</td>
        </tr>`;
      }).join("")
    : `<tr><td colspan="7">No journal entries match filter.</td></tr>`;
}

async function loadJournal() {
  try {
    const res = await fetch("/api/journal?limit=24");
    if (!res.ok) return;
    state.journalCache = await res.json();
    renderJournalTable();
  } catch (err) {
    console.error(err);
  }
}

/* ------------------------------------------------------------------ moments */
function renderMoments(data) {
  const structure = data.structure || {};
  const items = [];

  if (structure.latest_event) {
    items.push({
      tone: structure.latest_event.direction,
      title: structure.latest_event.text,
      text: `level ${price(structure.latest_event.level)} · ${hhmm(structure.latest_event.time)}`,
      ts: structure.latest_event.time,
      price: structure.latest_event.level,
    });
  }
  if (structure.break_state && structure.break_state !== "none") {
    items.push({
      tone: structure.break_state,
      title: `Break state: ${structure.break_state}`,
      text: `range ${price(structure.range?.low)} – ${price(structure.range?.high)}`,
    });
  }
  if (structure.range) {
    items.push({
      tone: structure.range.zone === "premium" ? "down" : structure.range.zone === "discount" ? "up" : "",
      title: `Price in ${structure.range.zone} (${num(structure.range.position_pct, 0)}%)`,
      text: `EQ ${price(structure.range.equilibrium)}`,
      price: structure.range.equilibrium,
    });
  }
  for (const pool of (structure.liquidity_pools || []).slice(-2)) {
    items.push({
      tone: "neutral",
      title: `${pool.touches}× equal ${pool.kind}s`,
      text: `${price(pool.price)} — stop cluster`,
      price: pool.price,
    });
  }
  if (data.cross_asset?.session?.sweep_text) {
    items.push({ tone: "neutral", title: "Session sweep", text: data.cross_asset.session.sweep_text });
  }

  $("moments").innerHTML = items.slice(0, 6)
    .map((item, i) => `<div class="moment" data-midx="${i}"><b class="${dirClass(item.tone)}">${esc(item.title)}</b><span>${esc(item.text)}</span></div>`)
    .join("");

  $("moments").querySelectorAll(".moment").forEach((el) => {
    const item = items[Number(el.dataset.midx)];
    if (!item) return;
    el.addEventListener("click", () => {
      if (item.ts) focusChartTime(item.ts);
      if (item.price) focusChartPrice(item.price, item.title);
    });
  });
}

/* ------------------------------------------------------------------ master render & fetch */
function renderAll(data) {
  state.data = data;
  state.lastLoad = Date.now();
  state.countdown = 60;
  renderHeader(data);
  renderChart(data);
  renderDecision(data);
  renderQuantAndPatterns(data);
  renderFactorsAndAnalogs(data);
  renderLevels(data);
  renderMTF(data);
  renderTrap(data);
  renderFlow(data);
  renderDerivatives(data);
  renderCross(data);
  renderHidden(data);
  renderBrief(data);
  renderLedger(data);
  renderNews(data);
  renderLearning(data);
  renderMoments(data);
  loadJournal();
}

async function load(tf = state.tf, force = false) {
  if (state.loading) return;
  state.loading = true;
  $("spin").classList.add("on");
  $("btn-refresh").disabled = true;
  try {
    const res = await fetch(`/api/terminal?tf=${tf}&force=${force ? "true" : "false"}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    state.tf = tf;
    renderAll(data);
  } catch (err) {
    console.error(err);
    toast(`Analysis failed: ${err.message}`);
    $("dq-dot").className = "dot bad";
    $("dq-text").textContent = "feed error";
  } finally {
    state.loading = false;
    $("spin").classList.remove("on");
    $("btn-refresh").disabled = false;
  }
}

/* ------------------------------------------------------------------ live WS */
function setLiveStatus(connected) {
  state.liveConnected = connected;
  const dot = $("live-dot");
  const text = $("live-text");
  if (!dot || !text) return;
  dot.className = `dot ${connected ? "ok" : "bad"}`;
  text.textContent = connected ? "live ws" : "reconnecting";
}

function connectLive() {
  if (state.liveSocket && state.liveSocket.readyState <= 1) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${proto}://${location.host}/ws`);
  state.liveSocket = socket;
  socket.onopen = () => setLiveStatus(true);
  socket.onclose = () => {
    setLiveStatus(false);
    state.liveSocket = null;
    setTimeout(connectLive, 2500);
  };
  socket.onerror = () => socket.close();
  socket.onmessage = (event) => {
    try {
      handleLive(JSON.parse(event.data));
    } catch (err) {
      console.error(err);
    }
  };
}

function handleLive(message) {
  if (message.type === "snapshot") {
    if (message.price) updateLivePrice(message.price, message.ticker);
    if (message.book) updateLiveBook(message.book);
    if (message.trades) message.trades.forEach((t) => updateLiveTrade(t, false));
    if (message.candles) {
      Object.entries(message.candles).forEach(([resolution, candle]) => updateLiveCandle(candle, resolution));
    }
    setLiveStatus(Boolean(message.connected));
  } else if (message.type === "tick") {
    updateLivePrice(message.price, message.ticker);
  } else if (message.type === "trade") {
    updateLiveTrade(message.trade, true);
  } else if (message.type === "book") {
    updateLiveBook(message.book);
  } else if (message.type === "candle") {
    updateLiveCandle(message.candle, message.resolution);
  } else if (message.type === "analysis") {
    if (message.data?.timeframe === state.tf) renderAll(message.data);
  }
}

function updateLivePrice(value, ticker) {
  if (value) flashPrice(value);
  if (!ticker) return;
  if (ticker.ltp_change_24h != null) {
    const change = $("q-change");
    change.textContent = `${signed(ticker.ltp_change_24h)} 24h`;
    change.className = `chg ${dirClass(ticker.ltp_change_24h)}`;
  }
  if (ticker.mark_price) $("q-mark").textContent = `mark ${price(ticker.mark_price)}`;
  if (ticker.spot_price) $("q-spot").textContent = `spot ${price(ticker.spot_price)}`;
  if (ticker.funding_rate != null) {
    $("t-funding").textContent = `${Number(ticker.funding_rate).toFixed(4)}%`;
    $("t-funding").className = ticker.funding_rate > 0.015 ? "down" : ticker.funding_rate < -0.015 ? "up" : "";
  }
}

function updateLiveTrade(trade, animate = true) {
  if (!trade) return;
  if (trade.price) flashPrice(trade.price);
  state.liveTrades.push(trade);
  if (state.liveTrades.length > 600) state.liveTrades.shift();
  const buys = state.liveTrades.filter((item) => item.side === "buy");
  const buyNotional = buys.reduce((sum, item) => sum + Number(item.notional || 0), 0);
  const sellNotional = state.liveTrades
    .filter((item) => item.side === "sell")
    .reduce((sum, item) => sum + Number(item.notional || 0), 0);
  const total = buyNotional + sellNotional;
  const delta = total ? ((buyNotional - sellNotional) / total) * 100 : 0;

  updateTakerPressure(buyNotional, sellNotional);
  $("f-delta").textContent = signed(delta, 1);
  $("f-delta").className = dirClass(delta);
  $("f-delta-note").textContent = `${delta >= 0 ? "buyers" : "sellers"} · ${money(buyNotional - sellNotional)}`;
  $("f-buyratio").textContent = `${state.liveTrades.length ? ((buys.length / state.liveTrades.length) * 100).toFixed(1) : "0.0"}%`;
  $("f-prints").textContent = `${state.liveTrades.length} prints / live`;

  const list = $("prints");
  if (list) {
    const row = document.createElement("div");
    row.className = `print${animate ? " new-print" : ""}`;
    row.innerHTML = `<span class="tap ${trade.side}">${trade.side}</span><span>${price(trade.price)} · ${num(trade.size, 0)} @ ${money(trade.notional)}</span><span class="when">${clock(trade.time)}</span>`;
    list.prepend(row);
    while (list.children.length > 8) list.removeChild(list.lastChild);
  }
}

function updateLiveBook(book) {
  if (!book || !book.bids?.length || !book.asks?.length) return;
  state.liveBook = book;
  const bestBid = Number(book.bids[0].price);
  const bestAsk = Number(book.asks[0].price);
  const mid = (bestBid + bestAsk) / 2;
  const spreadBp = ((bestAsk - bestBid) / mid) * 10000;
  const band = mid * 0.0025;
  const bidValue = book.bids
    .filter((level) => Number(level.price) >= mid - band)
    .reduce((sum, level) => sum + Number(level.price) * Number(level.size) * 0.001, 0);
  const askValue = book.asks
    .filter((level) => Number(level.price) <= mid + band)
    .reduce((sum, level) => sum + Number(level.price) * Number(level.size) * 0.001, 0);
  const total = bidValue + askValue;
  const imbalance = total ? ((bidValue - askValue) / total) * 100 : 0;
  $("f-imbalance").textContent = signed(imbalance, 1);
  $("f-imbalance").className = dirClass(imbalance);
  $("f-spread").textContent = `${num(spreadBp, 2)}bp spread`;

  const walls = [
    ...book.bids.map((level) => ({ ...level, side: "bid" })),
    ...book.asks.map((level) => ({ ...level, side: "ask" })),
  ]
    .map((level) => ({ ...level, notional: Number(level.price) * Number(level.size) * 0.001 }))
    .sort((a, b) => b.notional - a.notional)
    .slice(0, 6);

  $("walls").innerHTML = walls
    .map((wall) => `
      <div class="wall">
        <span class="side ${wall.side}">${wall.side}</span>
        <span class="notional">${money(wall.notional)} @ ${price(wall.price)}</span>
        <span class="dist">${signed((Number(wall.price) / mid - 1) * 100)}</span>
      </div>`)
    .join("");

  renderDepthSvg(state.data?.auction?.orderbook, state.data?.orderflow?.book);
}

function updateLiveCandle(candle, resolution) {
  if (!candle || !state.candleSeries) return;
  if (resolution && resolution !== state.tf) return;
  state.candleSeries.update(candle);
  state.volumeSeries.update({
    time: candle.time,
    value: candle.volume,
    color: candle.close >= candle.open ? "rgba(46,229,157,0.34)" : "rgba(255,93,115,0.34)",
  });
  updateHud(candle, candle.time, true);
}

async function fullRefresh() {
  if (state.loading) return;
  state.loading = true;
  $("spin").classList.add("on");
  $("btn-refresh").disabled = true;
  try {
    const res = await fetch(`/api/refresh?tf=${state.tf}`, { method: "POST" });
    if (!res.ok) throw new Error(`refresh HTTP ${res.status}`);
    const out = await res.json();
    toast(`Refreshed · news ${out.news?.stored ?? 0} · resolved ${out.resolved ?? 0}`);
  } catch (err) {
    toast(`Refresh failed: ${err.message}`);
  } finally {
    state.loading = false;
    $("spin").classList.remove("on");
    $("btn-refresh").disabled = false;
  }
  await load(state.tf, true);
  try {
    const res = await fetch("/api/learning");
    if (res.ok && state.data) {
      const learning = await res.json();
      renderLearning({ learning, backtest: state.data.backtest });
    }
  } catch (_) { /* non-fatal */ }
}

/* ------------------------------------------------------------------ workspace views & command palette */
function setWorkspaceView(view) {
  state.filters.view = view;
  const grid = $("main-grid");
  grid.dataset.view = view;
  document.querySelectorAll("#workspace-nav .ws-tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.view === view);
  });
  document.querySelectorAll("#main-grid .panel").forEach((panel) => {
    if (view === "all") {
      panel.classList.remove("is-hidden");
    } else {
      const groups = (panel.dataset.groups || "").split(/\s+/);
      panel.classList.toggle("is-hidden", !groups.includes(view));
    }
  });
  if (state.chart) {
    setTimeout(() => state.chart.timeScale().fitContent(), 60);
  }
}

function getCommands() {
  const cmds = [
    { label: "Force Full Refresh (Bundle + News + Learning)", key: "R", run: () => fullRefresh() },
    { label: "Fit Chart Visible Range", key: "F", run: () => state.chart?.timeScale().fitContent() },
    { label: "Copy Research Brief (Markdown)", key: "MD", run: () => copyBrief() },
    { label: "View: All Modules", key: "VIEW", run: () => setWorkspaceView("all") },
    { label: "View: Command & Structure", key: "VIEW", run: () => setWorkspaceView("command") },
    { label: "View: Order Flow & Book", key: "VIEW", run: () => setWorkspaceView("flow") },
    { label: "View: Cross-Asset & Traps", key: "VIEW", run: () => setWorkspaceView("macro") },
    { label: "View: Quant, Brief & Journal", key: "VIEW", run: () => setWorkspaceView("quant") },
  ];
  for (const tf of Object.keys(TF_LABEL)) {
    cmds.push({ label: `Switch Timeframe → ${TF_LABEL[tf]}`, key: "TF", run: () => switchTimeframe(tf) });
  }
  for (const layer of Object.keys(state.layers)) {
    cmds.push({
      label: `Toggle Chart Layer: ${layer.toUpperCase()}`,
      key: state.layers[layer] ? "ON" : "OFF",
      run: () => toggleLayer(layer),
    });
  }
  return cmds;
}

function openCmdPalette() {
  const modal = $("cmd-backdrop");
  const input = $("cmd-input");
  modal.hidden = false;
  input.value = "";
  renderCmdList("");
  setTimeout(() => input.focus(), 20);
}

function closeCmdPalette() {
  $("cmd-backdrop").hidden = true;
}

function renderCmdList(query) {
  const q = query.trim().toLowerCase();
  const items = getCommands().filter((c) => !q || c.label.toLowerCase().includes(q) || c.key.toLowerCase().includes(q));
  const list = $("cmd-list");
  list.innerHTML = items
    .map((c, idx) => `<div class="cmd-item ${idx === 0 ? "active" : ""}" data-cidx="${idx}"><span>${esc(c.label)}</span><span>${esc(c.key)}</span></div>`)
    .join("") || `<div class="cmd-item"><span>No matching commands</span><span>—</span></div>`;
  list.querySelectorAll(".cmd-item[data-cidx]").forEach((row) => {
    row.addEventListener("click", () => {
      const cmd = items[Number(row.dataset.cidx)];
      closeCmdPalette();
      cmd?.run();
    });
  });
}

function switchTimeframe(tf) {
  document.querySelectorAll("#tf-group button").forEach((b) => {
    b.classList.toggle("active", b.dataset.tf === tf);
  });
  const more = $("tf-more");
  if (more) {
    const inMore = [...more.options].some((o) => o.value === tf);
    more.value = inMore ? tf : "";
    more.classList.toggle("active", inMore);
  }
  state.countdown = 60;
  load(tf, false);
}

function toggleLayer(layer) {
  state.layers[layer] = !state.layers[layer];
  document.querySelectorAll("#layer-toggles .layer-chip").forEach((btn) => {
    if (btn.dataset.layer === layer) btn.classList.toggle("active", state.layers[layer]);
  });
  if (state.data) applyChartAnnotations(state.data);
}

async function copyBrief() {
  const text = state.data?.brief;
  if (!text) return toast("No brief loaded yet");
  try {
    await navigator.clipboard.writeText(text);
    toast("Research brief copied as Markdown");
  } catch {
    toast("Clipboard access unavailable");
  }
}

/* ------------------------------------------------------------------ boot */
function startCountdown() {
  clearInterval(state.timer);
  state.timer = setInterval(() => {
    if (state.liveConnected && state.tf === "5m") {
      const age = state.lastLoad ? Math.floor((Date.now() - state.lastLoad) / 1000) : 0;
      $("t-countdown").textContent = `LIVE · ${age}s ago`;
      return;
    }
    state.countdown -= 1;
    if (state.countdown <= 0) {
      state.countdown = 60;
      if (!document.hidden) load(state.tf, false);
    }
    $("t-countdown").textContent = `${state.countdown}s`;
  }, 1000);
}

function bind() {
  document.querySelectorAll("#tf-group button").forEach((btn) => {
    btn.addEventListener("click", () => switchTimeframe(btn.dataset.tf));
  });
  $("tf-more")?.addEventListener("change", (e) => {
    if (e.target.value) switchTimeframe(e.target.value);
  });

  $("btn-refresh")?.addEventListener("click", fullRefresh);
  $("btn-fit")?.addEventListener("click", () => state.chart?.timeScale().fitContent());
  $("btn-copy-brief")?.addEventListener("click", copyBrief);
  $("btn-cmd")?.addEventListener("click", openCmdPalette);

  document.querySelectorAll("#layer-toggles .layer-chip").forEach((chip) => {
    chip.addEventListener("click", () => toggleLayer(chip.dataset.layer));
  });

  document.querySelectorAll("#workspace-nav .ws-tab").forEach((tab) => {
    tab.addEventListener("click", () => setWorkspaceView(tab.dataset.view));
  });

  document.querySelectorAll("#asset-filter .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#asset-filter .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.filters.assetGroup = pill.dataset.group;
      if (state.data) renderCross(state.data);
    });
  });

  document.querySelectorAll("#ledger-filter .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#ledger-filter .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.filters.ledgerTag = pill.dataset.tag;
      if (state.data) renderLedger(state.data);
    });
  });

  document.querySelectorAll("#news-filter .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#news-filter .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.filters.newsSent = pill.dataset.sent;
      if (state.data) renderNews(state.data);
    });
  });

  document.querySelectorAll("#journal-filter .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#journal-filter .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.filters.journalState = pill.dataset.state;
      renderJournalTable();
    });
  });

  // Panel cursor spotlight glow
  document.querySelectorAll(".panel").forEach((panel) => {
    panel.addEventListener("mousemove", (e) => {
      const rect = panel.getBoundingClientRect();
      panel.style.setProperty("--mx", `${e.clientX - rect.left}px`);
      panel.style.setProperty("--my", `${e.clientY - rect.top}px`);
    });
  });

  // Command palette events
  $("cmd-backdrop")?.addEventListener("click", (e) => {
    if (e.target === $("cmd-backdrop")) closeCmdPalette();
  });
  $("cmd-input")?.addEventListener("input", (e) => renderCmdList(e.target.value));
  $("cmd-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const first = $("cmd-list")?.querySelector(".cmd-item[data-cidx]");
      if (first) first.click();
    }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if ($("cmd-backdrop").hidden) openCmdPalette();
      else closeCmdPalette();
    } else if (e.key === "Escape" && !$("cmd-backdrop").hidden) {
      closeCmdPalette();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && Date.now() - state.lastLoad > 90_000) load(state.tf, false);
  });
}

window.addEventListener("DOMContentLoaded", () => {
  initChart();
  bind();
  startCountdown();
  load("5m", false);
  connectLive();
});
