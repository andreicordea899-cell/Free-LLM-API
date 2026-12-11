/*
 * ATLAS chart page: draws what the app passes in, nothing else.
 *
 * The page has no network access and no credentials. The Android app fetches bars from the ATLAS
 * backend and calls:
 *   atlas.render(payload)   full redraw (bars, overlays, levels, markers, data-kind badge)
 *   atlas.tick(price, t)    moves the last candle's close to a newer price from the same source,
 *                           only if t falls inside that candle; anything else waits for the next fetch
 *   atlas.empty(text)       no bars: shows why instead of an empty grid
 * Drawing uses TradingView Lightweight Charts (Apache 2.0); the attribution logo stays on.
 */
(function () {
  "use strict";
  var LWC = window.LightweightCharts;
  var el = document.getElementById("chart");
  var badge = document.getElementById("badge");
  var emptyEl = document.getElementById("empty");

  var COLORS = {
    bg: "#0A0E15", grid: "#161D2B", text: "#8A94A8", border: "#263044",
    up: "#22C55E", down: "#EF4444", gapUp: "#3F6B52", gapDown: "#7A3F3F",
    volUp: "rgba(34,197,94,0.35)", volDown: "rgba(239,68,68,0.35)",
  };

  var chart = LWC.createChart(el, {
    autoSize: true,
    layout: { background: { type: "solid", color: COLORS.bg }, textColor: COLORS.text,
              fontSize: 11, attributionLogo: true },
    grid: { vertLines: { color: COLORS.grid }, horzLines: { color: COLORS.grid } },
    rightPriceScale: { borderColor: COLORS.border },
    timeScale: { borderColor: COLORS.border, timeVisible: true, secondsVisible: false, rightOffset: 4 },
    crosshair: { mode: LWC.CrosshairMode.Normal },
  });

  var candles = chart.addSeries(LWC.CandlestickSeries, {
    upColor: COLORS.up, downColor: COLORS.down, borderVisible: false,
    wickUpColor: COLORS.up, wickDownColor: COLORS.down,
  });
  var volume = chart.addSeries(LWC.HistogramSeries, {
    priceScaleId: "", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false,
  });
  volume.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  var markers = LWC.createSeriesMarkers(candles, []);

  var overlays = {};   // id -> line series
  var priceLines = [];
  var state = { key: null, last: null, lastTick: null, tfSeconds: 60 };

  function fmtTime(locale) {
    var full = new Intl.DateTimeFormat(locale, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
    return function (t) { return full.format(new Date(t * 1000)); };
  }

  function tickFormatter(locale) {
    var hm = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit" });
    var dm = new Intl.DateTimeFormat(locale, { day: "2-digit", month: "short" });
    var mo = new Intl.DateTimeFormat(locale, { month: "short", year: "2-digit" });
    var yr = new Intl.DateTimeFormat(locale, { year: "numeric" });
    return function (t, type) {
      var d = new Date(t * 1000);
      if (type === 0) return yr.format(d);
      if (type === 1) return mo.format(d);
      if (type === 2) return dm.format(d);
      return hm.format(d);
    };
  }

  function text(node, cls, value) {
    var s = document.createElement("span");
    if (cls) s.className = cls;
    s.textContent = value;
    node.appendChild(s);
    return s;
  }

  function showBadge(p) {
    badge.textContent = "";
    var kind = ["live", "delayed", "historical", "simulated"].indexOf(p.kind) >= 0 ? p.kind : "unknown";
    text(badge, "kind " + kind, p.kindLabel || kind.toUpperCase());
    text(badge, null, "  " + [p.contract, p.timeframe, p.provider].filter(Boolean).join(" · "));
    if (p.note) {
      badge.appendChild(document.createElement("br"));
      text(badge, "sub", p.note);
    }
  }

  function clearDecorations() {
    priceLines.forEach(function (l) { candles.removePriceLine(l); });
    priceLines = [];
    Object.keys(overlays).forEach(function (id) { chart.removeSeries(overlays[id]); });
    overlays = {};
  }

  function render(p) {
    var locale = p.locale || "ro-RO";
    chart.applyOptions({
      localization: { locale: locale, timeFormatter: fmtTime(locale) },
      timeScale: { tickMarkFormatter: tickFormatter(locale), secondsVisible: p.tfSeconds < 60 },
    });
    candles.applyOptions({ priceFormat: { type: "price", precision: p.precision, minMove: p.minMove } });
    state.tfSeconds = p.tfSeconds;
    showBadge(p);

    var bars = p.bars || [];
    if (!bars.length) { empty(p.emptyText || ""); }
    else { emptyEl.style.display = "none"; }

    candles.setData(bars.map(function (b) {
      var c = { time: b.time, open: b.open, high: b.high, low: b.low, close: b.close };
      if (b.gap) { c.color = b.close >= b.open ? COLORS.gapUp : COLORS.gapDown; c.wickColor = c.color; }
      return c;
    }));
    volume.setData(bars.map(function (b) {
      return { time: b.time, value: b.volume, color: b.close >= b.open ? COLORS.volUp : COLORS.volDown };
    }));
    state.last = bars.length ? Object.assign({}, bars[bars.length - 1]) : null;
    state.lastTick = null;

    clearDecorations();
    (p.overlays || []).forEach(function (o) {
      var s = chart.addSeries(LWC.LineSeries, {
        color: o.color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false, title: o.title,
      });
      s.setData(o.points);
      overlays[o.id] = s;
    });
    (p.levels || []).forEach(function (l) {
      priceLines.push(candles.createPriceLine({
        price: l.price, color: l.color, lineWidth: 1, axisLabelVisible: true, title: l.title,
        lineStyle: l.dashed ? LWC.LineStyle.Dashed : LWC.LineStyle.Solid,
      }));
    });
    markers.setMarkers(p.markers || []);

    // A new instrument / timeframe / source starts at the latest bars; a refresh keeps the user's zoom.
    var key = [p.root, p.contract, p.timeframe, p.provider].join("|");
    if (key !== state.key) { chart.timeScale().fitContent(); chart.timeScale().scrollToRealTime(); }
    state.key = key;
  }

  function tick(price, t) {
    var b = state.last;
    if (!b || !(price > 0) || t < b.time || t >= b.time + state.tfSeconds) return false;
    if (state.lastTick && t < state.lastTick) return false;  // an older trade never overwrites a newer one
    state.lastTick = t;
    b.close = price;
    if (price > b.high) b.high = price;
    if (price < b.low) b.low = price;
    candles.update({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close });
    return true;
  }

  function empty(msg) {
    emptyEl.textContent = msg;
    emptyEl.style.display = msg ? "flex" : "none";
  }

  window.atlas = { render: render, tick: tick, empty: empty, ready: true };
})();
