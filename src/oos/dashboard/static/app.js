/* Orchestration OS dashboard. Plain JS, no dependencies.
 * Data comes from window.__OOS__ (single-file build) or data/dashboard.json + data/replays.json (site build). */
(() => {
  "use strict";

  // ------------------------------------------------------------------ helpers
  const $ = (s, r = document) => r.querySelector(s);
  const NS = "http://www.w3.org/2000/svg";
  function h(tag, attrs = {}, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "html") el.innerHTML = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
    return el;
  }
  const svgEl = (markup) => { const t = document.createElement("template"); t.innerHTML = markup.trim(); return t.content.firstChild; };
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const fmt = (x, d = 0) => (x == null || Number.isNaN(x) ? "–" :
    Number(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const fmtS = (x, d = 0) => (x == null ? "–" : (x > 0 ? "+" : x < 0 ? "−" : "") + fmt(Math.abs(x), d));
  const auto = (x) => (x == null ? "–" : Math.abs(x) >= 100 ? fmt(x, 0) : Math.abs(x) >= 1 ? fmt(x, 1) : fmt(x, 2));
  const pct = (x, d = 0) => (x == null ? "–" : fmt(x * 100, d) + "%");
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
  const lerp = (a, b, f) => a + (b - a) * f;
  function clockFn(c0) {
    const [H, M] = c0.split(":").map(Number);
    return (t) => {
      let tot = H * 60 + M + Math.round(t);
      const day = Math.floor(tot / 1440); tot -= day * 1440;
      const s = String(Math.floor(tot / 60)).padStart(2, "0") + ":" + String(tot % 60).padStart(2, "0");
      return day ? `${s} +${day}d` : s;
    };
  }
  const durH = (m) => (m < 60 ? `${Math.round(m)} min` : `${fmt(m / 60, m < 600 ? 1 : 0)} h`);
  function u16(b64) {
    const bin = atob(b64); const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    return new Uint16Array(u8.buffer);
  }
  const store = {
    get(k, d) { try { const v = localStorage.getItem("oos:" + k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem("oos:" + k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
  };
  const C = { tide: "#3fd0c9", sodium: "#f2a93b", mooring: "#f2545b", hull: "#6c8cff", good: "#7ad88f",
    ink: "#e8f1f8", muted: "#94a9bb", faint: "#5d7487", violet: "#b48cff" };
  const PLAN_COLORS = ["#94a9bb", "#6c8cff", "#3fd0c9", "#f2a93b", "#b48cff", "#7ad88f", "#ff9d7a", "#f2545b", "#5bc0ff", "#e0d46a",
    "#ff7ac0", "#8be0c9", "#c9a26b"];

  // ------------------------------------------------------------------ svg chart kit
  function ticks(a, b, n = 5) {
    const span = b - a || 1; const step0 = span / n; const mag = 10 ** Math.floor(Math.log10(step0));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0) || step0;
    const out = []; for (let v = Math.ceil(a / step) * step; v <= b + 1e-9; v += step) out.push(+v.toFixed(10));
    return out;
  }

  /** Line chart with optional bands, marks, playhead and click-to-seek. */
  function lineChart(o) {
    const W = o.w || 900, H = o.h || 200, L = o.left ?? 48, R = o.right ?? 14, T = o.top ?? 12, B = o.bottom ?? 26;
    const xs = o.series.flatMap((s) => s.xs); const ys = o.series.flatMap((s) => s.ys).filter((v) => v != null);
    const x0 = o.x0 ?? Math.min(...xs), x1 = o.x1 ?? Math.max(...xs);
    const y0 = o.y0 ?? Math.min(0, ...ys), y1 = o.y1 ?? (Math.max(...ys) * 1.05 || 1);
    const X = (x) => L + ((x - x0) / (x1 - x0 || 1)) * (W - L - R);
    const Y = (y) => T + (1 - (y - y0) / (y1 - y0 || 1)) * (H - T - B);
    let g = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.label || "chart")}">`;
    for (const v of ticks(y0, y1, o.yt || 4)) g += `<line class="gr" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text class="tx" x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${esc((o.yfmt || auto)(v))}</text>`;
    for (const v of ticks(x0, x1, o.xt || 7)) g += `<text class="tx" x="${X(v)}" y="${H - 7}" text-anchor="middle">${esc((o.xfmt || auto)(v))}</text>`;
    for (const b of o.bands || []) g += `<rect x="${X(b.x0)}" y="${T}" width="${Math.max(1, X(b.x1) - X(b.x0))}" height="${H - T - B}" fill="${b.color}" opacity="${b.op ?? 0.18}"><title>${esc(b.title || "")}</title></rect>`;
    for (const s of o.series) {
      let d = ""; let pen = false;
      s.xs.forEach((x, i) => { const y = s.ys[i]; if (y == null) { pen = false; return; } d += `${pen ? "L" : "M"}${X(x).toFixed(1)},${Y(y).toFixed(1)}`; pen = true; });
      if (s.area) g += `<path d="${d}L${X(s.xs[s.xs.length - 1])},${Y(y0)}L${X(s.xs[0])},${Y(y0)}Z" fill="${s.color}" opacity="0.12"/>`;
      g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2}" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""} stroke-linejoin="round"><title>${esc(s.name || "")}</title></path>`;
    }
    for (const m of o.marks || []) g += `<line x1="${X(m.x)}" x2="${X(m.x)}" y1="${m.tick ? H - B - 9 : T}" y2="${H - B}" stroke="${m.color}" stroke-width="${m.tick ? 1.2 : 1.6}" ${m.dash ? `stroke-dasharray="${m.dash}"` : ""} opacity="${m.tick ? 0.7 : 0.9}"><title>${esc(m.title || "")}</title></line>`;
    g += `<line class="ax" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>`;
    if (o.ylabel) g += `<text class="tx" x="${L}" y="${T - 2}">${esc(o.ylabel)}</text>`;
    if (o.playhead) g += `<line class="ph" x1="${L}" x2="${L}" y1="${T}" y2="${H - B}"/>`;
    g += `<rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/></svg>`;
    const el = svgEl(g);
    const ph = el.querySelector(".ph");
    if (o.onSeek) el.querySelector(".hit").addEventListener("click", (e) => {
      const r = el.getBoundingClientRect(); const fx = ((e.clientX - r.left) / r.width) * W;
      o.onSeek(clamp(x0 + ((fx - L) / (W - L - R)) * (x1 - x0), x0, x1));
    });
    return { el, setPlayhead(x) { if (ph) { const px = X(clamp(x, x0, x1)); ph.setAttribute("x1", px); ph.setAttribute("x2", px); } } };
  }

  /** Horizontal bars with confidence whiskers. items: {label, v, lo, hi, color, sub} */
  function barsCI(items, o = {}) {
    const W = o.w || 640, row = o.row || 26, L = o.left || 190, R = 70, T = 8;
    const H = T + items.length * row + 22;
    const vals = items.flatMap((d) => [d.v, d.lo, d.hi]).filter((v) => v != null);
    const log = o.log && Math.min(...vals) > 0;
    const vmax = Math.max(...vals, o.ref ?? 0) * 1.04; const vmin = log ? Math.min(...vals) * 0.8 : Math.min(0, ...vals);
    const X = (v) => log ? L + (Math.log(v / vmin) / Math.log(vmax / vmin)) * (W - L - R) : L + ((v - vmin) / (vmax - vmin || 1)) * (W - L - R);
    let g = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.label || "bar chart")}">`;
    if (o.ref != null) g += `<line x1="${X(o.ref)}" x2="${X(o.ref)}" y1="${T - 4}" y2="${H - 20}" stroke="${C.muted}" stroke-dasharray="3 3"/>`;
    items.forEach((d, i) => {
      const y = T + i * row; const x0 = log ? L : X(Math.max(0, vmin));
      g += `<text class="tl" x="${L - 10}" y="${y + row * 0.62}" text-anchor="end">${esc(d.label)}</text>`;
      if (d.v != null) {
        g += `<rect x="${Math.min(x0, X(d.v))}" y="${y + 5}" width="${Math.max(2, Math.abs(X(d.v) - x0))}" height="${row - 11}" rx="4" fill="${d.color || C.hull}" opacity="${d.dim ? 0.35 : 0.85}"><title>${esc(d.title || "")}</title></rect>`;
        if (d.lo != null && d.hi != null) g += `<line x1="${X(d.lo)}" x2="${X(d.hi)}" y1="${y + row / 2}" y2="${y + row / 2}" stroke="${C.ink}" stroke-width="1.4"/><line x1="${X(d.lo)}" x2="${X(d.lo)}" y1="${y + 8}" y2="${y + row - 8}" stroke="${C.ink}"/><line x1="${X(d.hi)}" x2="${X(d.hi)}" y1="${y + 8}" y2="${y + row - 8}" stroke="${C.ink}"/>`;
        g += `<text class="tx" x="${Math.max(X(d.v), X(d.hi ?? d.v)) + 6}" y="${y + row * 0.62}">${esc(d.sub ?? auto(d.v))}</text>`;
      }
    });
    for (const v of (log ? [] : ticks(vmin, vmax, 5))) g += `<text class="tx" x="${X(v)}" y="${H - 4}" text-anchor="middle">${esc(auto(v))}</text>`;
    if (log) g += `<text class="tx" x="${W - R}" y="${H - 4}" text-anchor="end">log scale</text>`;
    return svgEl(g + "</svg>");
  }

  /** Gantt: rows x time; items {row, s, e, color, label, title, ghost, hatch}. */
  function gantt(o) {
    const W = o.w || 1000, L = 52, R = 10, T = 22, rowH = o.rowH || 26;
    const H = T + o.rows.length * rowH + 8;
    const X = (t) => L + ((t - o.t0) / (o.t1 - o.t0 || 1)) * (W - L - R);
    let g = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.label || "schedule")}"><defs><pattern id="hatch${o.id || ""}" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="6" fill="${C.mooring}" opacity=".7"/></pattern></defs>`;
    for (const v of ticks(o.t0, o.t1, 8)) g += `<line class="gr" x1="${X(v)}" x2="${X(v)}" y1="${T - 4}" y2="${H - 6}"/><text class="tx" x="${X(v)}" y="${T - 8}" text-anchor="middle">${esc(o.clock(v))}</text>`;
    o.rows.forEach((r, i) => { g += `<text class="tl" x="${L - 8}" y="${T + i * rowH + rowH * 0.64}" text-anchor="end">${esc(r)}</text>`; });
    for (const it of o.items) {
      const i = o.rows.indexOf(it.row); if (i < 0) continue;
      const x = X(it.s), w = Math.max(1.5, X(it.e) - X(it.s)), y = T + i * rowH + 3;
      if (it.ghost) { g += `<rect x="${x}" y="${y}" width="${w}" height="${rowH - 6}" rx="4" fill="none" stroke="${C.ink}" stroke-opacity=".45" stroke-dasharray="4 3"><title>${esc(it.title || "")}</title></rect>`; continue; }
      g += `<rect x="${x}" y="${y}" width="${w}" height="${rowH - 6}" rx="4" fill="${it.hatch ? `url(#hatch${o.id || ""})` : it.color}" ${it.hatch ? `stroke="${C.mooring}"` : ""} opacity="${it.op ?? 0.9}"><title>${esc(it.title || "")}</title></rect>`;
      if (it.label && w > 30) g += `<text x="${x + 5}" y="${y + rowH * 0.5}" style="fill:#07131f;font:600 11px var(--display)">${esc(it.label)}</text>`;
    }
    if (o.playhead) g += `<line class="ph" x1="${L}" x2="${L}" y1="${T - 4}" y2="${H - 6}"/>`;
    const el = svgEl(g + "</svg>"); const ph = el.querySelector(".ph");
    return { el, setPlayhead(t) { if (ph) { const px = X(clamp(t, o.t0, o.t1)); ph.setAttribute("x1", px); ph.setAttribute("x2", px); } } };
  }

  /** Dot strip of paired improvements per simulated world. */
  function strip(vals, o = {}) {
    const W = o.w || 620, H = 76, L = 14, R = 14;
    const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals); const pad = (hi - lo) * 0.08 || 1;
    const X = (v) => L + ((v - lo + pad) / (hi - lo + 2 * pad)) * (W - L - R);
    let g = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="paired improvement per simulated world">`;
    g += `<line x1="${X(0)}" x2="${X(0)}" y1="6" y2="${H - 22}" stroke="${C.muted}" stroke-dasharray="3 3"/><text class="tx" x="${X(0)}" y="${H - 6}" text-anchor="middle">no change</text>`;
    vals.forEach((v, i) => { const jit = ((i * 37) % 11) - 5; g += `<circle cx="${X(v)}" cy="${(H - 22) / 2 + jit * 2.2}" r="4.2" fill="${v > 0 ? C.good : v < 0 ? C.mooring : C.muted}" opacity=".85"><title>world ${i}: ${fmtS(v, 1)}</title></circle>`; });
    g += `<text class="tx" x="${L}" y="${H - 6}">${esc(auto(lo))}</text><text class="tx" x="${W - R}" y="${H - 6}" text-anchor="end">${esc(auto(hi))}</text>`;
    return svgEl(g + "</svg>");
  }

  // ------------------------------------------------------------------ app shell
  const TABS = [["overview", "Overview"], ["port", "PortSync"], ["factory", "FactoryOS"], ["data", "Data"], ["method", "How it works"]];
  let D = null; let REPLAYS = null; const built = {};

  function shell() {
    document.body.prepend(h("div", { class: "lights", "aria-hidden": "true" }, h("i"), h("i"), h("i")));
    const bar = h("header", { class: "bar glass" },
      h("div", { class: "mark" }, "Orchestration OS", h("small", {}, "port + factory decision engine")),
      h("nav", { class: "tabs", role: "tablist" }, TABS.map(([id, label]) =>
        h("button", { role: "tab", id: "tab-" + id, "aria-controls": id, onclick: () => go(id) }, label)),
        // the long-form report exists only on the site build, not in the single-file version
        document.querySelector('script[src="data/dashboard.js"]') ? h("a", { class: "tablink", href: "report.html" }, "Report") : null));
    document.body.prepend(bar);
    const main = $("main");
    for (const [id] of TABS) main.append(h("section", { id, role: "tabpanel", "aria-labelledby": "tab-" + id, hidden: true }));
    window.addEventListener("hashchange", () => go(location.hash.slice(1) || "overview", false));
  }

  function go(id, push = true) {
    if (!TABS.some(([t]) => t === id)) id = "overview";
    if (push) history.replaceState(null, "", "#" + id);
    for (const [t] of TABS) {
      $("#" + t).hidden = t !== id;
      $("#tab-" + t).setAttribute("aria-selected", String(t === id));
    }
    if (!built[id]) { built[id] = true; ({ overview, port, factory, data, method })[id]($("#" + id)); }
    window.scrollTo({ top: 0 });
  }

  // ------------------------------------------------------------------ shared decision panel
  function planLabel(p) { return p.id; }

  function decisionUI(root, ev, o) {
    const specs = Object.fromEntries(ev.kpis.map((k) => [k.name, k]));
    const inc = ev.plans.find((p) => p.id === ev.incumbent);
    const colorOf = Object.fromEntries(ev.plans.map((p, i) => [p.id, PLAN_COLORS[i % PLAN_COLORS.length]]));
    let profile = ev.profile; let selected = ev.recommended;
    const audit = store.get(o.key + ":audit", []);

    function selectFor(pr) {
      const cands = ev.plans.filter((p) => p.id !== ev.incumbent && !p.errors.length && (p.scores[pr] - inc.scores[pr]) >= 0.02 && p.p_better >= 0.7);
      if (!cands.length) return { id: ev.incumbent, why: "no plan clears the threshold (score gain ≥ 0.02 and P(better) ≥ 0.70): keep the current plan" };
      const pool = cands.filter((p) => p.pareto).length ? cands.filter((p) => p.pareto) : cands;
      const best = pool.reduce((a, b) => (b.scores[pr] > a.scores[pr] ? b : a));
      return { id: best.id, why: `best plan on the Pareto front under '${pr}' that clears the threshold` };
    }

    const profSeg = h("div", { class: "seg", role: "group", "aria-label": "Operator profile" });
    const recLine = h("p", { class: "muted", style: "margin-top:10px" });
    const tableWrap = h("div", { class: "scroll" });
    const kpiSel = h("select", { "aria-label": "KPI to compare" }, ev.kpis.map((k) => h("option", { value: k.name }, k.label)));
    kpiSel.value = ev.primary;
    const kpiWrap = h("div");
    const stripWrap = h("div"); const stripNote = h("p", { class: "muted", style: "font-size:13.5px" });
    const detail = h("div");
    const auditBox = h("div", { class: "audit" });

    function renderProfiles() {
      profSeg.replaceChildren(...ev.profiles.map((p) => h("button", {
        "aria-pressed": String(p.name === profile), title: p.label + "\nweights: " + JSON.stringify(p.weights),
        onclick: () => { profile = p.name; const s = selectFor(profile); selected = s.id; renderAll(); },
      }, p.name)));
      const s = selectFor(profile);
      recLine.innerHTML = `Under <b>${esc(profile)}</b>: ${s.id === ev.incumbent ? "keep the current plan" : `adopt <b>${esc(s.id)}</b>`}. <span>${esc(s.why)}.</span>`;
    }

    function renderTable() {
      const s = selectFor(profile);
      const cols = o.cols;
      const head = h("tr", {}, h("th", {}, "Plan"), h("th", { class: "l" }, "Source"), h("th", {}, "Valid"), h("th", { title: "Share of paired simulated worlds where the plan beats the current plan on the primary KPI" }, "P(better)"),
        h("th", { title: "Profile score: weighted relative improvement vs the current plan" }, "Score"), cols.map((c) => h("th", { title: specs[c].label }, o.short[c] || c)));
      const rows = ev.plans.map((p) => h("tr", {
        class: [p.id === selected ? "sel" : "", p.id === s.id ? "rec" : ""].join(" "), tabindex: 0,
        onclick: () => { selected = p.id; renderAll(); },
        onkeydown: (e) => { if (e.key === "Enter") { selected = p.id; renderAll(); } },
      },
      h("td", {}, h("span", { style: `display:inline-block;width:9px;height:9px;border-radius:50%;background:${colorOf[p.id]};margin-right:8px` }), planLabel(p), p.pareto ? h("span", { class: "chip", style: "margin-left:6px", title: "On the Pareto front: no other plan is at least as good on every decision KPI" }, "Pareto") : null),
      h("td", { class: "l muted" }, p.source),
      h("td", {}, p.errors.length ? h("span", { class: "chip no", title: p.errors.join("\n") }, `${p.errors.length} errors`) : h("span", { class: "chip ok" }, "valid")),
      h("td", {}, p.id === ev.incumbent ? "–" : fmt(p.p_better, 2)),
      h("td", { class: p.scores[profile] > 0.0001 ? "good" : p.scores[profile] < -0.0001 ? "bad" : "" }, fmtS(p.scores[profile], 3)),
      cols.map((c) => { const k = p.kpis[c]; const better = p.id !== ev.incumbent && k.d > 1e-9; const worse = p.id !== ev.incumbent && k.d < -1e-9;
        return h("td", { class: better ? "good" : worse ? "bad" : "", title: `95% CI ${auto(k.lo)} to ${auto(k.hi)}` }, auto(k.mean)); })));
      tableWrap.replaceChildren(h("table", { class: "tbl" }, h("thead", {}, head), h("tbody", {}, rows)));
    }

    function renderKPI() {
      const k = kpiSel.value; const sp = specs[k];
      kpiWrap.replaceChildren(barsCI(ev.plans.map((p) => ({
        label: p.id, v: p.kpis[k].mean, lo: p.kpis[k].lo, hi: p.kpis[k].hi, color: colorOf[p.id], dim: p.errors.length > 0,
        sub: `${auto(p.kpis[k].mean)} ${sp.unit}`, title: `${p.id}: ${auto(p.kpis[k].mean)} ${sp.unit} (95% CI ${auto(p.kpis[k].lo)} to ${auto(p.kpis[k].hi)})`,
      })), { ref: inc.kpis[k].mean, log: o.logKPIs && o.logKPIs.includes(k), label: sp.label, w: 640 }));
    }

    function renderStrip() {
      const p = ev.plans.find((x) => x.id === selected); const sp = specs[ev.primary];
      if (p.id === ev.incumbent) { stripWrap.replaceChildren(h("p", { class: "muted" }, "This is the current plan: pick another row to see how it does in each simulated world.")); stripNote.textContent = ""; return; }
      const a = inc.raw[ev.primary], b = p.raw[ev.primary];
      const imp = a.map((v, i) => (sp.dir === "min" ? v - b[i] : b[i] - v));
      const wins = imp.filter((v) => v > 1e-6).length;
      stripWrap.replaceChildren(strip(imp));
      stripNote.innerHTML = `${esc(p.id)} improves <b>${esc(sp.label.toLowerCase())}</b> in <b>${wins} of ${imp.length}</b> simulated worlds (same arrivals, failures and handling times for both plans). Mean ${fmtS(p.kpis[ev.primary].d, 1)} ${esc(sp.unit)}, 95% CI ${fmtS(p.kpis[ev.primary].dlo, 1)} to ${fmtS(p.kpis[ev.primary].dhi, 1)}.`;
    }

    function renderDetail() {
      const p = ev.plans.find((x) => x.id === selected);
      const chips = [h("span", { class: "chip" }, p.source), p.solve_s != null ? h("span", { class: "chip" }, `planned in ${p.solve_s}s`) : null,
        h("span", { class: "chip" }, `${p.n_changed} changes vs current`)];
      const changes = p.changes.length ? h("ul", { class: "list" }, p.changes.map((c) => h("li", {}, c))) : h("p", { class: "muted" }, p.id === ev.incumbent ? "Current plan." : "No structural changes.");
      const issues = [...p.errors.map((m) => h("li", { class: "bad" }, m)), ...p.warnings.slice(0, 6).map((m) => h("li", { class: "muted" }, m))];
      detail.replaceChildren(
        h("header", {}, h("h3", {}, `Plan ${p.id}`), ...chips),
        o.gantt(p, inc, colorOf),
        h("div", { class: "grid cols-2", style: "margin-top:14px" },
          h("div", {}, h("h3", { style: "margin-bottom:6px" }, "What changes"), changes),
          h("div", {}, h("h3", { style: "margin-bottom:6px" }, "Validator findings"), issues.length ? h("ul", { class: "list" }, issues) : h("p", { class: "muted" }, "No violations or warnings."))));
    }

    function renderAudit() {
      auditBox.replaceChildren(...(audit.length ? audit.slice().reverse().map((a) => h("div", {}, h("b", {}, a.decision), ` ${a.plan} under ${a.profile}`, h("span", { class: "muted" }, `  ${new Date(a.ts).toLocaleString()}`)))
        : [h("p", { class: "muted" }, "No decisions yet. Approve or reject the recommendation to record one.")]));
    }
    function decide(decision, plan) {
      const p = ev.plans.find((x) => x.id === plan);
      if (decision !== "Rejected" && p && p.errors.length) { auditBox.prepend(h("div", { class: "bad" }, `${plan} breaks hard constraints and cannot be approved.`)); return; }
      audit.push({ decision, plan, profile, ts: Date.now() });
      store.set(o.key + ":audit", audit.slice(-30)); renderAudit();
    }

    function renderAll() { renderProfiles(); renderTable(); renderKPI(); renderStrip(); renderDetail(); }
    kpiSel.addEventListener("change", renderKPI);

    root.append(
      h("div", { class: "grid cols-main" },
        h("div", { class: "glass panel" },
          h("header", {}, h("h2", {}, "Candidate plans"), h("p", {}, `${ev.plans.length} plans, each simulated in the same ${ev.n_seeds} worlds. Click a row to inspect it.`)),
          tableWrap,
          h("p", { class: "note" }, "Green/red = better/worse than the current plan (simulated mean). Hover a value for its 95% interval.")),
        h("aside", { class: "glass panel" },
          h("header", {}, h("h2", {}, "Operator profile")), profSeg, recLine,
          h("div", { style: "display:flex;gap:8px;margin-top:14px;flex-wrap:wrap" },
            h("button", { class: "btn primary", onclick: () => decide("Approved", selectFor(profile).id) }, "Approve recommendation"),
            h("button", { class: "btn", onclick: () => decide("Overrode with", selected) }, "Choose selected plan instead"),
            h("button", { class: "btn warn", onclick: () => decide("Rejected", selectFor(profile).id) }, "Reject")),
          h("h3", { style: "margin:16px 0 6px" }, "Decision log"), auditBox,
          h("p", { class: "note" }, "Decisions are kept in this browser only. In the CLI they go to the SQLite audit log."))),
      h("div", { class: "grid cols-2", style: "margin-top:16px" },
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "Compare a KPI"), h("span", { class: "spacer" }), kpiSel), kpiWrap,
          h("p", { class: "note" }, "Bars: mean over simulated worlds. Whiskers: 95% bootstrap interval. Dashed line: current plan.")),
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "Does it win in every world?")), stripWrap, stripNote)),
      h("div", { class: "glass panel", style: "margin-top:16px" }, detail),
      h("div", { class: "glass panel", style: "margin-top:16px" },
        h("header", {}, h("h2", {}, "Explanation the operator sees"), h("p", {}, "Template text. Every number is traced to the structured facts, and an LLM rewrite is rejected if it adds one.")),
        h("div", { class: "expl" }, ev.explanation)));
    renderAll(); renderAudit();
  }

  // ------------------------------------------------------------------ port replay engine
  class PortTheatre {
    constructor(state, rep, label, kind) {
      this.s = state; this.r = rep; this.label = label; this.kind = kind; this.clock = clockFn(state.clock0);
      const ts = rep.tscale || 10;
      const a = u16(rep.trips.a), t0 = u16(rep.trips.ts), t1 = u16(rep.trips.te), x = u16(rep.trips.x), y = u16(rep.trips.y);
      const n = rep.trips.n; const nA = rep.agv_ids.length;
      this.byAgv = Array.from({ length: nA }, () => []);
      this.tr = { agv: new Uint16Array(n), loaded: new Uint8Array(n), ts: new Float32Array(n), te: new Float32Array(n), x: x, y: y, ox: new Float32Array(n), oy: new Float32Array(n) };
      const last = rep.agv0.map((p) => p.slice());
      for (let i = 0; i < n; i++) {
        const ag = a[i] >> 1; this.tr.agv[i] = ag; this.tr.loaded[i] = a[i] & 1; this.tr.ts[i] = t0[i] / ts; this.tr.te[i] = t1[i] / ts;
        this.tr.ox[i] = last[ag][0]; this.tr.oy[i] = last[ag][1]; last[ag] = [x[i], y[i]]; this.byAgv[ag].push(i);
      }
      this.charge = Array.from({ length: nA }, () => []);
      for (const [ag, s, e] of rep.charging) this.charge[ag].push([s, e]);
      this.qcBucket = new Map();
      for (const [q, b, be, c] of rep.qc_moves) { if (!this.qcBucket.has(b)) this.qcBucket.set(b, []); this.qcBucket.get(b).push([q, be, c]); }
      this.vCum = new Map();
      const per = new Map(); for (const [vi, b, c] of rep.vessel_moves) { if (!per.has(vi)) per.set(vi, []); per.get(vi).push([b, c]); }
      for (const [vi, arr] of per) { arr.sort((p, q) => p[0] - q[0]); let acc = 0; this.vCum.set(vi, arr.map(([b, c]) => [b, (acc += c)])); }
      this.berthIdx = Object.fromEntries(state.berths.map((b, i) => [b.id, i]));
      this.blockIdx = Object.fromEntries(state.blocks.map((b, i) => [b.id, i]));
      this.end = rep.end;
      this.curves();
    }
    curves() { // per 10-minute step: lateness accrued, AGVs busy, charging, moves done
      const st = 10, N = Math.ceil(this.end / st) + 1; const busy = new Float32Array(N + 1), chg = new Float32Array(N + 1);
      for (let i = 0; i < this.tr.ts.length; i++) { busy[Math.ceil(this.tr.ts[i] / st)] += 1; busy[Math.min(N, Math.ceil(this.tr.te[i] / st))] -= 1; }
      for (const ag of this.charge) for (const [s, e] of ag) { chg[Math.ceil(s / st)] += 1; chg[Math.min(N, Math.ceil(e / st))] -= 1; }
      this.T = []; this.busy = []; this.chg = []; this.late = []; let b = 0, c = 0;
      for (let k = 0; k < N; k++) { b += busy[k]; c += chg[k]; const t = k * st; this.T.push(t); this.busy.push(b); this.chg.push(c); this.late.push(this.lateness(t)); }
    }
    lateness(t) { let L = 0; for (const c of this.r.calls) { if (t > c.etd) L += c.prio * Math.max(0, Math.min(t, c.dep) - c.etd); } return L; }
    movesDone(vi, t) { const arr = this.vCum.get(vi); if (!arr) return 0; const b = Math.floor(t / 5); let lo = 0, hi = arr.length - 1, ans = 0; while (lo <= hi) { const m = (lo + hi) >> 1; if (arr[m][0] <= b) { ans = arr[m][1]; lo = m + 1; } else hi = m - 1; } return ans; }
    stats(t) {
      let waiting = 0, berthed = 0, done = 0, moves = 0;
      for (const c of this.r.calls) { if (c.dep <= t) done++; else if (c.start <= t) berthed++; else if (c.arr <= t) waiting++; moves += this.movesDone(c.vi, t); }
      const k = clamp(Math.round(t / 10), 0, this.T.length - 1);
      const fails = this.r.failures.filter((f) => f[0] <= t).length;
      return { late: this.lateness(t), waiting, berthed, done, moves, busy: this.busy[k], chg: this.chg[k], fails };
    }
    mount(container) {
      const tagClass = this.kind === "rec" ? "tag rec" : this.kind === "iso" ? "tag iso" : "tag";
      this.canvas = h("canvas", { role: "img", "aria-label": `Terminal replay: ${this.label}` });
      this.hud = h("div", { class: "hudbar" });
      this.box = h("div", { class: "canvas-scroll" }, this.canvas);
      container.append(h("div", { class: "theatre" }, this.box, h("span", { class: tagClass }, this.label), this.hud));
      this.resize();
    }
    resize() {
      const s = this.s; const W = Math.max(760, this.box.clientWidth || 900);
      this.wx0 = -90; this.wx1 = s.quay_len + 90; this.wy0 = -235;
      this.wy1 = Math.max(s.depot[1] + 110, ...s.blocks.map((b) => b.y + 110));
      const aspect = (this.wx1 - this.wx0) / (this.wy1 - this.wy0);
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      this.cw = W; this.ch = Math.round(W / aspect);
      this.canvas.width = Math.round(W * dpr); this.canvas.height = Math.round(this.ch * dpr);
      this.canvas.style.height = this.ch + "px"; this.canvas.style.width = W + "px"; this.dpr = dpr; this.k = W / (this.wx1 - this.wx0);
    }
    X(x) { return (x - this.wx0) * this.k; }
    Y(y) { return (y - this.wy0) * this.k; }
    agvPos(i, t) {
      const list = this.byAgv[i];
      for (const [s, e] of this.charge[i]) if (t >= s && t < e) return { x: this.s.depot[0], y: this.s.depot[1], st: 3 };
      let lo = 0, hi = list.length - 1, j = -1; const tr = this.tr;
      while (lo <= hi) { const m = (lo + hi) >> 1; if (tr.ts[list[m]] <= t) { j = m; lo = m + 1; } else hi = m - 1; }
      if (j < 0) { const p = this.r.agv0[i]; return { x: p[0], y: p[1], st: 0 }; }
      const k = list[j];
      if (t >= tr.te[k]) return { x: tr.x[k], y: tr.y[k], st: 0 };
      const f = (t - tr.ts[k]) / Math.max(1e-6, tr.te[k] - tr.ts[k]);
      const lane = 34; const x0 = tr.ox[k], y0 = tr.oy[k], x1 = tr.x[k], y1 = tr.y[k];
      const a = Math.abs(y0 - lane), b = Math.abs(x1 - x0), c = Math.abs(y1 - lane), L = a + b + c || 1; let d = f * L;
      if (d <= a) return { x: x0, y: lerp(y0, lane, d / (a || 1)), st: 1 + tr.loaded[k] };
      d -= a; if (d <= b) return { x: lerp(x0, x1, d / (b || 1)), y: lane, st: 1 + tr.loaded[k] };
      d -= b; return { x: x1, y: lerp(lane, y1, d / (c || 1)), st: 1 + tr.loaded[k] };
    }
    yardAt(t) {
      const ts = this.r.yard_t; if (!ts.length) return this.s.blocks.map((b) => b.util);
      let i = 0; while (i < ts.length - 1 && ts[i + 1] <= t) i++;
      const j = Math.min(ts.length - 1, i + 1); const f = ts[j] > ts[i] ? clamp((t - ts[i]) / (ts[j] - ts[i]), 0, 1) : 0;
      return this.r.yard_util[i].map((u, b) => lerp(u, this.r.yard_util[j][b], f));
    }
    draw(t) {
      const g = this.canvas.getContext("2d"); const s = this.s; const k = this.k;
      g.setTransform(this.dpr, 0, 0, this.dpr, 0, 0); g.clearRect(0, 0, this.cw, this.ch);
      // water + land
      const wg = g.createLinearGradient(0, 0, 0, this.Y(0)); wg.addColorStop(0, "#0a2233"); wg.addColorStop(1, "#0f3346");
      g.fillStyle = wg; g.fillRect(0, 0, this.cw, this.Y(0));
      g.fillStyle = "rgba(20,36,52,.75)"; g.fillRect(0, this.Y(0), this.cw, this.ch - this.Y(0));
      g.strokeStyle = "rgba(232,241,248,.35)"; g.lineWidth = 1.5; g.beginPath(); g.moveTo(this.X(-60), this.Y(0)); g.lineTo(this.X(s.quay_len + 60), this.Y(0)); g.stroke();
      g.strokeStyle = "rgba(232,241,248,.08)"; g.setLineDash([6, 6]); g.beginPath(); g.moveTo(this.X(0), this.Y(34)); g.lineTo(this.X(s.quay_len), this.Y(34)); g.stroke(); g.setLineDash([]);
      g.font = `600 ${Math.max(10, 12)}px Barlow Semi Condensed, sans-serif`; g.textAlign = "center";
      for (const b of s.berths) {
        g.fillStyle = "rgba(232,241,248,.45)"; g.fillText(b.id, this.X(b.x), this.Y(18));
        g.strokeStyle = "rgba(232,241,248,.18)"; g.beginPath(); g.moveTo(this.X(b.x - b.len / 2), this.Y(4)); g.lineTo(this.X(b.x - b.len / 2), this.Y(-6)); g.stroke();
      }
      // yard blocks
      const util = this.yardAt(t); const perRow = Math.ceil(s.blocks.length / 2); const bw = Math.min(520, s.quay_len / perRow - 70), bh = 120;
      s.blocks.forEach((b, i) => {
        const u = clamp(util[i], 0, 1); const x = this.X(b.x - bw / 2), y = this.Y(b.y - bh / 2), w = bw * k, hh = bh * k;
        g.fillStyle = "rgba(232,241,248,.05)"; g.strokeStyle = "rgba(232,241,248,.18)"; g.lineWidth = 1; g.beginPath(); g.roundRect(x, y, w, hh, 6); g.fill(); g.stroke();
        g.fillStyle = u > 0.9 ? "rgba(242,84,91,.55)" : u > 0.8 ? "rgba(242,169,59,.5)" : "rgba(63,208,201,.32)";
        g.beginPath(); g.roundRect(x + 2, y + hh * (1 - u) + 1, w - 4, hh * u - 3, 4); g.fill();
        g.fillStyle = "rgba(232,241,248,.85)"; g.textAlign = "left"; g.fillText(`${b.id}  ${Math.round(u * 100)}%`, x + 8, y + 15); g.textAlign = "center";
      });
      // depot
      const dx = s.depot[0], dy = s.depot[1]; g.fillStyle = "rgba(122,216,143,.08)"; g.strokeStyle = "rgba(122,216,143,.4)";
      g.beginPath(); g.roundRect(this.X(dx - 200), this.Y(dy - 50), 400 * k, 100 * k, 8); g.fill(); g.stroke();
      g.fillStyle = "rgba(122,216,143,.8)"; g.fillText("charging depot", this.X(dx), this.Y(dy + 70));
      // vessels
      const waiting = []; const soon = [];
      for (const c of this.r.calls) {
        if (c.dep <= t) continue;
        const v = c; const L = v.len;
        if (c.start <= t) {
          const bx = s.berths[this.berthIdx[c.berth]].x; const x0 = this.X(bx - L / 2), x1 = this.X(bx + L / 2);
          const y0 = this.Y(-62), y1 = this.Y(-10);
          g.fillStyle = "#23364f"; g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1 - 10, y0); g.lineTo(x1, (y0 + y1) / 2); g.lineTo(x1 - 10, y1); g.lineTo(x0, y1); g.closePath(); g.fill();
          const done = (c.done0 + this.movesDone(c.vi, t)) / c.moves;
          const rows = 3, cols = Math.max(4, Math.floor(L / 22));
          for (let rr = 0; rr < rows; rr++) for (let cc = 0; cc < cols; cc++) {
            if ((cc + rr * cols) / (rows * cols) < done) continue;
            g.fillStyle = ["#5b8cff", "#3fd0c9", "#f2a93b", "#b48cff"][(cc * 7 + rr * 3 + c.vi) % 4];
            g.globalAlpha = 0.6; g.fillRect(x0 + 6 + cc * ((x1 - x0 - 20) / cols), y0 + 5 + rr * ((y1 - y0 - 10) / rows), (x1 - x0 - 20) / cols - 2, (y1 - y0 - 10) / rows - 2); g.globalAlpha = 1;
          }
          const late = t > c.etd; g.fillStyle = late ? C.mooring : C.ink; g.textAlign = "center";
          g.fillText(`${c.v}  ${Math.round(done * 100)}%${late ? "  late" : ""}`, (x0 + x1) / 2, this.Y(-104));
        } else if (c.arr <= t) waiting.push(c); else if (c.arr - t < 120) soon.push(c);
      }
      waiting.sort((a, b) => a.arr - b.arr);
      waiting.forEach((c, i) => {
        const x = this.X(s.quay_len - 120 - i * 300), y = this.Y(-160); const w = c.len * k * 0.6;
        g.fillStyle = "rgba(242,169,59,.25)"; g.strokeStyle = "rgba(242,169,59,.8)"; g.beginPath(); g.roundRect(x - w / 2, y - 12, w, 24, 5); g.fill(); g.stroke();
        g.fillStyle = C.sodium; g.fillText(`${c.v} waiting ${durH(t - c.arr)}`, x, y - 18);
      });
      soon.forEach((c, i) => { g.fillStyle = "rgba(232,241,248,.45)"; g.textAlign = "left"; g.fillText(`${c.v} arriving in ${Math.round(c.arr - t)} min`, this.X(-70), this.Y(-205) + i * 15); g.textAlign = "center"; });
      // cranes
      const act = this.qcBucket.get(Math.floor(t / 5)) || [];
      const byBerth = new Map(); for (const [q, be] of act) { if (!byBerth.has(be)) byBerth.set(be, []); byBerth.get(be).push(q); }
      for (const [be, qs] of byBerth) {
        const b = s.berths[be]; const call = this.r.calls.find((c) => c.berth === b.id && c.start <= t && c.dep > t); const L = call ? call.len : 300;
        qs.forEach((q, i) => {
          const x = this.X(b.x - L / 2 + ((i + 0.5) / qs.length) * L);
          const broken = this.r.failures.some((f) => f[1] === this.r.qc_ids[q] && t >= f[0] && t < f[0] + f[3]);
          g.strokeStyle = broken ? C.mooring : C.sodium; g.lineWidth = 2;
          g.beginPath(); g.moveTo(x, this.Y(6)); g.lineTo(x, this.Y(-92)); g.moveTo(x - 4, this.Y(-92)); g.lineTo(x + 26 * k + 4, this.Y(-92)); g.stroke();
          g.lineWidth = 1;
        });
      }
      let fi = 0; for (const f of this.r.failures) if (t >= f[0] && t < f[0] + f[3]) { g.fillStyle = C.mooring; g.textAlign = "left"; g.fillText(`${f[1]} broken down (${Math.round(f[0] + f[3] - t)} min to repair)`, this.X(-70), this.Y(-130) + 15 * fi++); g.textAlign = "center"; }
      // AGVs
      const dslot = new Map(); let ci = 0;
      for (let i = 0; i < this.byAgv.length; i++) {
        const p = this.agvPos(i, t); let x = p.x, y = p.y;
        if (p.st === 3) { const slot = dslot.get(i) ?? ci++; dslot.set(i, slot); x = dx - 180 + (slot % 18) * 21; y = dy - 30 + Math.floor(slot / 18) * 22; }
        const col = p.st === 2 ? C.sodium : p.st === 1 ? C.tide : p.st === 3 ? C.good : "rgba(148,169,187,.55)";
        if (p.st === 2) { g.fillStyle = "rgba(242,169,59,.22)"; g.beginPath(); g.arc(this.X(x), this.Y(y), 6.5, 0, Math.PI * 2); g.fill(); }
        g.fillStyle = col; g.beginPath(); g.arc(this.X(x), this.Y(y), p.st ? 3.4 : 2.4, 0, Math.PI * 2); g.fill();
      }
      // HUD
      const S = this.stats(t);
      this.hud.innerHTML = `<div>Weighted lateness so far<b class="${S.late > 0 ? "amber" : ""}">${fmt(S.late)}</b></div><div>Container moves done<b>${fmt(S.moves)}</b></div>`
        + `<div>Ships alongside / waiting / gone<b>${S.berthed} / <span class="${S.waiting ? "amber" : ""}">${S.waiting}</span> / ${S.done}</b></div>`
        + `<div>AGVs moving<b>${fmt(S.busy)}</b></div><div>AGVs charging<b>${fmt(S.chg)}</b></div><div>Crane breakdowns<b class="${S.fails ? "bad" : ""}">${S.fails}</b></div>`;
    }
  }

  // ------------------------------------------------------------------ overview
  function overview(root) {
    const pe = D.port.eval, fe = D.factory.eval;
    const P = (ev, id) => ev.plans.find((p) => p.id === id);
    const pr = P(pe, pe.recommended), pi = P(pe, pe.incumbent), iso = pe.plans.find((p) => p.source.includes("isolated"));
    const imp = -pr.kpis[pe.primary].d / pi.kpis[pe.primary].mean;
    const fr = P(fe, fe.recommended), fi = P(fe, fe.incumbent);
    const fimp = (fi.kpis.total_cost.mean - fr.kpis.total_cost.mean) / fi.kpis.total_cost.mean;
    const isoX = iso ? iso.kpis[pe.primary].mean / pi.kpis[pe.primary].mean : null;
    root.append(
      h("div", { class: "glass hero" },
        h("div", {},
          h("h1", {}, "Plans for a container terminal and a factory floor, tested in a simulated world before anyone acts on them."),
          h("p", { class: "lede" }, "A disruption comes in. The engine proposes plans, checks every hard rule with an independent validator, replays each plan in the same randomised worlds, and recommends one only if it wins reliably. A person approves it."),
          h("div", { class: "loop", "aria-label": "Decision loop" }, ["Event", "Candidate plans", "Validator", "Stochastic twin", "Pareto + profile", "Explanation", "Human decision"].map((x) => h("span", {}, h("b", {}, x))))),
        h("div", { class: "figs" },
          h("div", { class: "fig" }, h("span", { class: "big good" }, pct(imp)), h("p", {}, `less weighted lateness at the terminal, P(better) ${fmt(pr.p_better, 2)}`)),
          isoX ? h("div", { class: "fig" }, h("span", { class: "big bad" }, `${fmt(isoX, 0)}×`), h("p", {}, "the lateness of a berth-only optimiser that ignores AGVs")) : null,
          h("div", { class: "fig" }, h("span", { class: "big teal" }, pct(fimp)), h("p", {}, "lower expected cost on the factory floor after a health alarm")))),
      h("div", { class: "sect" }, h("h2", {}, "Why the twin is the judge"),
        h("p", { class: "muted" }, "Each plan's weighted lateness in the terminal twin, mean over the same simulated worlds (log scale). The plan that looks best in its own simplified model is the worst in a world where AGVs, yard cranes and batteries are real."),
        h("div", { class: "glass panel" }, barsCI(pe.plans.map((p, i) => ({
          label: p.id, v: p.kpis[pe.primary].mean, lo: p.kpis[pe.primary].lo, hi: p.kpis[pe.primary].hi,
          color: p.id === pe.recommended ? C.tide : p.source.includes("isolated") ? C.mooring : PLAN_COLORS[i % PLAN_COLORS.length],
          sub: `${fmt(p.kpis[pe.primary].mean)} wmin`,
        })), { log: true, ref: pi.kpis[pe.primary].mean, w: 1000, left: 230, label: "Weighted lateness per plan" }))),
      h("div", { class: "grid cols-3 sect" },
        h("a", { class: "glass panel", href: "#port", style: "text-decoration:none;color:inherit" }, h("h3", {}, "Watch the terminal replay"), h("p", { class: "muted", style: "margin-top:6px" }, `${fmt(D.port.replays_meta?.hours ?? 40, 0)} hours of operations in about two minutes: the current plan and the recommended plan side by side, in the same world.`)),
        h("a", { class: "glass panel", href: "#factory", style: "text-decoration:none;color:inherit" }, h("h3", {}, "Maintain now or later?"), h("p", { class: "muted", style: "margin-top:6px" }, "A mill's failure risk rises while a rush order lands. See the maintenance trade-off and a quote for a new order.")),
        h("a", { class: "glass panel", href: "#data", style: "text-decoration:none;color:inherit" }, h("h3", {}, "Data with hidden truth"), h("p", { class: "muted", style: "margin-top:6px" }, "Synthetic sensors, ERP logs and ship tracks where the true wear and true delays are known, so every model can be checked."))));
  }

  // ------------------------------------------------------------------ port tab
  function port(root) {
    const P = D.port; const st = P.state; const ev = P.eval; const clock = clockFn(st.clock0);
    root.append(h("div", { class: "glass panel" },
      h("h1", { style: "font-size:clamp(26px,3vw,36px)" }, `11:40 at the terminal: Vessel A is late, a crane is wearing out, the yard is filling and AGV batteries are low`),
      h("p", { class: "lede" }, `${st.vessels.length} ship calls, ${st.berths.length} berths, ${st.qcs.length} quay cranes, ${st.n_agvs} AGVs, ${st.blocks.length} yard zones. Plans were compared in ${ev.n_seeds} simulated worlds each; the planner's AGV assumptions were calibrated against the twin (cycle factor ${st.calibration}).`),
      h("div", { class: "loop" }, st.events.map((e) => h("span", {}, e)))));

    // replay
    const replayHost = h("div", { class: "glass replay-wrap sect" }, h("div", { class: "loading" }, "Loading the replay…"));
    root.append(h("div", { class: "sect" }, h("h2", {}, "Replay: same world, different plans"),
      h("p", { class: "muted" }, `Seed ${P.replay_seed} of the twin, played back fast. Every dot is an AGV (teal empty, amber loaded, green charging), every bar a yard zone filling up. Both terminals see the same arrivals, the same crane failure clocks and the same handling times. Only the plan differs.`), replayHost));
    getReplays().then((R) => buildReplay(replayHost, st, ev, R.port)).catch((e) => replayHost.replaceChildren(h("p", { class: "bad" }, "Replay data could not be loaded: " + e.message)));

    // decisions
    const dec = h("div", { class: "sect" }, h("h2", {}, "The decision"), h("p", { class: "muted" }, "All candidate plans after the event. Switch the operator profile to see how the weights change the pick, and how often they do not."));
    root.append(dec);
    decisionUI(dec, ev, {
      key: "port", cols: ["tardiness_wmin", "wait_min", "qc_idle_h", "agv_empty_km", "qc_failure_risk", "charge_peak_kw", "changes"],
      short: { tardiness_wmin: "Lateness", wait_min: "Waiting", qc_idle_h: "Crane idle h", agv_empty_km: "AGV empty km", qc_failure_risk: "Crane risk", charge_peak_kw: "Charge peak kW", changes: "Changes" },
      logKPIs: ["tardiness_wmin", "wait_min", "qc_idle_h", "tardiness_max_min"],
      gantt: (p, inc, colorOf) => {
        const all = [...p.asg, ...inc.asg]; const t1 = Math.max(...all.map((a) => a[4]));
        const vess = Object.fromEntries(st.vessels.map((v) => [v.id, v]));
        const items = [
          ...(p.id !== inc.id ? inc.asg.map((a) => ({ row: a[2].berth, s: a[3], e: a[4], ghost: true, title: `current plan: ${a[0]} ${clock(a[3])}-${clock(a[4])}` })) : []),
          ...p.asg.map((a) => ({ row: a[2].berth, s: a[3], e: a[4], color: [null, "#6c8cff", "#3fd0c9", "#f2a93b"][vess[a[0]]?.prio || 1], label: `${a[0]} ${a[2].cranes}QC`,
            title: `${a[0]} ${vess[a[0]]?.name || ""}: berth ${a[2].berth}, ${a[2].cranes} cranes, yard ${a[2].yard}${a[2].agv_level && a[2].agv_level < 1 ? `, AGV level ${a[2].agv_level}` : ""}\n${clock(a[3])} to ${clock(a[4])}` })),
        ];
        const g = gantt({ rows: st.berths.map((b) => b.id), items, t0: 0, t1, clock, id: "p", label: "Berth schedule" });
        return h("div", {}, g.el, h("p", { class: "note" }, "Bars: this plan, coloured by priority (blue 1, teal 2, amber 3); label = crane count. Dashed outlines: the current plan."));
      },
    });

    // state before / after
    const vt = h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, h("th", {}, "Vessel"), h("th", { class: "l" }, "Name"), h("th", {}, "Moves"), h("th", {}, "Priority"), h("th", {}, "ETA before"), h("th", {}, "ETA now"), h("th", {}, "± min"), h("th", {}, "Committed ETD"))),
      h("tbody", {}, st.vessels.slice().sort((a, b) => a.eta - b.eta).map((v) => h("tr", {}, h("td", {}, v.id), h("td", { class: "l" }, v.name), h("td", {}, fmt(v.moves)), h("td", {}, v.prio),
        h("td", {}, v.status === "berthed" ? "alongside" : clock(v.eta0)), h("td", { class: v.eta !== v.eta0 ? "amber" : "" }, v.status === "berthed" ? "alongside" : clock(v.eta)), h("td", {}, v.status === "berthed" ? "–" : fmt(v.sd)), h("td", {}, clock(v.etd))))));
    const qcs = st.qcs.slice().sort((a, b) => b.p12 - a.p12).slice(0, 8);
    const yard = st.blocks;
    const hist = (arr) => { const bins = new Array(10).fill(0); arr.forEach((b) => bins[Math.min(9, Math.floor(b * 10))]++); return bins; };
    const h0 = hist(st.battery0), h1 = hist(st.battery);
    root.append(h("div", { class: "sect" }, h("h2", {}, "The state the plans react to"), h("p", { class: "muted" }, "Before and after the 11:40 event."),
      h("div", { class: "glass panel scroll" }, h("header", {}, h("h3", {}, "Ship calls")), vt),
      h("div", { class: "grid cols-3", style: "margin-top:16px" },
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Crane failure risk, next 12 h")),
          barsCI(qcs.map((q) => ({ label: `${q.id} (${q.zone})`, v: q.p12, color: q.p12 > 0.25 ? C.mooring : C.hull, sub: `${pct(q.p12)} (was ${pct(q.p12_0)})` })), { w: 420, left: 100, label: "Crane failure probability" })),
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Yard zone utilisation")),
          barsCI(yard.map((y) => ({ label: y.id, v: y.util, color: y.util > 0.9 ? C.mooring : y.util > 0.8 ? C.sodium : C.tide, sub: `${pct(y.util)}, ${y.bg > 0 ? "+" : ""}${fmt(y.bg)} TEU/h` })), { w: 420, left: 60, ref: 0.95, label: "Yard utilisation" }),
          h("p", { class: "note" }, "Dashed line: 95% operating limit. TEU/h: net truck flow.")),
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "AGV battery levels")),
          lineChart({ series: [{ xs: h0.map((_, i) => i * 10 + 5), ys: h0, color: C.muted, name: "before", dash: "4 3" }, { xs: h1.map((_, i) => i * 10 + 5), ys: h1, color: C.sodium, name: "after", area: true }],
            w: 420, h: 200, x0: 0, x1: 100, xfmt: (v) => v + "%", label: "AGV battery histogram" }).el,
          h("p", { class: "note" }, `${st.n_agvs} AGVs, ${st.n_chargers} chargers. Dashed: before the event; amber: after (18 AGVs need charge soon).`)))));
  }

  function buildReplay(host, st, ev, reps) {
    const clock = clockFn(st.clock0);
    const ids = Object.keys(reps); const rec = ev.recommended; const inc = ev.incumbent;
    const iso = ids.find((i) => i.includes("isolated"));
    const nameOf = (id) => (id === inc ? "Current plan" : id === rec ? `Recommended: ${id}` : id.includes("isolated") ? `Berth-only optimiser: ${id}` : id);
    const kindOf = (id) => (id === rec ? "rec" : id.includes("isolated") ? "iso" : "");
    const modes = [[`${inc}|${rec}`, "Current vs recommended"]];
    if (iso) modes.push([`${inc}|${iso}`, "Current vs berth-only optimiser"]);
    for (const id of ids) modes.push([id, nameOf(id).split(":")[0]]);
    let mode = modes[0][0]; let theatres = []; let t = 0; let playing = false; let speed = 0; let last = 0;
    const maxEnd = () => Math.max(...theatres.map((x) => x.end));
    const clockEl = h("div", { class: "clock" }, "--:--", h("small", {}, ""));
    const playBtn = h("button", { class: "btn play", "aria-label": "Play", onclick: () => toggle() });
    const scrub = h("input", { type: "range", min: 0, max: 1000, value: 0, "aria-label": "Replay time" });
    const tL = h("span", { class: "t" }, "00:00"), tR = h("span", { class: "t" }, "");
    const speeds = [["2-min run", 0], ["15 min/s", 15], ["1 h/s", 60], ["4 h/s", 240]];
    let speedKey = "2-min run";
    const speedSeg = h("div", { class: "seg", role: "group", "aria-label": "Playback speed" });
    const modeSel = h("select", { "aria-label": "What to compare" }, modes.map(([v, l]) => h("option", { value: v }, l)));
    const stage = h("div", { class: "theatres" });
    const timelineHost = h("div", { style: "margin-top:10px" });
    let tl = null;
    const icon = (p) => (p ? '<svg viewBox="0 0 16 16"><rect x="3" y="2" width="3.5" height="12" rx="1"/><rect x="9.5" y="2" width="3.5" height="12" rx="1"/></svg>' : '<svg viewBox="0 0 16 16"><path d="M4 2.5v11l9-5.5z"/></svg>');
    playBtn.innerHTML = icon(false);
    function renderSpeeds() { speedSeg.replaceChildren(...speeds.map(([l]) => h("button", { "aria-pressed": String(l === speedKey), onclick: () => { speedKey = l; renderSpeeds(); } }, l))); }
    function curSpeed() { const s = speeds.find(([l]) => l === speedKey)[1]; return s || maxEnd() / 120; }
    function setMode(m) {
      mode = m; stage.replaceChildren(); theatres = m.split("|").map((id) => new PortTheatre(st, reps[id], nameOf(id), kindOf(id)));
      theatres.forEach((th) => th.mount(stage));
      const end = maxEnd(); tR.textContent = clock(end);
      tl = lineChart({
        series: theatres.flatMap((th, i) => [{ xs: th.T, ys: th.late, color: [C.muted, th.kind === "iso" ? C.mooring : C.tide][i] || C.hull, name: `${th.label}: weighted lateness accrued`, width: 2.2 }]),
        x0: 0, x1: end, h: 170, xfmt: clock, playhead: true, onSeek: (x) => { t = x; frame(); }, ylabel: "Weighted lateness accrued (wmin)", label: "Lateness accrued over time" });
      const busy = lineChart({ series: theatres.map((th, i) => ({ xs: th.T, ys: th.busy, color: [C.muted, th.kind === "iso" ? C.mooring : C.tide][i], name: `${th.label}: AGVs moving`, width: 1.6 })),
        x0: 0, x1: end, h: 120, xfmt: clock, playhead: true, onSeek: (x) => { t = x; frame(); }, ylabel: "AGVs moving", label: "AGVs moving over time" });
      timelineHost.replaceChildren(tl.el, busy.el, h("div", { class: "legend" }, theatres.map((th, i) => h("span", {}, h("i", { style: `background:${[C.muted, th.kind === "iso" ? C.mooring : C.tide][i]}` }), th.label))));
      tl.busy = busy; t = Math.min(t, end); frame();
    }
    function frame() {
      for (const th of theatres) th.draw(t);
      const end = maxEnd(); scrub.value = String(Math.round((t / end) * 1000));
      clockEl.firstChild.textContent = clock(t); clockEl.lastChild.textContent = `${durH(t)} after the event`; tL.textContent = clock(t);
      if (tl) { tl.setPlayhead(t); tl.busy.setPlayhead(t); }
    }
    function loop(ts) {
      if (!playing) return; const dt = last ? (ts - last) / 1000 : 0; last = ts;
      t += dt * curSpeed(); if (t >= maxEnd()) { t = maxEnd(); toggle(false); }
      frame(); requestAnimationFrame(loop);
    }
    function toggle(force) {
      playing = force ?? !playing; playBtn.innerHTML = icon(playing); playBtn.setAttribute("aria-label", playing ? "Pause" : "Play");
      if (playing) { if (t >= maxEnd()) t = 0; last = 0; requestAnimationFrame(loop); }
    }
    scrub.addEventListener("input", () => { t = (Number(scrub.value) / 1000) * maxEnd(); frame(); });
    modeSel.addEventListener("change", () => setMode(modeSel.value));
    host.replaceChildren(
      h("div", { class: "replay-top" }, playBtn, clockEl, h("span", { class: "spacer", style: "flex:1" }), modeSel, speedSeg),
      h("div", { class: "scrub" }, tL, scrub, tR), stage,
      h("div", { class: "legend" }, [["#3fd0c9", "AGV driving empty"], ["#f2a93b", "AGV carrying a box / crane working"], ["#7ad88f", "AGV charging"], ["rgba(148,169,187,.6)", "AGV idle"], ["#f2545b", "crane breakdown / zone above 90%"]].map(([c, l]) => h("span", {}, h("i", { style: `background:${c}` }), l))),
      timelineHost);
    renderSpeeds(); setMode(mode);
    let rt = null; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { theatres.forEach((th) => th.resize()); frame(); }, 120); });
    document.addEventListener("keydown", (e) => { if (e.code === "Space" && !$("#port").hidden && !["INPUT", "SELECT", "BUTTON", "TEXTAREA"].includes(document.activeElement.tagName)) { e.preventDefault(); toggle(); } });
  }

  async function getReplays() {
    if (REPLAYS) return REPLAYS;
    if (window.__OOS_REPLAYS__) return (REPLAYS = window.__OOS_REPLAYS__);
    await new Promise((ok, fail) => {  // script tag, not fetch(): also works when the page is opened from disk
      const sc = document.createElement("script"); sc.src = "data/replays.js"; sc.onload = ok;
      sc.onerror = () => fail(new Error("data/replays.js not found")); document.head.append(sc);
    });
    return (REPLAYS = window.__OOS_REPLAYS__);
  }

  // ------------------------------------------------------------------ remaining tabs live in part 2
  // ------------------------------------------------------------------ factory tab
  const JOB_COLORS = ["#6c8cff", "#3fd0c9", "#f2a93b", "#b48cff", "#7ad88f", "#ff9d7a", "#5bc0ff", "#e0d46a", "#ff7ac0", "#8be0c9"];
  class ShopTheatre {
    constructor(st, rep, label, kind) {
      this.st = st; this.r = rep; this.label = label; this.kind = kind;
      this.rows = st.machines.map((m) => m.id);
      this.jobIdx = Object.fromEntries(st.jobs.map((j, i) => [j.id, i]));
      this.jobs = Object.fromEntries(st.jobs.map((j) => [j.id, j]));
      this.end = Math.max(...rep.segments.map((s) => s[3]), ...Object.values(rep.finish).filter((x) => x != null));
    }
    mount(container) {
      this.canvas = h("canvas", { role: "img", "aria-label": `Shop floor replay: ${this.label}` });
      this.hud = h("div", { class: "hudbar" });
      this.box = h("div", { class: "canvas-scroll" }, this.canvas);
      container.append(h("div", { class: "theatre" }, this.box, h("span", { class: this.kind === "rec" ? "tag rec" : "tag" }, this.label), this.hud));
      this.resize();
    }
    resize() { const W = Math.max(640, this.box.clientWidth || 900); const dpr = Math.min(2, window.devicePixelRatio || 1);
      this.cw = W; this.ch = 46 + this.rows.length * 30; this.canvas.width = W * dpr; this.canvas.height = this.ch * dpr; this.canvas.style.height = this.ch + "px"; this.canvas.style.width = W + "px"; this.dpr = dpr; }
    stats(t) {
      let done = 0, late = 0, cost = 0;
      for (const [jid, f] of Object.entries(this.r.finish)) {
        const j = this.jobs[jid]; if (!j || f == null) continue;
        if (f <= t) { done++; if (f > j.due) { late++; cost += j.weight * (f - j.due) / 60; } } else if (t > j.due) cost += j.weight * (t - j.due) / 60;
      }
      let busy = 0, fails = 0, pm = 0;
      for (const [, kind, s, e] of this.r.segments) { if (s >= t) continue; if (kind === "run") busy += Math.min(e, t) - s; if (kind === "down") fails++; if (kind === "pm") pm++; }
      return { done, late, cost, util: t > 0 ? busy / (t * this.rows.length) : 0, fails, pm };
    }
    draw(t, end) {
      const g = this.canvas.getContext("2d"); g.setTransform(this.dpr, 0, 0, this.dpr, 0, 0); g.clearRect(0, 0, this.cw, this.ch);
      const L = 56, R = 12, T = 40, rh = 30; const X = (x) => L + (x / end) * (this.cw - L - R);
      g.font = "600 12px Barlow Semi Condensed, sans-serif"; g.textAlign = "right";
      this.rows.forEach((m, i) => {
        const mc = this.st.machines[i]; g.fillStyle = mc.p24 > 0.25 ? C.mooring : "rgba(232,241,248,.8)"; g.fillText(m, L - 10, T + i * rh + 19);
        g.fillStyle = "rgba(232,241,248,.03)"; g.fillRect(L, T + i * rh + 3, this.cw - L - R, rh - 6);
      });
      for (const [m, kind, s, e, oid] of this.r.segments) {
        if (s >= t) continue; const i = this.rows.indexOf(m); const y = T + i * rh + 4; const x0 = X(s), x1 = X(Math.min(e, t));
        const jid = oid ? oid.split(".")[0] : null; const running = e > t;
        if (kind === "run") { g.fillStyle = JOB_COLORS[(this.jobIdx[jid] ?? 0) % JOB_COLORS.length]; g.globalAlpha = running ? 1 : 0.78; g.fillRect(x0, y, Math.max(1, x1 - x0 - 1), rh - 8); g.globalAlpha = 1;
          if (x1 - x0 > 34) { g.fillStyle = "#07131f"; g.textAlign = "left"; g.fillText(jid, x0 + 4, y + 15); } }
        else if (kind === "down") { g.fillStyle = "rgba(242,84,91,.85)"; g.fillRect(x0, y, Math.max(2, x1 - x0), rh - 8); g.fillStyle = "#fff"; g.textAlign = "left"; if (x1 - x0 > 50) g.fillText("breakdown", x0 + 4, y + 15); }
        else { g.strokeStyle = C.good; g.lineWidth = 2; g.strokeRect(x0 + 1, y + 1, Math.max(2, x1 - x0 - 2), rh - 10); g.fillStyle = C.good; g.textAlign = "left"; if (x1 - x0 > 26) g.fillText("PM", x0 + 5, y + 15); g.lineWidth = 1; }
      }
      // due dates of jobs as ticks along the top
      g.textAlign = "center"; g.font = "500 11px Barlow, sans-serif";
      for (const j of this.st.jobs) { if (j.due > end) continue; const x = X(j.due); const f = this.r.finish[j.id]; const late = f != null && f > j.due;
        g.strokeStyle = late ? "rgba(242,84,91,.8)" : "rgba(148,169,187,.45)"; g.beginPath(); g.moveTo(x, 22); g.lineTo(x, 32); g.stroke(); }
      g.fillStyle = C.muted; g.textAlign = "left"; g.fillText("order due dates (red = delivered late)", L, 16);
      g.strokeStyle = C.sodium; g.lineWidth = 1.5; g.beginPath(); g.moveTo(X(t), 34); g.lineTo(X(t), this.ch - 4); g.stroke(); g.lineWidth = 1;
      const S = this.stats(t);
      this.hud.innerHTML = `<div>Orders finished<b>${S.done} / ${Object.keys(this.r.finish).length}</b></div><div>Delivered late<b class="${S.late ? "bad" : ""}">${S.late}</b></div><div>Lateness penalty so far<b class="${S.cost > 0 ? "amber" : ""}">$${fmt(S.cost)}</b></div>`
        + `<div>Breakdowns<b class="${S.fails ? "bad" : ""}">${S.fails}</b></div><div>Planned maintenance<b>${S.pm}</b></div><div>Machine utilisation<b>${pct(S.util)}</b></div>`;
    }
  }

  function timelapse(host, theatres, clock, note) {
    let t = 0, playing = false, last = 0; const end = Math.max(...theatres.map((x) => x.end)) * 1.02;
    const playBtn = h("button", { class: "btn play", "aria-label": "Play" });
    const icon = (p) => (p ? '<svg viewBox="0 0 16 16"><rect x="3" y="2" width="3.5" height="12" rx="1"/><rect x="9.5" y="2" width="3.5" height="12" rx="1"/></svg>' : '<svg viewBox="0 0 16 16"><path d="M4 2.5v11l9-5.5z"/></svg>');
    playBtn.innerHTML = icon(false);
    const clockEl = h("div", { class: "clock" }, "--:--", h("small", {}, ""));
    const scrub = h("input", { type: "range", min: 0, max: 1000, value: 0, "aria-label": "Replay time" });
    const stage = h("div", { class: "theatres" });
    host.replaceChildren(h("div", { class: "replay-top" }, playBtn, clockEl, h("p", { class: "muted", style: "flex:1;min-width:240px" }, note)), h("div", { class: "scrub" }, h("span", { class: "t" }, clock(0)), scrub, h("span", { class: "t" }, clock(end))), stage);
    theatres.forEach((th) => th.mount(stage));
    const frame = () => { theatres.forEach((th) => th.draw(t, end)); scrub.value = String(Math.round((t / end) * 1000)); clockEl.firstChild.textContent = clock(t); clockEl.lastChild.textContent = `${durH(t)} in`; };
    const loop = (ts) => { if (!playing) return; const dt = last ? (ts - last) / 1000 : 0; last = ts; t += dt * (end / 60); if (t >= end) { t = end; toggle(false); } frame(); requestAnimationFrame(loop); };
    function toggle(f) { playing = f ?? !playing; playBtn.innerHTML = icon(playing); playBtn.setAttribute("aria-label", playing ? "Pause" : "Play"); if (playing) { if (t >= end) t = 0; last = 0; requestAnimationFrame(loop); } }
    playBtn.addEventListener("click", () => toggle());
    scrub.addEventListener("input", () => { t = (Number(scrub.value) / 1000) * end; frame(); });
    window.addEventListener("resize", () => { theatres.forEach((th) => th.resize()); frame(); });
    t = end * 0.35; frame();
  }

  function factory(root) {
    const F = D.factory, st = F.state, ev = F.eval; const clock = clockFn(st.clock0);
    root.append(h("div", { class: "glass panel" },
      h("h1", { style: "font-size:clamp(26px,3vw,36px)" }, "08:00 on the shop floor: mill M3 is wearing out and a customer pulls an order forward"),
      h("p", { class: "lede" }, `${st.machines.length} machines in 5 work centres, ${st.jobs.length} open orders with 2 to 5 operations each. Maintenance is a decision here, scheduled like any job, and its value is measured against breakdown risk from each machine's Weibull clock.`),
      h("div", { class: "loop" }, st.events.map((e) => h("span", {}, e)))));
    const host = h("div", { class: "glass replay-wrap" });
    root.append(h("div", { class: "sect" }, h("h2", {}, "Time-lapse: the shop under each plan"),
      h("p", { class: "muted" }, "The same simulated world (operation times, breakdown clocks) under the current FIFO plan and the recommended plan. Colours are orders; red blocks are breakdowns; green outlines are planned maintenance."), host));
    timelapse(host, Object.entries(F.replays).map(([id, r]) => new ShopTheatre(st, r, id === ev.incumbent ? "Current plan (first in, first out)" : `Recommended: ${id}`, id === ev.recommended ? "rec" : "")), clock,
      "Plays the whole run in about a minute. Drag the slider to jump.");

    const dec = h("div", { class: "sect" }, h("h2", {}, "The decision"), h("p", { class: "muted" }, "Dispatching rules, optimised plans per profile, explicit maintenance options for M3, and a twin-guided search."));
    root.append(dec);
    decisionUI(dec, ev, {
      key: "factory", cols: ["tard_cost", "late_jobs", "failures", "unplanned_down_h", "pm_down_h", "total_cost", "changes"],
      short: { tard_cost: "Lateness $", late_jobs: "Late orders", failures: "Breakdowns", unplanned_down_h: "Down h", pm_down_h: "PM h", total_cost: "Total $", changes: "Changes" },
      gantt: (p, inc) => {
        const d = F.plans[p.id], di = F.plans[inc.id]; const all = [...d.ops, ...di.ops]; const t1 = Math.max(...all.map((o) => o[4]));
        const ji = Object.fromEntries(st.jobs.map((j, i) => [j.id, i]));
        const items = [
          ...(p.id !== inc.id ? di.ops.map((o) => ({ row: o[2], s: o[3], e: o[4], ghost: true, title: `current plan: ${o[1]}` })) : []),
          ...d.ops.map((o) => ({ row: o[2], s: o[3], e: o[4], color: JOB_COLORS[ji[o[0]] % JOB_COLORS.length], label: o[0], title: `${o[1]} on ${o[2]}\n${clock(o[3])} to ${clock(o[4])}` })),
          ...d.pm.map((m) => ({ row: m[0], s: m[1], e: m[2], hatch: true, title: `planned maintenance on ${m[0]}` })),
        ];
        return h("div", {}, gantt({ rows: st.machines.map((m) => m.id), items, t0: 0, t1, clock, id: "f", rowH: 24, label: "Machine schedule" }).el,
          h("p", { class: "note" }, "Bars: operations coloured by order. Hatched red: planned maintenance. Dashed outlines: the current plan."));
      },
    });

    // the maintenance question
    const pmPlans = ev.plans.filter((p) => /PM/.test(p.id));
    if (pmPlans.length) {
      const items = (k, unit) => pmPlans.map((p) => ({ label: p.id.replace(/^M\d-/, ""), v: p.kpis[k].mean, lo: p.kpis[k].lo, hi: p.kpis[k].hi, color: /no-PM/.test(p.id) ? C.mooring : C.tide, sub: `${unit === "$" ? "$" : ""}${auto(p.kpis[k].mean)}${unit === "$" ? "" : " " + unit}` }));
      root.append(h("div", { class: "sect" }, h("h2", {}, "Maintain M3 now, later or not at all?"),
        h("p", { class: "muted" }, "The same optimised schedule with four maintenance choices for the risky mill, each simulated in the same worlds. Total cost counts lateness penalties, breakdown costs and the maintenance itself."),
        h("div", { class: "grid cols-2" },
          h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Expected total cost")), barsCI(items("total_cost", "$"), { w: 560, left: 170, label: "Total cost by maintenance option" })),
          h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Expected breakdowns")), barsCI(items("failures", "breakdowns"), { w: 560, left: 170, label: "Breakdowns by maintenance option" })))));
    }

    // state
    const jt = h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, ["Order", "Customer", "Product", "Qty", "Ops", "Due before", "Due now", "Penalty $/h", "Status"].map((x, i) => h("th", { class: i < 3 ? "l" : "" }, x)))),
      h("tbody", {}, st.jobs.slice().sort((a, b) => a.due - b.due).map((j) => h("tr", {}, h("td", { class: "l" }, j.id), h("td", { class: "l" }, j.customer), h("td", { class: "l" }, j.product), h("td", {}, j.qty), h("td", {}, `${j.ops.length - j.done}`),
        h("td", {}, clock(j.due0)), h("td", { class: j.due !== j.due0 ? "amber" : "" }, clock(j.due)), h("td", {}, fmt(j.weight)), h("td", {}, j.running ? `running on ${j.running[0]}` : "queued")))));
    root.append(h("div", { class: "sect" }, h("h2", {}, "The state the plans react to"),
      h("div", { class: "grid cols-2" },
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Machine failure risk, next 24 h"), h("p", {}, "From each machine's Weibull clock at its current age")),
          barsCI(st.machines.slice().sort((a, b) => b.p24 - a.p24).map((m) => ({ label: `${m.id} (${m.wc.toLowerCase()})`, v: m.p24, color: m.p24 > 0.25 ? C.mooring : C.hull, sub: `${pct(m.p24)}${m.p24 !== m.p24_0 ? ` (was ${pct(m.p24_0)})` : ""}` })), { w: 560, left: 130, label: "Machine failure risk" })),
        h("div", { class: "glass panel scroll" }, h("header", {}, h("h3", {}, "Open orders")), jt))));

    // quotes
    const Q = F.quotes; const best = Q.filter((q) => !q.dominated).sort((a, b) => a.lead - b.lead || a.price - b.price)[0] || Q[0];
    const W = 560, H = 260, L = 64, Rr = 20, T = 16, B = 40;
    const lx = Q.map((q) => q.lead), py = Q.map((q) => q.price);
    const qlo = Math.min(...Q.map((q) => q.q.p50)); const x0 = Math.max(0, Math.floor(qlo * 0.8 / 4) * 4), x1 = Math.max(...lx) * 1.12 + 8, y0 = Math.min(...py) * 0.95, y1 = Math.max(...py) * 1.05;
    const X = (v) => L + ((v - x0) / (x1 - x0)) * (W - L - Rr), Y = (v) => T + (1 - (v - y0) / (y1 - y0)) * (H - T - B);
    let sv = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Quote options: promised lead time vs price">`;
    for (const v of ticks(y0, y1, 4)) sv += `<line class="gr" x1="${L}" x2="${W - Rr}" y1="${Y(v)}" y2="${Y(v)}"/><text class="tx" x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">$${fmt(v)}</text>`;
    for (const v of ticks(x0, x1, 5)) sv += `<text class="tx" x="${X(v)}" y="${H - 18}" text-anchor="middle">${fmt(v)} h</text>`;
    sv += `<text class="tx" x="${(L + W) / 2}" y="${H - 2}" text-anchor="middle">promised lead time</text>`;
    Q.forEach((q) => { sv += `<line x1="${X(q.q.p50)}" x2="${X(q.lead)}" y1="${Y(q.price)}" y2="${Y(q.price)}" stroke="${q.dominated ? C.faint : C.tide}" stroke-width="2"/><circle cx="${X(q.lead)}" cy="${Y(q.price)}" r="7" fill="${q.dominated ? "none" : q === best ? C.sodium : C.tide}" stroke="${q.dominated ? C.faint : "none"}" stroke-width="2"><title>${esc(q.option)}: ${q.lead} h, $${fmt(q.price)}</title></circle><text class="tl" x="${X(q.lead) + 11}" y="${Y(q.price) + (Q.filter((o) => Math.abs(Y(o.price) - Y(q.price)) < 14 && o !== q && o.price > q.price).length ? 16 : 4)}">${esc(q.option)}${q.dominated ? " (dominated)" : ""}</text>`; });
    sv += `</svg>`;
    root.append(h("div", { class: "sect" }, h("h2", {}, "QuotePulse: what to promise a new customer"),
      h("p", { class: "muted" }, "An RFQ for 80 gears is inserted into the recommended plan as a what-if. The promised lead time is the 90th percentile of simulated completion; the price is cost plus the expected cost the order pushes onto existing orders, plus margin, inside a floor and a ceiling."),
      h("div", { class: "grid cols-2" },
        h("div", { class: "glass panel" }, svgEl(sv), h("p", { class: "note" }, "Dot: promised lead time (p90). Line back to the median completion. Hollow: beaten on both promise and price by another option.")),
        h("div", { class: "glass panel" },
          h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, ["Option", "Promise", "Median", "Displacement", "Direct cost", "Price"].map((x, i) => h("th", { class: i ? "" : "l" }, x)))),
            h("tbody", {}, Q.map((q) => h("tr", { class: q === best ? "rec" : "" }, h("td", { class: "l" }, q.option, q.dominated ? h("span", { class: "chip", style: "margin-left:6px" }, "dominated") : null), h("td", {}, `${fmt(q.lead)} h`), h("td", {}, `${fmt(q.q.p50, 1)} h`),
              h("td", { title: `95% CI ${q.disp_ci[0]} to ${q.disp_ci[1]}` }, `$${fmt(q.disp)}`), h("td", {}, `$${fmt(q.direct)}`), h("td", {}, h("b", {}, `$${fmt(q.price)}`)))))),
          h("div", { class: "expl", style: "margin-top:14px" }, best.text)))));
  }

  // ------------------------------------------------------------------ data tab
  function data(root) {
    const X = D.data;
    const sensors = [["vibration_rms_mm_s", "Vibration (mm/s)"], ["temperature_c", "Temperature (°C)"], ["spindle_current_a", "Spindle current (A)"], ["hydraulic_bar", "Hydraulic pressure (bar)"]];
    let sensor = sensors[0][0]; let truth = false;
    const seg = h("div", { class: "seg", role: "group", "aria-label": "Sensor" });
    const truthBtn = h("button", { class: "btn", "aria-pressed": "false" }, "Show hidden truth");
    const chartHost = h("div"); const truthHost = h("div");
    const mk = X.markers; const hrs = X.hours; const day = (v) => `day ${fmt(v / 24, 0)}`;
    function render() {
      seg.replaceChildren(...sensors.map(([k, l]) => h("button", { "aria-pressed": String(k === sensor), onclick: () => { sensor = k; render(); } }, l)));
      const bands = [...mk.pm.map(([a, b]) => ({ x0: a, x1: Math.max(b, a + 2), color: C.good, op: 0.35, title: "planned maintenance" })), ...mk.cm.map(([a, b, n]) => ({ x0: a, x1: Math.max(b, a + 2), color: C.mooring, op: 0.3, title: "repair: " + n }))];
      const marks = [...mk.failures.map(([x, m]) => ({ x, color: C.mooring, title: truth ? `failure (true mode: ${m})` : "failure" })), ...mk.warnings.map(([x, c]) => ({ x, color: C.sodium, tick: true, title: "warning " + c }))];
      chartHost.replaceChildren(lineChart({ series: [{ xs: hrs, ys: X.series[sensor], color: C.tide, name: sensor, width: 1.3 }], h: 230, xfmt: day, bands, marks, y0: Math.min(...X.series[sensor].filter((v) => v != null)) * 0.95, ylabel: sensors.find(([k]) => k === sensor)[1] + `, machine ${X.machine}, hourly mean`, label: "sensor history" }).el);
      truthBtn.setAttribute("aria-pressed", String(truth)); truthBtn.textContent = truth ? "Hide hidden truth" : "Show hidden truth";
      truthHost.replaceChildren(...(truth ? [lineChart({ series: [["bearing", C.sodium], ["spindle", C.hull], ["hydraulic", C.violet]].map(([m, c]) => ({ xs: hrs, ys: X.series["wear_ratio_" + m], color: c, name: m + " wear", width: 1.8 })), h: 180, xfmt: day, marks: mk.failures.map(([x, m]) => ({ x, color: C.mooring, title: m })), y0: 0, y1: 1.15, ylabel: "Hidden wear / failure threshold (a mode fails at 1.0)", label: "hidden wear" }).el,
        h("div", { class: "legend" }, [["#f2a93b", "bearing"], ["#6c8cff", "spindle"], ["#b48cff", "hydraulic"]].map(([c, l]) => h("span", {}, h("i", { style: `background:${c}` }), l + " wear")),
          h("span", {}, `true failure modes this machine: ${mk.failures.map((f) => f[1]).join(", ") || "none"}`))] : []));
    }
    truthBtn.addEventListener("click", () => { truth = !truth; render(); });
    const corr = X.corr; const modes = ["bearing", "spindle", "hydraulic"];
    const heat = h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, h("th", { class: "l" }, "Sensor"), modes.map((m) => h("th", {}, m + " wear")))),
      h("tbody", {}, sensors.map(([k, l]) => h("tr", {}, h("td", { class: "l" }, l), modes.map((m) => { const v = corr[k][m]; const a = Math.min(1, Math.abs(v));
        return h("td", { style: `background:${v >= 0 ? `rgba(242,169,59,${a * 0.55})` : `rgba(108,140,255,${a * 0.55})`}` }, fmtS(v, 2)); })))));
    const dqRows = X.dq.map((d) => h("tr", {}, h("td", { class: "l" }, d.issue.replace(/_/g, " ")), h("td", {}, d.injected), h("td", {}, d.flagged), h("td", { class: d.precision > 0.95 ? "good" : "amber" }, fmt(d.precision, 2)), h("td", { class: d.recall > 0.95 ? "good" : "amber" }, fmt(d.recall, 2))));
    const wc = X.win_curve;
    const ml = X.ml;
    // port data
    const ee = X.eta_err.slice().sort((a, b) => b[0] - a[0]);
    const eta = lineChart({ series: [{ xs: ee.map((r) => -r[0]), ys: ee.map((r) => r[1]), color: C.sodium, name: "mean error", width: 2.4 }, { xs: ee.map((r) => -r[0]), ys: ee.map((r) => r[3]), color: C.muted, dash: "4 3", name: "10th percentile" }, { xs: ee.map((r) => -r[0]), ys: ee.map((r) => r[4]), color: C.muted, dash: "4 3", name: "90th percentile" }],
      w: 460, h: 260, xt: 4, xfmt: (v) => `${-v} h`, y0: Math.min(...ee.map((r) => r[3])) * 1.1, y1: Math.max(...ee.map((r) => r[4])) * 1.1, ylabel: "Announced minus actual arrival (h), by hours before arrival", label: "ETA error by horizon" });
    const dec = X.decomp; const comps = [["service_effect_h", "service reliability", C.hull], ["weather_h", "monsoon weather", C.tide], ["propagation_h", "delay from previous port", C.sodium], ["noise_h", "noise", C.faint]];
    const DW = 460, DL = 56, rowH = 24, DH = 16 + dec.length * rowH + 24;
    const vmin = Math.min(0, ...dec.map((d) => comps.reduce((s, [k]) => s + Math.min(0, d[k]), 0))), vmax = Math.max(...dec.map((d) => comps.reduce((s, [k]) => s + Math.max(0, d[k]), 0)));
    const DX = (v) => DL + ((v - vmin) / (vmax - vmin || 1)) * (DW - DL - 20);
    let ds = `<svg class="chart" viewBox="0 0 ${DW} ${DH}" role="img" aria-label="Delay decomposition by service">`;
    ds += `<line x1="${DX(0)}" x2="${DX(0)}" y1="8" y2="${DH - 20}" stroke="${C.muted}"/>`;
    dec.forEach((d, i) => { let pos = 0, neg = 0; const y = 10 + i * rowH; ds += `<text class="tl" x="${DL - 8}" y="${y + 15}" text-anchor="end">${esc(d.service)}</text>`;
      for (const [k, l, c] of comps) { const v = d[k]; const a = v >= 0 ? pos : neg + v; ds += `<rect x="${DX(a)}" y="${y + 3}" width="${Math.abs(DX(a + Math.abs(v)) - DX(a))}" height="${rowH - 8}" fill="${c}" opacity=".85"><title>${esc(d.service)} ${esc(l)}: ${fmtS(v, 2)} h</title></rect>`; if (v >= 0) pos += v; else neg += v; }
      ds += `<text class="tx" x="${DX(pos) + 5}" y="${y + 15}">${fmtS(d.total_delay_h, 1)} h</text>`; });
    for (const v of ticks(vmin, vmax, 6)) ds += `<text class="tx" x="${DX(v)}" y="${DH - 4}" text-anchor="middle">${fmt(v, 0)} h</text>`;
    ds += "</svg>";
    const tr = X.tracks; const lats = tr.flatMap((t) => t.lat), lons = tr.flatMap((t) => t.lon);
    const MW = 460, MH = 300; const la0 = Math.min(...lats, 1.2), la1 = Math.max(...lats), lo0 = Math.min(...lons), lo1 = Math.max(...lons, 103.7);
    const sc = Math.min((MW - 40) / (lo1 - lo0), (MH - 40) / (la1 - la0)); const MX = (v) => 20 + (v - lo0) * sc, MY = (v) => MH - 20 - (v - la0) * sc;
    let ms = `<svg class="chart" viewBox="0 0 ${MW} ${MH}" role="img" aria-label="Synthetic AIS approach tracks">`;
    tr.forEach((t, i) => { ms += `<polyline points="${t.lon.map((v, j) => `${MX(v).toFixed(1)},${MY(t.lat[j]).toFixed(1)}`).join(" ")}" fill="none" stroke="${[C.tide, C.sodium, C.hull, C.violet, C.good, C.mooring][i % 6]}" stroke-width="1.6" opacity=".9"><title>${esc(t.call)} ${esc(t.service)} from ${esc(t.approach)}</title></polyline>`; });
    ms += `<circle cx="${MX(103.62)}" cy="${MY(1.245)}" r="6" fill="${C.ink}"/><text class="tl" x="${MX(103.62) + 9}" y="${MY(1.245) + 4}">port</text></svg>`;

    root.append(
      h("div", { class: "glass panel" }, h("h1", { style: "font-size:clamp(26px,3vw,36px)" }, "Synthetic data where the truth is known"),
        h("p", { class: "lede" }, `The generators simulate a world with hidden parameters, then write only what a real plant or port would log: ${fmt(X.rows.telemetry)} sensor readings, ${fmt(X.rows.work_orders)} work orders, ${fmt(X.rows.rfqs)} RFQs and ${fmt(X.n_calls)} ship calls in this sample. Because the hidden wear, failure modes, customer budgets and delay causes are saved, every model and every data check can be scored against the truth.`)),
      h("div", { class: "sect" }, h("h2", {}, `Machine ${X.machine}: what the sensors saw`),
        h("p", { class: "muted" }, "Hourly means over 90 days. Green bands: planned maintenance. Red bands: repairs. Red lines: failures. Amber ticks along the bottom: warning codes. Turn on the hidden truth to see the wear processes that drive everything."),
        h("div", { class: "glass panel" }, h("header", {}, seg, h("span", { class: "spacer" }), truthBtn), chartHost, truthHost)),
      h("div", { class: "grid cols-2 sect" },
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Which sensor tracks which wear mode?"), h("p", {}, "Spearman correlation on running machines, all machines")), heat,
          h("p", { class: "note" }, "Each mode leaves its own signature, blurred by job-specific confounders (material and tooling change vibration and spindle load per order).")),
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Do the data checks catch the injected errors?"), h("p", {}, "Scored against the injection log")),
          h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, ["Issue", "Injected", "Flagged", "Precision", "Recall"].map((x, i) => h("th", { class: i ? "" : "l" }, x)))), h("tbody", {}, dqRows)))),
      h("div", { class: "grid cols-2 sect" },
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "RFQ win rate by price"), h("p", {}, "Our quoted price / estimated cost; customers' budgets and competitor bids are hidden")),
          barsCI(wc.map(([m, n, w]) => ({ label: `×${fmt(m, 2)}  (${n})`, v: w, color: C.tide, sub: pct(w) })), { w: 560, left: 110, label: "Win rate by markup" })),
        h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Baseline models vs the hidden truth")),
          h("dl", { class: "kv" },
            h("dt", {}, "Failure-mode classifier"), h("dd", {}, ml.mode_acc != null ? `${pct(ml.mode_acc)} accuracy on ${ml.n_fail} failures (majority guess ${pct(ml.mode_base)})` : ml.note || "–"),
            h("dt", {}, "RFQ win model"), h("dd", {}, ml.win_auc != null ? `held-out AUC ${fmt(ml.win_auc, 2)} (logistic regression on markup and lead time)` : "–"),
            h("dt", {}, "Failures in this sample"), h("dd", {}, Object.entries(X.fail_modes).map(([k, v]) => `${v} ${k}`).join(", "))),
          h("p", { class: "note" }, "Deliberately simple starting points: the research track is to beat them, for example with survival models for remaining life or a win model that recovers each customer's lead-time sensitivity."))),
      h("div", { class: "sect" }, h("h2", {}, "Port side: ship arrivals"),
        h("p", { class: "muted" }, "Liner services with hidden reliability effects, a monsoon-season weather process and delays carried from port to port. Shipping agents' ETA announcements are optimistic and get better as the ship approaches."),
        h("div", { class: "grid cols-3" },
          h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "ETA error as arrival nears")), eta.el, h("p", { class: "note" }, "Amber: mean. Dashed: 10th to 90th percentile. Negative = the ship arrives later than announced.")),
          h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "Why ships are late, by service")), svgEl(ds),
            h("div", { class: "legend" }, comps.map(([, l, c]) => h("span", {}, h("i", { style: `background:${c}` }), l)))),
          h("div", { class: "glass panel" }, h("header", {}, h("h3", {}, "AIS approach tracks")), svgEl(ms), h("p", { class: "note" }, "Synthetic positions in the format of public AIS feeds, used for the ETA-prediction track.")))));
    render();
  }

  // ------------------------------------------------------------------ method tab
  function method(root) {
    const steps = [["Event", "a ship is late, a crane wears, an order is rushed"], ["Candidate plans", "rules, optimisers per operator profile, twin-guided search"], ["Validator", "independent code checks every hard rule"],
      ["Stochastic twin", "each plan in the same 20 to 30 random worlds"], ["Pareto + profile", "weights act on relative change, never mix units"], ["Explanation", "every number traced to the facts"], ["Human decision", "approve, choose another, or reject; logged"]];
    const W = 1100, bw = 140, gap = (W - 20 - steps.length * bw) / (steps.length - 1);
    let sv = `<svg class="chart" viewBox="0 0 ${W} 190" role="img" aria-label="Decision loop"><defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" fill="${C.muted}"/></marker></defs>`;
    steps.forEach(([t, d], i) => { const x = 10 + i * (bw + gap);
      sv += `<rect x="${x}" y="20" width="${bw}" height="92" rx="14" fill="rgba(232,241,248,.06)" stroke="${i === 3 ? C.tide : "rgba(232,241,248,.2)"}"/><text class="tl" x="${x + bw / 2}" y="44" text-anchor="middle" style="font-size:14px">${esc(t)}</text>`;
      const words = d.split(" "); let line = "", ly = 64; for (const w of words) { if ((line + " " + w).length > 21) { sv += `<text class="tx" x="${x + bw / 2}" y="${ly}" text-anchor="middle">${esc(line.trim())}</text>`; line = w; ly += 14; } else line += " " + w; }
      sv += `<text class="tx" x="${x + bw / 2}" y="${ly}" text-anchor="middle">${esc(line.trim())}</text>`;
      if (i < steps.length - 1) sv += `<line x1="${x + bw + 4}" x2="${x + bw + gap - 4}" y1="66" y2="66" stroke="${C.muted}" marker-end="url(#ar)"/>`; });
    sv += `<path d="M${W - 10 - bw / 2},114 C${W - 10 - bw / 2},170 ${10 + bw / 2},170 ${10 + bw / 2},114" fill="none" stroke="${C.sodium}" stroke-dasharray="5 4" marker-end="url(#ar)"/><text class="tx" x="${W / 2}" y="182" text-anchor="middle">approved plan becomes the new current plan; the next event starts the loop again</text></svg>`;
    const fixes = [
      ["Time-indexed x(v,b,t) binaries", "Interval variables in CP-SAT: one start per vessel, optional intervals per (berth, cranes, yard, AGV level), NoOverlap and Cumulative constraints"],
      ["A weighted sum adding minutes to kWh", "Pareto front on simulated KPIs; profiles weight relative improvement with a materiality floor per KPI"],
      ["\"Confidence 78%\" with no definition", "P(better): share of paired simulated worlds where the plan beats the current one, with a Wilson interval"],
      ["Optimiser and twin were the same model", "The twin adds per-move AGV trips, lane congestion, yard-crane queues, batteries, breakdowns and ETA noise"],
      ["Constraints as a pre-filter on 10,000 actions", "Constraints live in the model; a separate validator checks solver output and operator edits alike"],
      ["An LLM that might invent numbers", "Template-first explanations; a verifier rejects any rewrite containing a number not in the facts"],
      ["Factory MVP without a scheduler", "The job-shop scheduler is the core; maintenance is a scheduled decision; a quote is a what-if insertion"],
      ["Offline RL on one factory's logs", "Dropped; RL belongs inside the twin (AGV dispatching), where data is unlimited"],
    ];
    const learned = [
      ["Yard cranes are a coupled resource", "Two busy ships feeding one yard zone overwhelm its cranes; added as a capacity constraint and a validator warning."],
      ["An AGV shortage slows cranes; it does not block a ship", "A hard AGV cap made the planner queue ships; AGV level became a decision with proportionally longer calls."],
      ["Calibrate the planner against the twin", "Free-flow AGV cycles were about 1.4× too optimistic; the factor is fitted from the twin's true cycle times."],
      ["No deterministic model ranks plans reliably", "Spearman 0.67 to 0.78 against the twin, so the twin judges: the planner proposes neighbours and keeps only what wins in simulation."],
      ["A strong rule is hard to beat", "The FCFS plan beats the deterministic joint optimisers in simulation; the twin-guided search beats it by 8% with three changes."],
    ];
    root.append(
      h("div", { class: "glass panel" }, h("h1", { style: "font-size:clamp(26px,3vw,36px)" }, "How it works"),
        h("p", { class: "lede" }, "One decision kernel, two domain packs. The kernel owns the loop; a domain supplies its events, planners, validator and simulator. Everything is Python with no heavy dependencies; OR-Tools CP-SAT is used when installed.")),
      h("div", { class: "glass panel sect" }, svgEl(sv)),
      h("div", { class: "grid cols-2 sect" },
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "What the first plan got wrong")),
          h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, h("th", { class: "l" }, "Original"), h("th", { class: "l" }, "What the code does instead"))),
            h("tbody", {}, fixes.map(([a, b]) => h("tr", { style: "cursor:default" }, h("td", { class: "l muted", style: "white-space:normal;vertical-align:top;width:38%" }, a), h("td", { class: "l", style: "white-space:normal" }, b)))))),
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "What building it taught")),
          h("dl", { class: "kv", style: "grid-template-columns:1fr" }, learned.flatMap(([a, b]) => [h("dt", { style: "color:var(--ink);font-weight:600;margin-top:8px" }, a), h("dd", { class: "muted" }, b)])))),
      h("div", { class: "grid cols-2 sect" },
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "Can a planning model rank plans?"), h("p", {}, "30 random plans, 5 worlds each")),
          h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, h("th", { class: "l" }, "Planning model"), h("th", {}, "Spearman vs twin"), h("th", {}, "Mean abs error"))),
            h("tbody", {}, [["Free-flow, no coupling", "+0.78", "57%"], ["Calibrated, yard stock only", "+0.78", "57%"], ["Calibrated, AGV soft + yard cranes + yard", "+0.67", "31%"], ["Calibrated, AGV hard + yard cranes + yard", "+0.68", "33%"]]
              .map((r) => h("tr", { style: "cursor:default" }, h("td", { class: "l" }, r[0]), h("td", {}, r[1]), h("td", {}, r[2]))))),
          h("p", { class: "note" }, "Coupled models predict levels better but rank worse. From experiments/port_model_validation.py.")),
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "Exact vs heuristic optimiser"), h("p", {}, "Planning cost, lower is better; CP-SAT warm-started from the annealer, 20 s")),
          h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, h("th", { class: "l" }, "Planning model"), h("th", {}, "Annealer"), h("th", {}, "CP-SAT"), h("th", {}, "Status"))),
            h("tbody", {}, [["No coupling", "1.50", "1.50", "optimal"], ["Yard stock only", "1.50", "1.50", "optimal"], ["AGV soft + yard cranes + yard", "0.88", "0.43", "feasible"], ["AGV hard + yard cranes + yard", "0.83", "0.46", "feasible"]]
              .map((r) => h("tr", { style: "cursor:default" }, h("td", { class: "l" }, r[0]), h("td", {}, r[1]), h("td", {}, r[2]), h("td", {}, r[3]))))),
          h("p", { class: "note" }, "Run in CI with OR-Tools. Whether CP-SAT's lower planning cost survives the twin is the next experiment."))),
      h("div", { class: "grid cols-2 sect" },
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "Run it yourself")),
          h("div", { class: "expl" }, "pip install -e \".[dev,opt]\"\noos demo port --html runs/port.html\noos demo factory\noos datagen factory --preset small --out data/factory\noos check-data data/factory\noos dashboard --out docs        # rebuild this page\npytest -q")),
        h("div", { class: "glass panel" }, h("header", {}, h("h2", {}, "Honest limits")),
          h("ul", { class: "list muted" }, h("li", {}, "All scenarios and numbers are synthetic and illustrative; nothing here is operational data."),
            h("li", {}, "Cranes are pooled per quay zone; crane non-crossing and named-crane assignment are not modelled yet."),
            h("li", {}, "Results come from one deck scenario; the main experiment over many random scenarios is still to run."),
            h("li", {}, "RL dispatching and ETA prediction on real AIS data are open research tracks."),
            h("li", {}, `This page was built on ${D.built} in ${D.build_s} s from the engine's own runs.`)))));
  }


  // ------------------------------------------------------------------ boot
  async function boot() {
    shell();
    D = window.__OOS__;
    if (!D) {
      $("main").prepend(h("div", { class: "loading" }, "Dashboard data (data/dashboard.js) is missing. Build it with: oos dashboard --out docs"));
      return;
    }
    go(location.hash.slice(1) || "overview", false);
  }
  boot();
})();
