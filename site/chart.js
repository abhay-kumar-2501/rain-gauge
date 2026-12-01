/* Rain Gauge hero chart: vanilla SVG drawn from data/curves.json (written by `make figures`). */
(function () {
  "use strict";

  var NS = "http://www.w3.org/2000/svg";
  var X0 = 2, X1 = 12;
  var root = document.getElementById("chart");
  var readout = document.getElementById("readout");
  if (!root) return;

  var state = { data: null, show: { storm: true, dry: true }, illus: false, zoom: false, f: 0.10, cursor: null, width: 0 };

  function el(name, attrs, parent) {
    var n = document.createElementNS(NS, name);
    for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function text(parent, x, y, str, attrs) {
    var t = el("text", Object.assign({ x: x, y: y }, attrs || {}), parent);
    t.textContent = str;
    return t;
  }
  function fmt(v, d) { return (Math.round(v * Math.pow(10, d)) / Math.pow(10, d)).toFixed(d); }

  /* The injection model on the real dry curve (pipeline.analysis.injection.inject, expected
     mode): a fraction f of each raw bin in the fast window 3.8-5.5 ms moves 2.5 ms later.
     The curve has its baseline level subtracted, so the moved amount is f * (y + baseline). */
  function illustration(d, f) {
    var inj = d.injection, y = d.dry.slice();
    for (var i = inj.source_start; i < inj.source_stop; i++) {
      var moved = f * (d.dry[i] + inj.dry_baseline);
      y[i] -= moved;
      y[i + inj.shift_bins] += moved;
    }
    return y;
  }

  function fail() {
    root.innerHTML = "";
    var img = document.createElement("img");
    img.className = "fallback";
    img.src = "img/hero_rain_vs_dry.png";
    img.width = 1800; img.height = 1035;
    img.alt = document.getElementById("chart-desc").textContent;
    root.appendChild(img);
    readout.textContent = "";
    document.querySelector(".controls").hidden = true;
    document.querySelector(".whatif").hidden = true;
  }

  function draw() {
    var d = state.data;
    if (!d) return;
    var W = Math.max(280, Math.round(root.clientWidth));
    var H = Math.max(200, Math.round(root.clientHeight));
    state.width = W;
    var narrow = W < 520;
    var m = { l: narrow ? 36 : 54, r: 8, t: 14, b: narrow ? 38 : 44 };
    var iw = W - m.l - m.r, ih = H - m.t - m.b;

    var ill = state.illus ? illustration(d, state.f) : null;
    var series = [];
    if (state.show.dry) series.push(d.dry);
    if (state.show.storm) series.push(d.storm);
    if (ill) series.push(ill);
    // Fixed y range from both real curves so toggling never rescales the chart.
    var lo = Math.min(Math.min.apply(null, d.dry), Math.min.apply(null, d.storm));
    var hi = Math.max(Math.max.apply(null, d.dry), Math.max.apply(null, d.storm));
    if (ill) { lo = Math.min(lo, Math.min.apply(null, ill)); hi = Math.max(hi, Math.max.apply(null, ill)); }
    var y0 = Math.floor(lo) - 0.2, y1 = hi * 1.1;
    if (state.zoom) {
      // Zoomed y axis for the fiber zone; the 4 ms peak runs off the top (clipped).
      var tail = 0;
      for (var q = 0; q < d.lag_ms.length; q++) {
        if (d.lag_ms[q] < d.windows.slow_ms[0]) continue;
        tail = Math.max(tail, d.dry[q], d.storm[q], ill ? ill[q] : 0);
      }
      y0 = -0.5; y1 = Math.max(1, tail * 1.35);
    }

    function sx(x) { return m.l + (x - X0) / (X1 - X0) * iw; }
    function sy(y) { return m.t + (1 - (y - y0) / (y1 - y0)) * ih; }
    state.sx = sx; state.sy = sy; state.m = m; state.iw = iw; state.ih = ih;

    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, "aria-hidden": "true", focusable: "false" });

    // defs: arrowhead
    var defs = el("defs", {}, svg);
    var mk = el("marker", { id: "arrowhead", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7", markerHeight: "7", orient: "auto-start-reverse" }, defs);
    el("path", { d: "M0 0 L10 5 L0 10 z", "class": "c-arrowhead" }, mk);

    var clip = el("clipPath", { id: "plot-clip" }, defs);
    el("rect", { x: m.l, y: m.t - 2, width: iw, height: ih + 4 }, clip);

    // fiber zone
    var fz = d.windows.slow_ms;
    el("rect", { "class": "c-fiber", x: sx(fz[0]), y: m.t, width: sx(fz[1]) - sx(fz[0]), height: ih }, svg);

    // grid + y ticks
    var step = (y1 - y0) > 6 ? 2 : (y1 - y0) > 2.5 ? 1 : 0.5;
    for (var g = Math.ceil(y0 / step) * step; g <= y1; g += step) {
      el("line", { "class": g === 0 ? "c-axis" : "c-grid", x1: m.l, x2: m.l + iw, y1: sy(g), y2: sy(g) }, svg);
      text(svg, m.l - 6, sy(g) + 4, (step < 1 ? g.toFixed(1) : g) + "%", { "text-anchor": "end", "font-size": narrow ? 10 : 11.5 });
    }
    // fiber marker
    el("line", { "class": "c-fiber-line", x1: sx(d.windows.fiber_ms), x2: sx(d.windows.fiber_ms), y1: m.t, y2: m.t + ih }, svg);

    // x axis
    el("line", { "class": "c-axis", x1: m.l, x2: m.l + iw, y1: m.t + ih, y2: m.t + ih }, svg);
    var ticks = narrow ? [2, 4, 6.5, 9, 12] : [2, 3, 4, 5, 6, 6.5, 7, 8, 9, 10, 11, 12];
    ticks.forEach(function (t) {
      el("line", { "class": "c-axis", x1: sx(t), x2: sx(t), y1: m.t + ih, y2: m.t + ih + 4 }, svg);
      var lab = text(svg, sx(t), m.t + ih + (narrow ? 15 : 17), String(t), { "text-anchor": "middle", "font-size": narrow ? 10.5 : 12 });
      if (t === 6.5) lab.setAttribute("class", "c-fiber-text");
    });
    text(svg, m.l + iw / 2, H - 4, "Delay after a price move in Chicago (milliseconds)", { "text-anchor": "middle", "font-size": narrow ? 10.5 : 12.5 });
    if (!narrow) {
      var yl = text(svg, 0, 0, "Share of New Jersey's reaction (% per " + d.bin_ms + " ms)", { "text-anchor": "middle", "font-size": 11 });
      yl.setAttribute("transform", "translate(11 " + (m.t + ih / 2) + ") rotate(-90)");
    }

    // curves
    function path(y, cls) {
      var p = "";
      for (var i = 0; i < d.lag_ms.length; i++) p += (i ? "L" : "M") + sx(d.lag_ms[i]).toFixed(1) + " " + sy(y[i]).toFixed(1);
      return el("path", { d: p, "class": cls, "clip-path": "url(#plot-clip)" }, svg);
    }
    if (state.show.dry) path(d.dry, "c-dry");
    if (state.show.storm) path(d.storm, "c-storm");
    if (ill) path(ill, "c-illus");

    // annotations
    var peakX = 3.975, peakY = Math.max(d.storm[d.lag_ms.indexOf(peakX)] || hi * 0.9, 0);
    var lx = sx(narrow ? 4.6 : 2.15), ly = sy(hi * 0.86);
    var fs = narrow ? 11.5 : 14;
    if (state.zoom) {
      text(svg, sx(2.1), m.t + 12, "Zoomed in: the 4 ms peak is off the top", { "font-size": narrow ? 10.5 : 12, "class": "c-label" });
    } else {
      var lab = narrow ? ["\u2190 Microwave peak:", "just under 4 ms"] : ["Microwave:", "just under", "4 ms"];
      lab.forEach(function (s, i) {
        text(svg, lx, ly + i * fs * 1.2, s, { "text-anchor": "start", "font-size": fs, "class": "c-label" });
      });
      if (!narrow) {
        el("path", { "class": "c-arrow", d: "M" + (lx + fs * 5.2) + " " + (ly - fs * 0.35) + " Q " + sx(3.6) + " " + (sy(peakY) - 2) + " " + (sx(peakX) - 5) + " " + sy(peakY * 0.97), "marker-end": "url(#arrowhead)" }, svg);
      }
    }

    var cx = (sx(fz[0]) + sx(fz[1])) / 2, cy = sy(hi * (narrow ? 0.5 : 0.62));
    var lines = narrow ? ["Fiber zone:", "a slowdown", "would show", "a bump here"]
                       : ["If rain pushed", "traffic onto fiber,", "a bump would", "appear here."];
    var fs2 = narrow ? 11 : 13.5;
    if (!state.zoom) lines.forEach(function (s, i) { text(svg, cx, cy + i * fs2 * 1.25, s, { "text-anchor": "middle", "font-size": fs2, "class": "c-fiber-text" }); });

    if (ill) {
      var k = d.injection.source_start + d.injection.shift_bins;
      var bump = Math.max.apply(null, ill.slice(k, k + 10));
      var bx = sx(state.zoom ? 7.0 : d.lag_ms[k] + 0.12);
      var by = state.zoom ? sy(bump * 0.8) : sy(bump) - 6;
      text(svg, bx, by, "illustration", { "font-size": narrow ? 10.5 : 12, "class": "c-label", "font-style": "italic" });
    }

    // cursor layer
    var cur = el("g", { "class": "c-cur" }, svg);
    state.curLayer = cur;

    root.replaceChildren(svg);
    renderCursor();
  }

  function nearestIndex(x) {
    var d = state.data, best = 0, bd = Infinity;
    for (var i = 0; i < d.lag_ms.length; i++) { var dd = Math.abs(d.lag_ms[i] - x); if (dd < bd) { bd = dd; best = i; } }
    return best;
  }

  function renderCursor() {
    var g = state.curLayer, d = state.data;
    if (!g || !d) return;
    while (g.firstChild) g.removeChild(g.firstChild);
    var i = state.cursor;
    if (i == null) return;
    var x = state.sx(d.lag_ms[i]);
    el("line", { "class": "c-cursor", x1: x, x2: x, y1: state.m.t, y2: state.m.t + state.ih }, g);
    var top = state.m.t, bot = state.m.t + state.ih;
    function dot(cls, v) { var cy = state.sy(v); if (cy >= top && cy <= bot) el("circle", { "class": cls, cx: x, cy: cy, r: 4.5 }, g); }
    if (state.show.dry) dot("c-dot-dry", d.dry[i]);
    if (state.show.storm) dot("c-dot-storm", d.storm[i]);

    var ms = fmt(d.lag_ms[i] - d.bin_ms / 2, 2);
    var parts = [];
    if (state.show.storm) parts.push('<span class="r-storm">storm ' + fmt(d.storm[i], 1) + "%</span>");
    if (state.show.dry) parts.push('<span class="r-dry">dry ' + fmt(d.dry[i], 1) + "%</span>");
    readout.innerHTML = "At " + ms + "–" + fmt(d.lag_ms[i] + d.bin_ms / 2, 2) + " ms: " + parts.join(", ") + " of the reaction";
  }

  function setCursorFromEvent(ev) {
    var r = root.getBoundingClientRect();
    var px = (ev.clientX - r.left) * (state.width / r.width);
    var x = X0 + (px - state.m.l) / state.iw * (X1 - X0);
    if (x < X0 || x > X1) return;
    state.cursor = nearestIndex(x);
    renderCursor();
  }

  root.addEventListener("pointermove", function (ev) { if (state.data) setCursorFromEvent(ev); });
  root.addEventListener("pointerdown", function (ev) { if (state.data) setCursorFromEvent(ev); });
  root.addEventListener("keydown", function (ev) {
    var d = state.data;
    if (!d) return;
    var n = d.lag_ms.length, fresh = state.cursor == null;
    var i = fresh ? d.lag_ms.indexOf(3.975) : state.cursor;
    var stepBins = fresh ? 0 : ev.shiftKey ? 10 : 1;
    if (ev.key === "ArrowRight") i = Math.min(n - 1, i + stepBins);
    else if (ev.key === "ArrowLeft") i = Math.max(0, i - stepBins);
    else if (ev.key === "Home") i = 0;
    else if (ev.key === "End") i = n - 1;
    else return;
    ev.preventDefault();
    state.cursor = i;
    renderCursor();
  });

  // line toggles: at least one line always stays on
  Array.prototype.forEach.call(document.querySelectorAll(".seg"), function (b) {
    b.addEventListener("click", function () {
      var key = b.getAttribute("data-show"), other = key === "storm" ? "dry" : "storm";
      var on = !state.show[key];
      if (!on && !state.show[other]) { state.show[other] = true; }
      state.show[key] = on;
      document.querySelectorAll(".seg").forEach(function (s) { s.setAttribute("aria-pressed", String(state.show[s.getAttribute("data-show")])); });
      draw();
    });
  });

  var btn = document.getElementById("whatif-btn"), panel = document.getElementById("whatif-panel");
  var slider = document.getElementById("whatif-f"), wtext = document.getElementById("whatif-text");
  function labelIllus() {
    wtext.textContent = "Illustration: what " + Math.round(state.f * 100) + "% of fast reactions delayed to fiber would look like";
  }
  btn.addEventListener("click", function () {
    state.illus = !state.illus;
    btn.setAttribute("aria-pressed", String(state.illus));
    btn.textContent = state.illus ? "Hide the illustration" : "What would a fiber slowdown look like?";
    panel.hidden = !state.illus;
    draw();
  });
  var zbtn = document.getElementById("zoom-btn");
  zbtn.addEventListener("click", function () {
    state.zoom = !state.zoom;
    zbtn.setAttribute("aria-pressed", String(state.zoom));
    zbtn.textContent = state.zoom ? "Show the whole curve" : "Zoom in on the fiber zone";
    draw();
  });
  slider.addEventListener("input", function () {
    state.f = Number(slider.value) / 100;
    slider.setAttribute("aria-valuetext", slider.value + " percent of fast reactions delayed");
    labelIllus();
    draw();
  });

  var raf = 0;
  if ("ResizeObserver" in window) {
    new ResizeObserver(function () {
      if (Math.round(root.clientWidth) === state.width) return;
      cancelAnimationFrame(raf); raf = requestAnimationFrame(draw);
    }).observe(root);
  } else {
    window.addEventListener("resize", function () { cancelAnimationFrame(raf); raf = requestAnimationFrame(draw); });
  }

  fetch("data/curves.json")
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then(function (d) {
      if (!d.lag_ms || d.lag_ms.length !== d.dry.length || d.dry.length !== d.storm.length) throw new Error("bad data");
      state.data = d;
      draw();
    })
    .catch(fail);
})();
