/* ATK Logic — web client (no build step, no external deps) */
"use strict";

// ---------------------------------------------------------------------------
// utils
// ---------------------------------------------------------------------------
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "style") e.style.cssText = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
}
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
function fmtSec(s, prec = 3) {
  const a = Math.abs(s);
  if (a === 0) return "0 s";
  if (a < 1e-6) return (s * 1e9).toFixed(Math.max(0, prec - 2)) + " ns";
  if (a < 1e-3) return (s * 1e6).toFixed(prec) + " µs";
  if (a < 1) return (s * 1e3).toFixed(prec) + " ms";
  return s.toFixed(prec + 1) + " s";
}
function fmtFreq(f) {
  if (!isFinite(f) || f <= 0) return "—";
  if (f >= 1e6) return (f / 1e6).toFixed(3) + " MHz";
  if (f >= 1e3) return (f / 1e3).toFixed(3) + " kHz";
  return f.toFixed(2) + " Hz";
}
const fmtBytes = (b) => b > 1e9 ? (b / 1e9).toFixed(1) + " GB" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : b > 1e3 ? (b / 1e3).toFixed(0) + " kB" : b + " B";
const pad = (n, w = 2) => String(n).padStart(w, "0");
function fmtWall(t, ms = true) {
  const d = new Date(t * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` + (ms ? "." + pad(d.getMilliseconds(), 3) : "");
}
function toast(msg, kind = "info", ms = 3500) {
  const t = el("div", { class: `toast ${kind}` }, msg);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
}
async function api(path, opt = {}) {
  const r = await fetch(path, opt);
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r;
}
const post = (p, b) => api(p, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b || {}) });
function store(k, v) { try { localStorage.setItem("atk." + k, JSON.stringify(v)); } catch (e) {} }
function load(k, d) { try { const v = localStorage.getItem("atk." + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } }

// ---------------------------------------------------------------------------
// state
// ---------------------------------------------------------------------------
const PALETTE = ["#ff5d6c", "#ff8b3e", "#f5c84b", "#7bd862", "#3ccf91", "#22c3e6", "#4f8cff", "#8b7bff",
  "#c77dff", "#ff7ac6", "#e0a37a", "#b5d33d", "#4fd1c5", "#6fa8ff", "#b197fc", "#a0aec0"];
const ACCENTS = ["#4f8cff", "#3ccf91", "#22c3e6", "#8b7bff", "#ff7ac6", "#ff8b3e", "#f5c84b", "#ff5d6c"];
const DEC_COLORS = { uart: "#3ccf91", spi: "#f5b84b", i2c: "#b197fc", can: "#ff8b3e", onewire: "#22c3e6", ws2812: "#ff7ac6", sigrok: "#8fa3b8", auto: "#4fd1c5" };
const DEC_LABEL = { onewire: "1-Wire", sigrok: "Library", auto: "Auto" };
const decLabel = (t) => DEC_LABEL[t] || t.toUpperCase();
const NCH = 16;

const UI = {
  theme: load("theme", "dark"),
  accent: load("accent", ACCENTS[0]),
  names: load("names", Array.from({ length: NCH }, (_, i) => `CH${pad(i + 1)}`)),
  colors: load("colors", PALETTE.slice()),
  hidden: load("hidden", Array(NCH).fill(false)),
  rowH: load("rowH", 30),
  fill: load("fill", true),
  grid: load("grid", true),
  sbw: load("sbw", 280),
  bph: load("bph", 220),
  runDetect: load("runDetect", false),      // auto-detect on the first capture of a continuous run
  decoders: load("decoders", [{ id: "d1", type: "uart", name: "UART", enabled: true, ch: { rx: 1, tx: "" },
    baud: 115200, data_bits: 8, parity: "none", stop_bits: 1, invert: false, fmt: "ascii" }]),
};
const saveUI = (k) => store(k, UI[k]);

const S = {
  status: { state: "offline", settings: {}, stats: {} },
  caps: [],               // meta, oldest → newest
  capId: null,
  cap: null,              // meta of viewed capture
  rate: 20e6,
  n: 10_000_000,
  V: { start: 0, end: 10_000_000 },
  cache: null,            // wave cache {id,start,end,px,ch}
  ov: {},                 // overview cache per capture id
  ann: [], annByRow: {}, annFor: null,
  cursors: { a: null, b: null },
  hover: null,
  search: { q: "", hits: [], idx: -1 },
  previews: {},           // cap id → decoded text preview
  wsOK: false,
};

// ---------------------------------------------------------------------------
// theme
// ---------------------------------------------------------------------------
let TH = {};
function applyTheme() {
  const sys = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  const t = UI.theme === "system" ? sys : UI.theme;
  document.documentElement.dataset.theme = t;
  document.documentElement.style.setProperty("--accent", UI.accent);
  document.documentElement.style.setProperty("--sbw", UI.sbw + "px");
  document.documentElement.style.setProperty("--bph", UI.bph + "px");
  const cs = getComputedStyle(document.documentElement);
  for (const k of ["bg", "panel", "panel2", "raise", "border", "text", "muted", "faint", "wave-bg", "grid", "grid2", "accent", "ok", "warn", "err"])
    TH[k] = cs.getPropertyValue("--" + k).trim();
  TH.dark = t === "dark";
  requestDraw();
}
matchMedia("(prefers-color-scheme: light)").addEventListener("change", applyTheme);

// ---------------------------------------------------------------------------
// websocket
// ---------------------------------------------------------------------------
let ws;
function connectWS() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { S.wsOK = true; $("#sbConn").textContent = "server connected"; };
  ws.onclose = () => {
    S.wsOK = false;
    setStatus({ state: "offline", message: "server unreachable" });
    $("#sbConn").textContent = "server offline — retrying…";
    setTimeout(connectWS, 1500);
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    switch (m.type) {
      case "hello":
        setStatus(m.status);
        S.caps = m.captures;
        $("#log").innerHTML = "";
        m.log.forEach(addLog);
        renderCaps();
        if (S.caps.length && !S.capId) { selectCapture(S.caps[S.caps.length - 1].id); applyHash(); }
        break;
      case "status": setStatus(m); break;
      case "log": addLog(m); if (m.level === "error") toast(m.text, "error"); break;
      case "capture": onNewCapture(m); break;
      case "skipped": renderStats(m.stats); break;
      case "cleared": S.caps = []; S.capId = null; S.cap = null; S.cache = null; renderCaps(); showEmpty(); break;
      case "reload":
        const keepId = S.capId;
        S.caps = m.captures; S.ov = {}; S.capId = null; renderCaps();
        if (m.keep && S.caps.some((c) => c.id === keepId)) selectCapture(keepId);
        else if (S.caps.length) selectCapture(S.caps[0].id);
        break;
    }
  };
}

// ---------------------------------------------------------------------------
// device status + controls
// ---------------------------------------------------------------------------
function setStatus(st) {
  S.status = { ...S.status, ...st };
  if (st.rate && !S.cap) S.rate = st.rate;
  renderAcq();
  const s = S.status;
  const pill = $("#devPill");
  pill.dataset.s = s.state;
  const id = s.device ? ` · ${s.device.split(" · ")[0]}` : "";     // versions are in the tooltip
  const label = { ready: "ready", capturing: "capturing", connecting: "connecting…", disconnected: "disconnected",
    error: "error", offline: "server offline" }[s.state] || s.state;
  $("#devText").textContent = label + (s.state === "ready" || s.state === "capturing" ? id : "");
  pill.title = [s.device, s.message].filter(Boolean).join("\n");
  // the analyzer's own LED: red = not connected, green = connected, blue = capturing
  const led = s.state === "offline" ? "" : s.led || ({ ready: "green", capturing: "blue" }[s.state] || "red");
  $("#devLed").dataset.c = led;
  $("#devLed").title = led ? `Analyzer LED: ${led} — ${{ green: "connected", blue: "capturing", red: "not connected" }[led]}` : "Analyzer LED: unknown (server offline)";
  const busy = s.state === "connecting" || s.state === "offline";
  $("#btnCapture").disabled = busy || s.continuous;
  S.single = s.state === "capturing" && !s.continuous;      // a long single capture can be cancelled
  $("#btnCapture").lastChild.textContent = S.single ? "Cancel" : "Capture";
  $("#btnRun").disabled = busy;
  $("#btnRun").classList.toggle("on", !!s.continuous);
  $("#btnRun span").textContent = s.continuous ? "Stop" : "Run";
  $("#btnRecord").classList.toggle("on", !!s.recording);
  $("#btnRecord span").textContent = s.recording ? `Rec ${s.rec_count || 0}` : "Rec";
  $("#btnConnect").textContent = s.state === "ready" || s.state === "capturing" ? "Reconnect" : "Connect";
  if ("next_capture_in" in st) setNextCapture(s.continuous && s.next_capture_in);
  renderStats(s.stats);
  syncSettingsForm();
  if (!$("#chanList").contains(document.activeElement)) renderChannels();
}
const fmtRate = (hz) => hz >= 1e9 ? `${hz / 1e9} GS/s` : hz >= 1e6 ? `${hz / 1e6} MS/s` : `${hz / 1e3} kS/s`;
const fmtCount = (n) => n >= 1e6 ? `${+(n / 1e6).toFixed(2)} M` : n >= 1e3 ? `${+(n / 1e3).toFixed(1)} k` : `${n}`;
function renderAcq(force = false) {
  const st = S.status.settings || {};
  if (!st.sample_rate) return;
  const nch = recordedCount(st), dur = st.depth / st.sample_rate;
  if (force || document.activeElement !== $("#tbRate")) fillRateSelect($("#tbRate"), nch, st.sample_rate);
  if (force || document.activeElement !== $("#tbDur")) fillDurSelect($("#tbDur"), dur, maxDepth(st.sample_rate, nch, hasPre(st), st.rle) / st.sample_rate);
  $("#acqDepth").textContent = `${fmtCount(st.depth)} samples`;
  const trig = Object.entries(st.trigger || {});
  const tb = $("#acqTrig");
  tb.hidden = !trig.length;
  tb.textContent = "⚡ " + trig.map(([c, v]) => `${UI.names[+c]}${(TRIG.find((t) => t[0] === v) || [])[1] || v}`).join(" & ");
  $("#acqRle").hidden = !st.rle;
  const ch = st.channels || [];
  $("#acqCh").hidden = !ch.length;
  $("#acqCh").textContent = `${ch.length} ch`;
}
function renderStats(st) {
  if (!st) return;
  S.status.stats = st;
  const p = [];
  if (st.captures) p.push(`<b>${st.captures}</b> captures`);
  if (st.cycle_s) p.push(`cycle <b>${st.cycle_s.toFixed(2)} s</b>`);
  if (st.coverage) p.push(`coverage <b>${Math.round(st.coverage * 100)}%</b>`);
  const left = S.nextAt && S.status.continuous ? (S.nextAt - performance.now()) / 1000 : 0;
  if (left > 0) p.push(`next in <b>${fmtCountdown(left)}</b>`);
  if (st.skipped) p.push(`skipped ${st.skipped}`);
  if (st.errors) p.push(`<span style="color:var(--err)">errors ${st.errors}</span>`);
  $("#runStats").innerHTML = p.join(" · ");
}

// continuous run with an interval: count down to the next capture between status messages
let nextTimer = null;
function setNextCapture(sec) {
  S.nextAt = sec > 0 ? performance.now() + sec * 1000 : null;
  clearInterval(nextTimer);
  nextTimer = S.nextAt ? setInterval(() => {
    if (!S.nextAt || performance.now() >= S.nextAt) { clearInterval(nextTimer); nextTimer = null; S.nextAt = null; }
    renderStats(S.status.stats);
  }, 200) : null;
}
function fmtCountdown(s) {
  if (s < 60) return `${s.toFixed(1)} s`;
  const t = Math.ceil(s), h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60, ss = String(t % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

$("#btnConnect").onclick = () => post("/api/connect").catch((e) => toast(e.message, "error"));
$("#btnCapture").onclick = () => doCapture();
$("#btnRun").onclick = () => toggleRun();
$("#btnRecord").onclick = () => post("/api/record", { on: !S.status.recording, names: UI.names }).catch((e) => toast(e.message, "error"));
function doCapture() { if (!$("#btnCapture").disabled) post(S.single ? "/api/cancel" : "/api/capture").catch((e) => toast(e.message, "error")); }
function toggleRun() {
  if ($("#btnRun").disabled) return;
  const starting = !S.status.continuous;
  S.runDetectPending = starting && UI.runDetect;
  post(starting ? "/api/start" : "/api/stop").catch((e) => { S.runDetectPending = false; toast(e.message, "error"); });
}
// "Detect the protocols on the first capture of a run": runs atk.autodetect on that capture's
// active channels and adds the decoders it finds (like Detect protocols → Add all best)
async function detectFirstOfRun(cap) {
  const chans = (cap.edges || []).map((n, c) => n > 0 ? c : -1).filter((c) => c >= 0);
  if (!chans.length) { toast("protocol detection: no activity in the first capture", "warn"); return; }
  try {
    const r = await post(`/api/captures/${cap.id}/autodetect`, { channels: chans, buses: true });
    const best = (r.best || []).filter((c) => c.decoder);
    if (!best.length) { toast("protocol detection: nothing recognised in the first capture", "warn"); return; }
    toast(`detected: ${best.map((c) => c.label).join(", ")}`, "ok");
    addDetected(best);
  } catch (e) { toast("protocol detection failed: " + e.message, "error"); }
}

// ---------------------------------------------------------------------------
// channels
// ---------------------------------------------------------------------------
const TRIG = [["X", "–", "no trigger"], ["R", "↑", "rising edge"], ["F", "↓", "falling edge"],
  ["C", "↕", "any edge"], ["1", "1", "high level"], ["0", "0", "low level"]];
function trigSelect(c) {
  const cur = (S.status.settings?.trigger || {})[String(c)] || "X";
  const sel = el("select", { class: "trig" + (cur !== "X" ? " on" : ""), title: "hardware trigger condition",
    onchange: (e) => {
      const t = { ...(S.status.settings?.trigger || {}) };
      if (e.target.value === "X") delete t[String(c)]; else t[String(c)] = e.target.value;
      post("/api/settings", { trigger: t }).catch((err) => toast(err.message, "error"));
    } }, ...TRIG.map(([v, g, tip]) => el("option", { value: v, title: tip }, g)));
  sel.value = cur;
  return sel;
}
// shown / hidden channels changed: redraw; when only the shown channels are recorded
// ("Record only the visible channels" or 1 GS/s), the recorded set follows
const shownChans = () => [...Array(NCH).keys()].filter((c) => !UI.hidden[c]);
function hiddenChanged() {
  saveUI("hidden"); renderChannels(); relayout(); renderAcq(true);
  const st = S.status.settings || {};
  if (!(st.channels || []).length) return;
  const rec = shownChans();
  if (!rec.length || rec.join() === st.channels.join()) return;
  const maxch = LIM().max_channels[String(st.sample_rate)] || NCH;
  if (rec.length > maxch) { toast(`${fmtRate(st.sample_rate)} records at most ${maxch} channels — still recording ${st.channels.map((c) => UI.names[c]).join(", ")}`, "warn"); return; }
  post("/api/settings", { channels: rec.length === NCH ? [] : rec }).catch((e) => toast(e.message, "error"));
}
function renderChannels() {
  const list = $("#chanList");
  list.innerHTML = "";
  for (let c = 0; c < NCH; c++) {
    const edges = S.cap ? S.cap.edges[c] : null;
    const row = el("div", { class: "ch" + (UI.hidden[c] ? " off" : "") },
      el("input", { type: "checkbox", checked: !UI.hidden[c], title: "show / hide",
        onchange: (e) => { UI.hidden[c] = !e.target.checked; hiddenChanged(); } }),
      el("input", { type: "color", class: "sw", value: UI.colors[c], title: "colour",
        oninput: (e) => { UI.colors[c] = e.target.value; saveUI("colors"); requestDraw(); } }),
      el("input", { class: "name", value: UI.names[c], spellcheck: "false",
        onchange: (e) => { UI.names[c] = e.target.value.trim() || `CH${pad(c + 1)}`; saveUI("names"); requestDraw(); renderDecoders(); } }),
      trigSelect(c),
      el("span", { class: "act" + (edges ? " hot" : ""), title: "edges in this capture" },
        S.cap && S.cap.enabled && !S.cap.enabled.includes(c) ? "off" :
        edges == null ? "" : edges ? `${edges > 9999 ? (edges / 1000).toFixed(0) + "k" : edges}↕` : (S.cap.l0[c] ? "hi" : "lo")));
    list.append(row);
  }
}
$("#chAll").onclick = () => { UI.hidden.fill(false); hiddenChanged(); };
$("#chActive").onclick = () => {
  if (!S.cap) return;
  const anyDec = new Set(enabledDecoders().flatMap((d) => decChans(d)));
  for (let c = 0; c < NCH; c++) UI.hidden[c] = !(S.cap.edges[c] > 0 || anyDec.has(c));
  hiddenChanged();
};

// ---------------------------------------------------------------------------
// decoders
// ---------------------------------------------------------------------------
const validCh = (v) => v !== "" && v != null && +v >= 0 && +v < NCH;
const enabledDecoders = () => UI.decoders.filter((d) => d.enabled);
const decColor = (d) => d.color || DEC_COLORS[d.type] || "#888";
// channels a decoder uses (0-based numbers); an Auto-detect decoder keeps them in d.channels
const decChans = (d) => (d.type === "auto" ? d.channels || [] : Object.values(d.ch || {})).filter(validCh).map(Number);
const chTag = (c) => `CH${pad(+c + 1)}`;
function fillCopyChannel() {
  const caps = S.caps.filter((c) => c.id !== S.capId && (!S.cap || c.rate === S.cap.rate));
  $("#cpFromCap").innerHTML = "";
  for (const c of caps) $("#cpFromCap").append(el("option", { value: c.id }, `#${c.seq} ${c.session || fmtWall(c.t)}`));
  for (const id of ["#cpFromCh", "#cpToCh"]) { $(id).innerHTML = ""; UI.names.forEach((n, i) => $(id).append(el("option", { value: i }, n))); }
  $("#cpGo").disabled = !caps.length || !S.capId;
}
$("#cpGo").onclick = async () => {
  try {
    const src = S.caps.find((c) => c.id === +$("#cpFromCap").value);
    const body = { from_capture: src.id, from_ch: +$("#cpFromCh").value, to_ch: +$("#cpToCh").value, align: $("#cpAlign").value };
    if (body.align === "trigger") { body.from_trigger = src.trigger ?? 0; body.to_trigger = S.cap.trigger ?? 0; }
    const r = await post(`/api/captures/${S.capId}/copy_channel`, body);
    toast(`copied: ${r.edges} edges`, "ok");
  } catch (e) { toast(e.message, "error"); }
};
$("#recOpenFile").onclick = () => $("#recFile").click();
$("#recFile").onchange = async (e) => {
  const f = e.target.files[0]; e.target.value = ""; if (!f) return;
  toast(`opening ${f.name}…`);
  try {
    const r = await fetch(`/api/import?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
    if (!r.ok) throw new Error(await r.text());
    const m = await r.json();
    $("#dlgRec").close(); $("#follow").checked = false;
    let added = 0;
    for (const d of m.decoders) {         // add the file's decoders unless an equal one exists
      const same = UI.decoders.find((x) => x.type === d.type && JSON.stringify(x.ch) === JSON.stringify(d.ch));
      if (same) { same.enabled = true; continue; }
      UI.decoders.push({ id: "d" + Date.now().toString(36) + added, enabled: true, ...d }); added++;
    }
    if (m.decoders.length) decodersChanged();
    setTimeout(() => { selectCapture(m.id, false); if (m.trigger != null) { S.cursors.a = m.trigger; requestDraw(); } }, 300);
    toast(`opened ${f.name}: ${fmtSec(m.samples / m.rate, 0)} at ${fmtRate(m.rate)}${added ? `, ${added} decoder(s) added` : ""}`, "ok");
  } catch (err) { toast("open failed: " + err.message, "error"); }
};
function serverDecoders() {
  return enabledDecoders().map(({ id, enabled, color, ...d }) => d);
}
function decoderRows(d) {
  const up = (r) => r.toUpperCase();
  if (d.type === "uart") return ["rx", "tx"].filter((r) => validCh(d.ch[r])).map((r) => ({ row: `${d.name} ${up(r)}`, anchor: +d.ch[r], dec: d }));
  if (d.type === "spi") return ["mosi", "miso"].filter((r) => validCh(d.ch[r])).map((r) => ({ row: `${d.name} ${up(r)}`, anchor: +d.ch[r], dec: d }));
  if (d.type === "i2c") return validCh(d.ch.sda) && validCh(d.ch.scl) ? [{ row: d.name, anchor: +d.ch.sda, dec: d }] : [];
  if (d.type === "sigrok") {            // rows come from the decoder's own annotation rows
    const anchor = Object.values(d.ch || {}).find(validCh);
    return Object.keys(S.annByRow).filter((r) => r.startsWith(d.name + " · ") || r === d.name)
      .map((r) => ({ row: r, anchor: anchor == null ? 0 : +anchor, dec: d }));
  }
  if (d.type === "auto") {              // "<name> · <found protocol> …": each annotation knows its channel
    const first = decChans(d)[0] ?? 0;
    return Object.keys(S.annByRow).filter((r) => r.startsWith(d.name + " · ") || r === d.name)
      .map((r) => ({ row: r, label: autoRowLabel(d, r), anchor: S.annByRow[r][0]?.ch ?? first, dec: d }));
  }
  const one = { can: "rx", onewire: "data", ws2812: "data" }[d.type];
  if (one) return validCh(d.ch[one]) ? [{ row: d.name, anchor: +d.ch[one], dec: d }] : [];
  return [];
}
// short gutter label of an Auto-detect row: "Auto · SPI mode 3, 8 bit, … MOSI" → "SPI mode 3 MOSI"
function autoRowLabel(d, r) {
  if (r === d.name) return r;
  const lab = r.slice(d.name.length + 3), m = lab.match(/ (RX|TX|MOSI|MISO)$/);
  return (m ? lab.slice(0, -m[0].length) : lab).split(",")[0] + (m ? " " + m[1] : "");
}
function decDesc(d) {
  const n = (r) => validCh(d.ch[r]) ? UI.names[+d.ch[r]] : "—";
  if (d.type === "uart") return `${n("rx")}${validCh(d.ch.tx) ? " / " + n("tx") : ""} · ${d.baud} ${d.data_bits}${d.parity[0].toUpperCase()}${d.stop_bits}${d.invert ? " inv" : ""}`;
  if (d.type === "spi") return `CLK ${n("clk")} · mode ${d.cpol * 2 + +d.cpha} · ${d.bits}b`;
  if (d.type === "i2c") return `SCL ${n("scl")} · SDA ${n("sda")}`;
  if (d.type === "sigrok") return `${[].concat(Object.values(d.ids || {})).filter(Boolean).join(" → ")} · ${Object.entries(d.ch || {}).filter(([, v]) => validCh(v)).map(([k, v]) => `${k} ${UI.names[+v]}`).join(", ")}`;
  if (d.type === "can") return `${n("rx")} · ${d.bitrate / 1000} kbit/s`;
  if (d.type === "onewire") return `${n("data")}${d.overdrive ? " · overdrive" : ""}`;
  if (d.type === "ws2812") return `${n("data")} · ${d.order}`;
  if (d.type === "auto") {
    const found = [...new Set(Object.keys(S.annByRow).filter((r) => r.startsWith(d.name + " · ")).map((r) => r.slice(d.name.length + 3).split(" · ")[0].replace(/ (RX|TX|MOSI|MISO)$/, "")))];
    const chs = decChans(d).map((c) => UI.names[c]).join(", ") || "—";
    return `${chs} · ${found.length ? found.join(", ") : S.annByRow[d.name] ? "nothing found" : "detects on every capture"}`;
  }
  return "";
}
function renderDecoders() {
  const list = $("#decList");
  list.innerHTML = "";
  if (!UI.decoders.length) list.append(el("div", { class: "none" }, "No decoders — add UART, SPI, I²C, CAN, 1-Wire or WS2812."));
  for (const d of UI.decoders) {
    list.append(el("div", { class: "dec" + (d.enabled ? "" : " off"), onclick: () => openDecoder(d) },
      el("input", { type: "checkbox", checked: d.enabled, title: "enable",
        onclick: (e) => e.stopPropagation(),
        onchange: (e) => { d.enabled = e.target.checked; decodersChanged(); } }),
      el("span", { class: "tag", style: `background:${decColor(d)}` }, decLabel(d.type).toUpperCase()),
      el("b", {}, d.name),
      el("span", { class: "desc" }, decDesc(d))));
  }
}
function decodersChanged() {
  saveUI("decoders"); renderDecoders(); S.annFor = null; relayout(); loadAnnotations();
}

const DEC_FIELDS = {
  uart: [["ch.rx", "RX channel", "ch"], ["ch.tx", "TX channel", "ch"], ["baud", "Baud rate", "num", 115200],
    ["data_bits", "Data bits", ["5", "6", "7", "8", "9"], "8"], ["parity", "Parity", ["none", "even", "odd"], "none"],
    ["stop_bits", "Stop bits", ["1", "1.5", "2"], "1"], ["fmt", "Display", ["ascii", "hex", "dec", "bin"], "ascii"],
    ["invert", "Inverted (idle low)", "bool", false], ["msb_first", "MSB first", "bool", false]],
  spi: [["ch.clk", "CLK", "ch"], ["ch.mosi", "MOSI", "ch"], ["ch.miso", "MISO", "ch"], ["ch.cs", "CS", "ch"],
    ["cpol", "CPOL", ["0", "1"], "0"], ["cpha", "CPHA", ["0", "1"], "0"], ["bits", "Word size", "num", 8],
    ["order", "Bit order", ["msb", "lsb"], "msb"], ["cs_pol", "CS active", ["low", "high"], "low"],
    ["fmt", "Display", ["hex", "dec", "ascii", "bin"], "hex"]],
  i2c: [["ch.scl", "SCL", "ch"], ["ch.sda", "SDA", "ch"], ["fmt", "Display", ["hex", "dec", "ascii", "bin"], "hex"]],
  can: [["ch.rx", "CAN RX", "ch"], ["bitrate", "Bit rate", "num", 500000], ["sample_point", "Sample point (0–1)", "num", 0.75],
    ["fmt", "Display", ["hex", "dec", "ascii", "bin"], "hex"]],
  onewire: [["ch.data", "Data (DQ)", "ch"], ["threshold_us", "0/1 threshold µs", "num", 15],
    ["fmt", "Display", ["hex", "dec", "ascii", "bin"], "hex"], ["overdrive", "Overdrive speed", "bool", false]],
  ws2812: [["ch.data", "Data (DIN)", "ch"], ["order", "Colour order", ["GRB", "RGB", "BRG", "RBG", "GBR", "BGR", "GRBW", "RGBW"], "GRB"],
    ["t0h_max_us", "0-bit high max µs", "num", 0.6], ["t1h_min_us", "1-bit high min µs", "num", 0.6],
    ["reset_us", "Reset (low) µs", "num", 20]],
};
let editing = null;
function getPath(o, p) { return p.split(".").reduce((a, k) => (a == null ? a : a[k]), o); }
function setPath(o, p, v) { const ks = p.split("."); const last = ks.pop(); let a = o; for (const k of ks) a = a[k] ??= {}; a[last] = v; }
// protocol library: every installed decoder (/api/sigrok/decoders) — base protocols read the
// channels, upper-layer protocols stack on others (the lower layers are filled in), custom ones
// come from the decoders/ folder (docs/custom-decoders.md)
let SIGROK = null;
async function sigrokList(reload = false) {
  if (!SIGROK || reload) {
    try { SIGROK = reload ? await post("/api/sigrok/reload", {}) : await api("/api/sigrok/decoders"); }
    catch (e) { SIGROK = { available: false, decoders: [] }; }
    SIGROK.byId = Object.fromEntries((SIGROK.decoders || []).map((x) => [x.id, x]));
  }
  return SIGROK;
}
const LIB = { q: "", kind: "all" };
const libTitle = (x) => x.longname && x.longname.toLowerCase() !== x.name.toLowerCase() ? `${x.name} — ${x.longname}` : x.name;
const libOn = (B, x) => x.kind === "upper" && x.chain && x.chain.length > 1 ? ` (on ${x.chain.slice(0, -1).map((i) => B[i]?.name || i).join(" → ")})` : "";
function libMatch(x) {
  if (LIB.kind === "base" && x.kind !== "base") return false;
  if (LIB.kind === "upper" && x.kind !== "upper") return false;
  if (LIB.kind === "custom" && x.origin !== "custom") return false;
  const q = LIB.q.trim().toLowerCase();
  return !q || `${x.id} ${x.name} ${x.longname} ${x.desc} ${(x.tags || []).join(" ")}`.toLowerCase().includes(q);
}
async function buildSigrokFields(d, reload = false) {
  const box = $("#decFields");
  box.innerHTML = "<div class='muted full'>loading protocols…</div>";
  const L = await sigrokList(reload);
  box.innerHTML = "";
  if (!L.available) { box.append(el("div", { class: "muted full" }, "No protocol decoders found — install libsigrokdecode (e.g. with PulseView) or ATK-Logic, or add your own to the decoders/ folder.")); return; }
  const B = L.byId;
  let stack = [].concat(Object.values((d && d.ids) || {})).filter((i) => i && B[i]);
  if (!stack.length) stack = ["uart"];
  if (B[stack[0]].kind !== "base" && B[stack[0]].chain) stack = B[stack[0]].chain.slice(0, -1).concat(stack);
  const top = B[stack[stack.length - 1]];
  const keep = { ch: { ...((d && d.ch) || {}) }, options: { ...((d && d.options) || {}) }, bits: !!(d && d.bits) };
  const again = (st) => buildSigrokFields({ ids: Object.fromEntries(st.map((v, i) => [i, v])), ...keep });
  const grab = () => {                                         // current form values survive a rebuild
    for (const inp of $$("#decFields [data-path^='ch.']")) if (inp.value !== "") keep.ch[inp.dataset.path.slice(3)] = +inp.value;
    for (const inp of $$("#decFields [data-path^='options.']")) keep.options[inp.dataset.path.slice(8)] = inp.value;
    const b = $("#decFields [data-path='bits']"); if (b) keep.bits = b.checked;
  };

  // picker: search, kind filter, grouped list
  const all = L.decoders;
  const n = { all: all.length, base: all.filter((x) => x.kind === "base").length, upper: all.filter((x) => x.kind === "upper").length, custom: all.filter((x) => x.origin === "custom").length };
  const search = el("input", { type: "search", class: "libsearch", placeholder: `Search ${all.length} protocols — name, chip, bus…`, value: LIB.q });
  const seg = el("div", { class: "seg libseg" }, ...[["all", "All"], ["base", "Base"], ["upper", "Upper layer"], ["custom", "Custom"]].map(([k, t]) =>
    el("button", { type: "button", class: LIB.kind === k ? "on" : "", onclick: () => { LIB.kind = k; grab(); again(stack); } }, t, el("span", { class: "cnt" }, String(n[k])))));
  const list = el("select", { size: 9, class: "liblist" });
  const fill = () => {
    list.innerHTML = "";
    const groups = [["Base protocols", (x) => x.kind === "base" && x.origin !== "custom"], ["Upper-layer protocols", (x) => x.kind === "upper" && x.origin !== "custom"], ["Custom", (x) => x.origin === "custom"]];
    let hits = 0;
    for (const [label, f] of groups) {
      const xs = all.filter((x) => f(x) && libMatch(x));
      if (!xs.length) continue;
      hits += xs.length;
      list.append(el("optgroup", { label: `${label} (${xs.length})` }, ...xs.map((x) => el("option", { value: x.id, title: x.desc || "" }, libTitle(x) + libOn(B, x) + (x.needs ? " — needs a library" : "")))));
    }
    if (!hits) list.append(el("option", { disabled: true }, "no protocol matches"));
    list.value = top.id;
  };
  fill();
  search.oninput = () => { LIB.q = search.value; fill(); };
  list.onchange = () => { const x = B[list.value]; if (!x) return; grab(); again(x.chain || [x.id]); };
  box.append(el("div", { class: "full libpick" }, el("div", { class: "libbar" }, search, seg), list));

  // the chosen protocol and its stack (base → … → top)
  const info = el("div", { class: "full libinfo" });
  info.append(el("div", { class: "libhead" }, el("b", {}, libTitle(top)),
    el("span", { class: `libtag ${top.origin}` }, { custom: "custom", sigrok: "sigrok", "atk-logic": "ATK-Logic" }[top.origin] || top.origin),
    el("span", { class: "libtag" }, top.kind === "base" ? "base" : "upper layer")));
  if (top.desc) info.append(el("div", { class: "muted small" }, top.desc));
  if (top.needs) info.append(el("div", { class: "libwarn" }, `Needs ${top.needs} — not installed, this decoder will not run.`));
  const chain = el("div", { class: "libchain" });
  stack.forEach((id, k) => {
    if (k) chain.append(el("span", { class: "arrow" }, "→"));
    chain.append(el("input", { type: "hidden", "data-path": `ids.${k}`, "data-kind": "txt", value: id }));
    const need = k + 1 < stack.length ? B[stack[k + 1]].inputs : null;
    const alts = need ? all.filter((x) => x.outputs.some((o) => need.includes(o)) && (x.chain || x.kind === "base")) : [];
    if (alts.length > 1) {
      const s = el("select", { class: "layer", title: "lower layer" }, ...alts.map((x) => el("option", { value: x.id }, x.name)));
      s.value = id;
      s.onchange = () => { grab(); again((B[s.value].chain || [s.value]).concat(stack.slice(k + 1))); };
      chain.append(s);
    } else chain.append(el("span", { class: `layer${k === stack.length - 1 ? " top" : ""}` }, B[id].name));
  });
  const ups = all.filter((x) => x.inputs.some((i) => top.outputs.includes(i)));
  if (ups.length) {
    const s = el("select", { class: "layer add", title: "decode further on top" }, el("option", { value: "" }, "+ layer"), ...ups.map((x) => el("option", { value: x.id }, x.name)));
    s.onchange = () => { if (s.value) { grab(); again(stack.concat([s.value])); } };
    chain.append(s);
  }
  if (stack.length > 1 && B[stack[stack.length - 2]]) chain.append(el("button", { type: "button", class: "mini", title: "remove the top layer", onclick: () => { grab(); again(stack.slice(0, -1)); } }, "✕"));
  info.append(chain);
  box.append(info);
  $("#decName").placeholder = top.name;

  // channels of the base decoder, options of every layer
  const base = B[stack[0]];
  for (const [i, c] of [...base.channels, ...base.optional_channels].entries()) {
    const s = el("select", { "data-path": `ch.${c}`, "data-kind": "ch" }, el("option", { value: "" }, "—"), ...UI.names.map((nm, k) => el("option", { value: k }, nm)));
    s.value = validCh(keep.ch[c]) ? keep.ch[c] : "";
    box.append(el("label", { title: base.channel_desc?.[c] || "" }, c + (i < base.channels.length ? "" : " (optional)"), s));
  }
  for (const id of stack) {
    const dd = B[id], keys = Object.keys(dd.options);
    if (!keys.length) continue;
    if (stack.length > 1) box.append(el("div", { class: "full libsub" }, dd.name));
    for (const k of keys) {
      const def = dd.options[k], v = keep.options[k] != null ? keep.options[k] : def, vals = dd.option_values[k];
      const inp = vals ? el("select", { "data-path": `options.${k}`, "data-kind": "txt" }, ...vals.map((o) => el("option", { value: o }, String(o))))
                       : el("input", { "data-path": `options.${k}`, "data-kind": "txt", value: v ?? "" });
      inp.value = String(v ?? "");
      box.append(el("label", { title: dd.option_desc?.[k] || "" }, dd.option_desc?.[k] || k, inp));
    }
  }
  box.append(el("label", { class: "chk full" }, el("input", { type: "checkbox", "data-path": "bits", "data-kind": "bool", checked: keep.bits }), "show bit-level rows"));
  const reloadBtn = el("button", { type: "button", class: "mini", onclick: async () => { grab(); await buildSigrokFields({ ids: Object.fromEntries(stack.map((v, i) => [i, v])), ...keep }, true); toast(`${SIGROK.decoders.length} protocols loaded`, "ok"); } }, "Reload");
  box.append(el("div", { class: "full libfoot muted small" }, `Your own decoders: ${L.custom_dir || "decoders/"} — `, reloadBtn));
}
function buildDecFields(type, d) {
  const box = $("#decFields");
  box.innerHTML = "";
  if (type === "sigrok") { buildSigrokFields(d); return; }
  if (type === "auto") { buildAutoFields(d); return; }
  for (const [path, label, kind, def] of DEC_FIELDS[type]) {
    const cur = d ? getPath(d, path) : undefined;
    let input;
    if (kind === "ch") {
      input = el("select", { "data-path": path, "data-kind": "ch" }, el("option", { value: "" }, "—"),
        ...UI.names.map((n, i) => el("option", { value: i }, `${n}`)));
      input.value = cur ?? "";
    } else if (kind === "num") {
      input = el("input", { type: "number", step: "any", "data-path": path, "data-kind": "num", value: cur ?? def });
    } else if (kind === "bool") {
      const cb = el("input", { type: "checkbox", "data-path": path, "data-kind": "bool", checked: !!(cur ?? def) });
      box.append(el("label", { class: "chk" }, cb, label));
      continue;
    } else {
      input = el("select", { "data-path": path, "data-kind": "sel" }, ...kind.map((o) => el("option", { value: o }, o)));
      input.value = String(cur ?? def);
    }
    box.append(el("label", {}, label, input));
  }
}
function openDecoder(d) {
  editing = d || null;
  $("#decTitle").textContent = d ? `Edit ${d.name}` : "Add decoder";
  $("#decType").value = d ? d.type : "uart";
  $("#decType").disabled = !!d;
  $("#decName").value = d ? d.name : "";
  $("#decName").placeholder = decLabel(d ? d.type : "uart");
  $("#decDelete").style.display = d ? "" : "none";
  buildDecFields($("#decType").value, d);
  $("#dlgDecoder").showModal();
}
$("#decType").onchange = (e) => { buildDecFields(e.target.value, null); $("#decName").placeholder = decLabel(e.target.value); };
$("#decAdd").onclick = () => openDecoder(null);
$("#dlgDecoder").addEventListener("close", () => {
  const v = $("#dlgDecoder").returnValue;
  if (v === "delete" && editing) {
    UI.decoders = UI.decoders.filter((x) => x !== editing);
    decodersChanged();
  } else if (v === "save") {
    const type = $("#decType").value;
    const d = editing || { id: "d" + Date.now(), type, enabled: true, ch: {} };
    let name = $("#decName").value.trim() || $("#decName").placeholder || decLabel(type);
    const taken = new Set(UI.decoders.filter((x) => x !== d).map((x) => x.name));
    for (let i = 2; taken.has(name); i++) name = name.replace(/ \d+$/, "") + " " + i;
    d.name = name;
    if (type === "sigrok") { d.ids = {}; d.ch = {}; d.options = {}; }   // rebuilt from the form
    if (type === "auto") {
      d.ch = {}; d.channels = $$("#decFields input[data-chan]:checked").map((i) => +i.dataset.chan);
      if (!d.channels.length) { toast("Auto-detect: select at least one channel", "warn"); editing = null; return; }
    }
    for (const inp of $$("#decFields [data-path]")) {
      const k = inp.dataset.kind;
      let val = k === "bool" ? inp.checked : inp.value;
      if (k === "num") val = +val;
      else if (k === "ch") val = val === "" ? "" : +val;
      else if (k === "sel" && /^\d+(\.\d+)?$/.test(val)) val = +val;
      else if (k === "txt" && inp.dataset.path.startsWith("ids.") && !val) continue;
      setPath(d, inp.dataset.path, val);
    }
    if (!editing) UI.decoders.push(d);
    decodersChanged();
  }
  editing = null;
});

// ---------------------------------------------------------------------------
// protocol auto-detection (POST /api/captures/{id}/autodetect → atk.autodetect.detect)
// ---------------------------------------------------------------------------
async function detectApi(channels, buses = true) {
  if (!S.capId) throw new Error("no capture");
  const t0 = performance.now();
  const r = await post(`/api/captures/${S.capId}/autodetect`, { channels, buses });
  r.rtt = performance.now() - t0;
  return r;
}
const activeChans = () => S.cap ? [...Array(NCH).keys()].filter((c) => S.cap.edges[c] > 0) : [];
function uniqueDecName(name, except = null) {
  const taken = new Set(UI.decoders.filter((x) => x !== except).map((x) => x.name));
  for (let i = 2; taken.has(name); i++) name = name.replace(/ \d+$/, "") + " " + i;
  return name;
}
// add detected decoder configs (an equal existing one is just enabled); returns the number added
function addDetected(cands, replace = null) {
  let added = 0, same = 0;
  if (replace) UI.decoders = UI.decoders.filter((x) => x !== replace);
  for (const c of cands) {
    if (!c.decoder) continue;
    const dec = JSON.parse(JSON.stringify(c.decoder));
    const eq = UI.decoders.find((x) => x.type === dec.type && JSON.stringify(x.ch) === JSON.stringify(dec.ch)
      && JSON.stringify(x.ids || null) === JSON.stringify(dec.ids || null));
    if (eq) { eq.enabled = true; same++; continue; }
    UI.decoders.push({ id: "d" + Date.now().toString(36) + added, enabled: true, ...dec,
      name: uniqueDecName(dec.name || decLabel(dec.type)) });
    added++;
  }
  decodersChanged();
  toast(added ? `${added} decoder${added > 1 ? "s" : ""} added${same ? `, ${same} already there` : ""}` : same ? "already in the decoder list — enabled" : "nothing to add", added || same ? "ok" : "warn");
  return added;
}
// channel multi-select: checkbox chips CH01 … CH16 in the channel colours
function chanChips(selected, onchange) {
  const box = el("div", { class: "chips" });
  for (let c = 0; c < NCH; c++) {
    const n = S.cap ? S.cap.edges[c] : null;
    box.append(el("label", { class: "chip" + (n ? " act" : ""), title: `${UI.names[c]}${n != null ? ` — ${n} edges` : ""}`, style: `--chc:${UI.colors[c]}` },
      el("input", { type: "checkbox", "data-chan": c, checked: selected.has(c), onchange }),
      el("i"), chTag(c)));
  }
  return box;
}
const chipValues = (box) => $$("input[data-chan]:checked", box).map((i) => +i.dataset.chan);
function roleChips(cand) {
  return el("span", { class: "roles" }, ...Object.entries(cand.channels || {}).map(([role, c]) =>
    el("span", { class: "role", style: `--chc:${UI.colors[+c]}`, title: UI.names[+c] }, el("i"), el("small", {}, role), chTag(c))));
}
function confBar(v) {
  const p = Math.round((v || 0) * 100);
  return el("span", { class: "conf " + (v >= 0.9 ? "hi" : v >= 0.7 ? "mid" : "lo"), title: `confidence ${p} %` },
    el("span", { class: "bar" }, el("i", { style: `width:${p}%` })), `${p} %`);
}
function candRow(c, onAdd) {
  return el("div", { class: "detrow" },
    el("div", { class: "proto" }, el("span", { class: "tag", style: `background:${DEC_COLORS[c.decoder?.type] || "var(--faint)"}` }, (c.protocol || "?").toUpperCase()),
      el("b", {}, c.label || c.protocol)),
    roleChips(c),
    confBar(c.confidence),
    el("div", { class: "ev" }, c.evidence ? el("div", {}, c.evidence) : null,
      c.preview ? el("code", { class: "pv" }, c.preview) : null),
    onAdd ? (c.decoder ? el("button", { type: "button", class: "mini", onclick: (e) => { onAdd([c]); e.target.textContent = "added"; e.target.disabled = true; } }, "Add decoder")
                       : el("span", { class: "muted small", title: "no decoder for this result" }, "label only")) : null);
}

// --- "Detect protocols…" dialog ---
let DET = null;                                   // last result shown in the dialog
function openDetect(chans) {
  if (!S.cap) return toast("no capture — capture or open one first", "warn");
  let sel = chans || activeChans().filter((c) => !UI.hidden[c]);
  if (!sel.length) sel = activeChans();
  $("#detChips").replaceWith(Object.assign(chanChips(new Set(sel), () => {}), { id: "detChips" }));
  $("#detCap").textContent = `capture #${S.cap.seq} · ${fmtSec(S.cap.dur, 0)} at ${fmtRate(S.cap.rate || S.rate)}`;
  $("#detOut").innerHTML = ""; $("#detMs").textContent = ""; $("#detAddAll").disabled = true; DET = null;
  $("#dlgDetect").showModal();
  runDetect();
}
async function runDetect() {
  const chans = chipValues($("#detChips"));
  const out = $("#detOut");
  if (!chans.length) { out.innerHTML = ""; out.append(el("div", { class: "detnote" }, "Select the channels to look at.")); return; }
  out.innerHTML = ""; out.append(el("div", { class: "detnote busy" }, `detecting on ${chans.map(chTag).join(", ")}…`));
  $("#detRun").disabled = true;
  try {
    const r = DET = await detectApi(chans, $("#detBuses").checked);
    renderDetect(r);
  } catch (e) { out.innerHTML = ""; out.append(el("div", { class: "detnote err" }, "detection failed: " + e.message)); }
  finally { $("#detRun").disabled = false; }
}
function renderDetect(r) {
  const out = $("#detOut"); out.innerHTML = "";
  const best = r.best || [];
  $("#detMs").textContent = `${(r.analysed || []).length} channel${(r.analysed || []).length === 1 ? "" : "s"} analysed in ${Math.round(r.ms)} ms`;
  $("#detAddAll").disabled = !best.some((c) => c.decoder);
  const add = (cs) => addDetected(cs);
  if (best.length) {
    out.append(el("div", { class: "dethead" }, el("span", {}, "protocol"), el("span", {}, "channels"), el("span", {}, "confidence"), el("span", {}, "evidence / preview"), el("span")));
    for (const c of best) out.append(candRow(c, add));
  } else out.append(el("div", { class: "detnote" }, `No protocol recognised on ${(r.analysed || []).map(chTag).join(", ") || "the selected channels"}.`));
  const key = (c) => c.protocol + JSON.stringify(c.channels);
  const used = new Set(best.map(key));
  const alts = Object.entries(r.channels || {}).map(([ch, cs]) => [+ch, cs.filter((c) => !used.has(key(c)))]).filter(([, cs]) => cs.length);
  const buses = (r.buses || []).filter((c) => !used.has(key(c)));
  if (alts.length || buses.length) {
    out.append(el("div", { class: "detsub" }, "Alternatives"));
    for (const [ch, cs] of alts) out.append(el("details", { class: "detalt" },
      el("summary", {}, el("span", { class: "role", style: `--chc:${UI.colors[ch]}` }, el("i"), chTag(ch)),
        ` ${cs.length} more: `, el("span", { class: "muted" }, cs.slice(0, 3).map((c) => `${c.label} (${Math.round(c.confidence * 100)} %)`).join(" · "))),
      ...cs.map((c) => candRow(c, add))));
    if (buses.length) out.append(el("details", { class: "detalt" },
      el("summary", {}, `Other bus candidates (${buses.length}): `, el("span", { class: "muted" }, buses.slice(0, 3).map((c) => c.label).join(" · "))),
      ...buses.map((c) => candRow(c, add))));
  }
  const claimed = new Set(best.flatMap((c) => Object.values(c.channels || {}).map(Number)));
  const idle = (r.idle || []).filter((c) => !claimed.has(+c));       // e.g. a quiet SPI CS line is not "idle"
  if (idle.length) out.append(el("div", { class: "detidle" }, "Idle / too little activity: ",
    ...idle.map((c) => el("span", { class: "role", style: `--chc:${UI.colors[c]}` }, el("i"), chTag(c)))));
}
$("#decDetect").onclick = () => openDetect(null);
$("#detRun").onclick = () => runDetect();
$("#detAddAll").onclick = () => { if (DET) addDetected(DET.best || []); $("#detAddAll").disabled = true; };
for (const b of $$("[data-detsel]")) b.onclick = () => {
  const want = b.dataset.detsel === "active" ? new Set(activeChans()) : b.dataset.detsel === "visible" ? new Set([...Array(NCH).keys()].filter((c) => !UI.hidden[c])) : new Set();
  for (const i of $$("#detChips input[data-chan]")) i.checked = want.has(+i.dataset.chan);
};

// --- decoder type "Auto-detect": channel chips + what it currently finds ---
let autoTimer = null, autoFound = null;
function buildAutoFields(d) {
  const box = $("#decFields");
  box.innerHTML = "";
  const sel = new Set(d ? decChans(d) : activeChans().filter((c) => !UI.hidden[c]).slice(0, 1));
  box.append(el("div", { class: "full" }, el("div", { class: "fieldlbl" }, "Channels — one pin finds UART, CAN, 1-Wire …; several also find buses (I²C, SPI, SWD …)"),
    chanChips(sel, () => { clearTimeout(autoTimer); autoTimer = setTimeout(autoPreview, 250); })));
  box.append(el("label", { class: "chk full" }, el("input", { type: "checkbox", "data-path": "buses", "data-kind": "bool", checked: !d || d.buses !== false, onchange: () => autoPreview() }), "Look for buses across the channels"));
  box.append(el("div", { class: "full autobox" }, el("div", { class: "fieldlbl" }, el("span", { id: "autoHead" }, "Detected"),
    el("button", { type: "button", class: "mini", id: "autoFix", disabled: true, title: "replace this Auto-detect decoder with the decoder(s) found — fixed settings, no detection per capture",
      onclick: () => {
        const cands = (autoFound?.best || []).filter((c) => c.decoder);
        if (!cands.length) return;
        addDetected(cands, editing);
        $("#dlgDecoder").close("fixed");
      } }, "Make fixed decoder(s)")),
  el("div", { id: "autoOut" })));
  autoPreview();
}
async function autoPreview() {
  const out = $("#autoOut"); if (!out) return;
  const chans = chipValues($("#decFields .chips"));
  autoFound = null; $("#autoFix").disabled = true;
  out.innerHTML = "";
  if (!S.capId) { out.append(el("div", { class: "detnote" }, "No capture — the decoder detects on every capture once there is one.")); return; }
  if (!chans.length) { out.append(el("div", { class: "detnote" }, "Select at least one channel.")); return; }
  out.append(el("div", { class: "detnote busy" }, `detecting on capture #${S.cap.seq}…`));
  try {
    const r = await detectApi(chans, $("#decFields [data-path=buses]")?.checked !== false);
    if (JSON.stringify(chipValues($("#decFields .chips"))) !== JSON.stringify(chans)) return;   // changed meanwhile
    autoFound = r; out.innerHTML = "";
    $("#autoHead").textContent = `Detected on capture #${S.cap.seq} (${Math.round(r.ms)} ms)`;
    for (const c of r.best || []) out.append(candRow(c, null));
    if (!(r.best || []).length) out.append(el("div", { class: "detnote" }, `No protocol found on ${chans.map(chTag).join(", ")} in this capture.`));
    $("#autoFix").disabled = !(r.best || []).some((c) => c.decoder);
  } catch (e) { out.innerHTML = ""; out.append(el("div", { class: "detnote err" }, e.message)); }
}

// --- right-click menu on a channel (waveform gutter or channel list) ---
function channelMenu(e, c) {
  e.preventDefault(); e.stopPropagation();
  const m = $("#ctxMenu"); m.innerHTML = "";
  const item = (text, fn, title) => el("button", { type: "button", title, onclick: () => { hideCtx(); fn(); } }, text);
  m.append(el("div", { class: "menu-h" }, `${UI.names[c]}${UI.names[c] !== chTag(c) ? " · " + chTag(c) : ""}`),
    item(`Detect protocol on ${chTag(c)}…`, () => openDetect([c]), "find the protocol and its settings on this pin"),
    item(`Add Auto-detect decoder on ${chTag(c)}`, () => {
      UI.decoders.push({ id: "d" + Date.now().toString(36), type: "auto", name: uniqueDecName("Auto"), enabled: true, ch: {}, channels: [c], buses: true });
      decodersChanged();
    }, "a decoder that detects the protocol on every capture"),
    item(`Hide ${chTag(c)}`, () => { UI.hidden[c] = true; hiddenChanged(); }));
  m.hidden = false;
  m.style.left = Math.min(e.clientX, innerWidth - m.offsetWidth - 8) + "px";
  m.style.top = Math.min(e.clientY, innerHeight - m.offsetHeight - 8) + "px";
}
function hideCtx() { $("#ctxMenu").hidden = true; }
addEventListener("click", (e) => { if (!$("#ctxMenu").contains(e.target)) hideCtx(); });
addEventListener("keydown", (e) => { if (e.key === "Escape") hideCtx(); });
addEventListener("blur", hideCtx);
$("#chanList").addEventListener("contextmenu", (e) => {
  const row = e.target.closest(".ch"); if (!row) return;
  channelMenu(e, [...row.parentElement.children].indexOf(row));
});

// ---------------------------------------------------------------------------
// captures list
// ---------------------------------------------------------------------------
function renderCaps() {
  const list = $("#capList");
  list.innerHTML = "";
  $("#capCount").textContent = S.caps.length ? `(${S.caps.length})` : "";
  const items = S.caps.slice(-400).reverse();
  for (const c of items) {
    const act = c.edges.map((e, i) => e ? `<i style="background:${UI.colors[i]}"></i>` : `<i${c.l0[i] ? ' style="opacity:.9"' : ""}></i>`).join("");
    const tot = c.edges.reduce((a, b) => a + b, 0);
    const item = el("div", { class: "cap" + (c.id === S.capId ? " sel" : ""), "data-id": c.id,
      onclick: () => { $("#follow").checked = false; selectCapture(c.id); } },
      el("span", { class: "id" }, `#${c.seq}`),
      el("span", { class: "tm" }, fmtWall(c.t)),
      el("span", { class: "gap" }, c.gap_ms != null ? `+${c.gap_ms.toFixed(0)} ms` : (c.session ? "rec" : "")));
    const strip = el("div", { class: "strip" }); strip.innerHTML = act; item.append(strip);
    item.append(el("div", { class: "prev" }, S.previews[c.id] ?? (tot ? `${tot} edges` : "no activity")));
    list.append(item);
  }
}
function markSelected() {
  for (const it of $$("#capList .cap")) it.classList.toggle("sel", +it.dataset.id === S.capId);
}
function onNewCapture(m) {
  S.caps.push(m.cap);
  if (S.runDetectPending) { S.runDetectPending = false; detectFirstOfRun(m.cap); }
  if (m.dropped?.length) {
    const d = new Set(m.dropped);
    S.caps = S.caps.filter((c) => !d.has(c.id));
    for (const id of m.dropped) { delete S.ov[id]; delete S.previews[id]; }
  }
  renderStats(m.stats);
  if ($("#conLive").checked) consoleFromCapture(m.cap);
  if ($("#follow").checked || !S.capId) selectCapture(m.cap.id, true);
  renderCaps();
}
$("#capClear").onclick = () => api("/api/captures", { method: "DELETE" });
$("#follow").onchange = (e) => { if (e.target.checked && S.caps.length) selectCapture(S.caps[S.caps.length - 1].id, true); };

function selectCapture(id, keepView = true) {
  const meta = S.caps.find((c) => c.id === id);
  if (!meta) return;
  const first = !S.cap;
  S.capId = id; S.cap = meta; S.n = meta.n; S.cache = null;
  if (meta.rate) S.rate = meta.rate;
  S.ann = []; S.annByRow = {}; S.annFor = null;
  if (first || !keepView) { S.V = { start: 0, end: S.n }; }
  S.V.end = Math.min(S.V.end, S.n);
  $("#empty").style.display = "none";
  const tot = meta.edges.reduce((a, b) => a + b, 0);
  $("#vbTitle").innerHTML = `#${meta.seq} <span class="muted">· ${fmtWall(meta.t)} · ${fmtSec(meta.dur, 0)} · ${tot} edges` +
    (meta.gap_ms != null ? ` · gap ${meta.gap_ms.toFixed(0)} ms` : "") + (meta.session ? ` · ${meta.session}` : "") + (meta.truncated ? ` · <span style="color:var(--err)" title="RLE: device memory filled up">truncated</span>` : "") + "</span>";
  renderChannels(); markSelected(); loadOverview(); loadAnnotations(); requestDraw();
}
function showEmpty() { $("#empty").style.display = ""; $("#vbTitle").textContent = "No capture"; requestDraw(); drawOverview(); }

// ---------------------------------------------------------------------------
// annotations
// ---------------------------------------------------------------------------
// The protocol library decoders run in Python at ~650 k edges/s: on a busy capture they decode the
// part around the view first (the window follows when you pan or zoom out); ours decode it all.
const LIB_WINDOW_EDGES = 300000;
function annWindow(decs) {
  const lib = decs.filter((d) => d.type === "sigrok");
  if (!lib.length || !S.cap) return null;
  const chans = new Set(lib.flatMap((d) => Object.values(d.ch || {}).filter(validCh).map(Number)));
  const busy = [...chans].reduce((n, c) => n + (S.cap.edges[c] || 0), 0);
  if (busy <= LIB_WINDOW_EDGES) return null;
  const span = S.V.end - S.V.start;
  let a = Math.max(0, Math.floor(S.V.start - span)), b = Math.min(S.n, Math.ceil(S.V.end + span));
  const most = Math.floor(LIB_WINDOW_EDGES * 4 * S.n / busy);          // samples holding ~1.2 M edges
  if (b - a > most) {                                                 // wide view: the middle part
    const c = (S.V.start + S.V.end) / 2;
    a = Math.max(0, Math.floor(c - most / 2)); b = Math.min(S.n, a + most); a = Math.max(0, b - most);
  }
  return a <= 0 && b >= S.n ? null : [a, b];
}
let annTimer = null;
function decBusyNote(win) {
  if (!win) return "";
  const part = win[1] - win[0] < S.V.end - S.V.start;
  return part ? `library decoders: middle ${fmtSec((win[1] - win[0]) / S.rate, 0)} of the view — zoom in for more`
              : `library decoders: ${fmtSec((win[1] - win[0]) / S.rate, 0)} around the view`;
}
function annFollowView() {                     // called on every view change
  if (!S.annWin) return;
  if (!$("#decBusy").textContent.startsWith("decoding")) setDecBusy(decBusyNote(S.annWin));
  const w = S.annWin, inside = S.V.start >= w[0] && S.V.end <= w[1];
  const wider = S.V.end - S.V.start > w[1] - w[0];               // zoomed out past it: re-centre
  if (inside || (wider && Math.abs((S.V.start + S.V.end) / 2 - (w[0] + w[1]) / 2) < (w[1] - w[0]) / 4)) return;
  clearTimeout(annTimer);
  annTimer = setTimeout(() => { S.annFor = null; loadAnnotations(); }, 300);
}
function setDecBusy(text) { const b = $("#decBusy"); b.hidden = !text; b.textContent = text || ""; }
async function loadAnnotations() {
  if (!S.cap) return;
  const decs = serverDecoders();
  const win = annWindow(decs);
  const id = S.capId, key = id + JSON.stringify(serverDecoders()) + JSON.stringify(win);
  if (S.annFor === key) return;
  if (!decs.length) { S.ann = []; S.annByRow = {}; S.annFor = key; S.annWin = null; setDecBusy(""); renderAnnTable(); requestDraw(); return; }
  S.annReq = key;
  setDecBusy("decoding…");
  try {
    const r = await post(`/api/captures/${id}/decode`, { decoders: decs, ...(win ? { window: win } : {}) });
    if (S.capId !== id || S.annReq !== key) return;         // a newer request is on its way
    S.ann = r.ann; S.annFor = key; S.annWin = win;
    setDecBusy(decBusyNote(win));
    S.annByRow = {};
    for (const a of r.ann) (S.annByRow[a.row] ??= []).push(a);
    if (decs.some((x) => x.type === "sigrok" || x.type === "auto")) relayout();   // their rows are known only now
    if (decs.some((x) => x.type === "auto")) renderDecoders();                     // shows what was found
    S.previews[id] = previewText(r.ann);
    renderAnnTable(); runSearch(false); requestDraw();
    const it = $(`#capList .cap[data-id="${id}"] .prev`); if (it) it.textContent = S.previews[id];
  } catch (e) { if (S.annReq === key) { setDecBusy(""); toast("decode failed: " + e.message, "error"); } }
}
function previewText(ann) {
  const t = ann.filter((a) => a.kind !== "ctrl").slice(0, 60).map((a) => a.text.length === 1 ? a.text : a.text === "\\n" ? "⏎" : a.text === "\\r" ? "" : ` ${a.text} `).join("");
  return t.trim() || (ann.length ? `${ann.length} annotations` : "no decoded data");
}
function renderAnnTable() {
  const box = $("#annTable");
  const f = $("#annFilter").value.trim().toLowerCase();
  const rows = f ? S.ann.filter((a) => a.text.toLowerCase().includes(f) || a.row.toLowerCase().includes(f)) : S.ann;
  $("#annCount").textContent = S.ann.length ? `${rows.length}/${S.ann.length}` : "";
  box.innerHTML = "";
  box.append(el("div", { class: "r h" }, el("span", {}, "time"), el("span", {}, "decoder"), el("span", {}, "data"), el("span", {}, "value")));
  const frag = document.createDocumentFragment();
  for (const a of rows.slice(0, 3000)) {
    frag.append(el("div", { class: "r" + (a.kind === "err" ? " err" : ""), onclick: () => zoomTo(a.s, a.e, 24) },
      el("span", {}, fmtSec(a.s / S.rate, 3)), el("span", {}, a.row),
      el("span", {}, a.text + (a.err ? `  (${a.err})` : "")),
      el("span", {}, a.val != null ? "0x" + a.val.toString(16).toUpperCase().padStart(2, "0") : "")));
  }
  box.append(frag);
}
$("#annFilter").oninput = renderAnnTable;

// search over decoded rows (joined text)
function runSearch(jump = true) {
  const q = $("#search").value;
  S.search = { q, hits: [], idx: -1 };
  if ($("#searchMode").value === "wave") { runWaveSearch(q, jump); return; }
  if (q) {
    for (const [row, list] of Object.entries(S.annByRow)) {
      const toks = list.map((a) => a.text === "\\n" ? "\n" : a.text === "\\r" ? "\r" : a.text === "\\t" ? "\t" : a.text.length === 1 ? a.text : a.text + " ");
      const starts = []; let str = "";
      for (const t of toks) { starts.push(str.length); str += t; }
      const lower = str.toLowerCase(), ql = q.toLowerCase();
      for (let i = lower.indexOf(ql); i >= 0; i = lower.indexOf(ql, i + 1)) {
        let a = bsearch(starts, i); let b = bsearch(starts, i + ql.length - 1);
        S.search.hits.push({ row, s: list[a].s, e: list[b].e });
      }
    }
    S.search.hits.sort((x, y) => x.s - y.s);
  }
  $("#searchInfo").textContent = q ? `${S.search.hits.length ? 1 : 0}/${S.search.hits.length}` : "";
  if (jump && S.search.hits.length) searchStep(0, true);
  requestDraw();
}
// waveform search, e.g. "CH02=F CH01=1" (R F C edges, 1 0 levels); between the cursors if both are set
function parseWaveQuery(q) {
  const cond = {};
  for (const t of q.trim().split(/[\s,&]+/).filter(Boolean)) {
    const m = t.match(/^(.+?)[=:]([RFC10])$/i);
    if (!m) return null;
    let c = UI.names.findIndex((n) => n.toLowerCase() === m[1].toLowerCase());
    if (c < 0) { const k = m[1].match(/^(?:ch)?0*(\d+)$/i); c = k ? +k[1] - 1 : -1; }
    if (c < 0 || c >= NCH) return null;
    cond[c] = m[2].toUpperCase();
  }
  return Object.keys(cond).length ? cond : null;
}
let waveSearchNo = 0;
async function runWaveSearch(q, jump) {
  const no = ++waveSearchNo, id = S.capId, cond = parseWaveQuery(q);
  $("#search").classList.toggle("bad", !!q.trim() && !cond);
  $("#searchInfo").textContent = "";
  if (!cond || !S.cap) { requestDraw(); return; }
  const { a, b } = S.cursors, rng = a != null && b != null ? [Math.min(a, b), Math.max(a, b) + 1] : [0, S.n];
  try {
    const r = await api(`/api/captures/${id}/find?cond=${encodeURIComponent(JSON.stringify(cond))}&start=${Math.floor(rng[0])}&end=${Math.ceil(rng[1])}`);
    if (no !== waveSearchNo || id !== S.capId) return;
    S.search = { q, hits: r.hits.map((s) => ({ wave: true, s, e: s })), idx: -1, total: r.total };
    $("#searchInfo").textContent = `0/${r.total}`;
    if (jump && r.hits.length) searchStep(0, true);
    requestDraw();
  } catch (e) { toast(e.message, "error"); }
}
function bsearch(arr, v) { let lo = 0, hi = arr.length - 1; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (arr[m] <= v) lo = m; else hi = m - 1; } return lo; }
function searchStep(d, abs = false) {
  const h = S.search.hits; if (!h.length) return;
  S.search.idx = abs ? d : (S.search.idx + d + h.length) % h.length;
  const x = h[S.search.idx];
  $("#searchInfo").textContent = `${S.search.idx + 1}/${S.search.total > h.length ? `${h.length} of ${S.search.total}` : h.length}`;
  if (x.wave) { const w = S.V.end - S.V.start; setView(x.s - w / 2, x.s + w / 2); requestDraw(); } else zoomTo(x.s, x.e, 3);
}
$("#search").addEventListener("input", () => runSearch(true));
$("#searchMode").onchange = () => {
  $("#search").placeholder = $("#searchMode").value === "wave" ? "e.g. CH02=F CH01=1 (R F C 1 0)" : "Search decoded data…";
  $("#search").classList.remove("bad"); waveSearchNo++; runSearch(true);
};
$("#search").addEventListener("keydown", (e) => { if (e.key === "Enter") searchStep(e.shiftKey ? -1 : 1); if (e.key === "Escape") e.target.blur(); });
$("#searchNext").onclick = () => searchStep(1);
$("#searchPrev").onclick = () => searchStep(-1);

// ---------------------------------------------------------------------------
// console (live decoded stream across captures)
// ---------------------------------------------------------------------------
const CON = { lines: 0, open: {}, lastEnd: null };
async function consoleFromCapture(meta) {
  const decs = serverDecoders();
  if (!decs.length) return;
  try {
    const r = await post(`/api/captures/${meta.id}/decode`, { decoders: decs });
    S.previews[meta.id] = previewText(r.ann);
    consoleAppend(meta, r.ann);
    const it = $(`#capList .cap[data-id="${meta.id}"] .prev`); if (it) it.textContent = S.previews[meta.id];
  } catch (e) { /* capture may have been dropped */ }
}
function conNode(cls, text) { return el("span", { class: cls }, text); }
function consoleAppend(meta, ann) {
  const pre = $("#console");
  const atBottom = pre.parentElement.scrollTop + pre.parentElement.clientHeight >= pre.parentElement.scrollHeight - 30;
  const hex = $("#conFmt").value === "hex", ts = $("#conTs").checked;
  const uartRows = new Set(enabledDecoders().filter((d) => d.type === "uart").flatMap((d) => decoderRows(d).map((r) => r.row)));
  for (const d of enabledDecoders()) if (d.type === "auto")          // auto-detected UARTs: "<name> · UART … RX"
    for (const a of ann) if (a.row.startsWith(d.name + " · UART") && / (RX|TX)$/.test(a.row)) uartRows.add(a.row);
  const multi = new Set(ann.map((a) => a.row)).size > 1 || Object.keys(CON.open).length > 1;
  const frag = document.createDocumentFragment();
  const gapped = meta.gap_ms != null && meta.gap_ms > 0;
  if ($("#conSep").checked) frag.append(conNode("sep", `── #${meta.seq} · ${fmtWall(meta.t)}${gapped ? ` · gap ${meta.gap_ms.toFixed(0)} ms` : ""} ──`));
  if (gapped) for (const row in CON.open) if (CON.open[row].text) CON.open[row].text += " ⋯ ";
  const flush = (row) => {
    const o = CON.open[row]; if (!o || !o.text) { delete CON.open[row]; return; }
    const line = el("span", {});
    if (ts) line.append(conNode("ts", fmtWall(o.t) + "  "));
    if (multi) line.append(conNode("rw", row + " › "));
    line.append(o.text, "\n");
    frag.append(line); CON.lines++;
    delete CON.open[row];
  };
  for (const a of ann) {
    const t = meta.t + a.s / (meta.rate || S.rate);
    const o = (CON.open[a.row] ??= { t, text: "", last: a.e });
    if (!o.text) o.t = t;
    if (uartRows.has(a.row)) {
      if (a.val === 10) { flush(a.row); continue; }
      if (a.val === 13) continue;
      o.text += hex ? (a.val != null ? a.val.toString(16).toUpperCase().padStart(2, "0") + " " : a.text + " ")
        : a.text.length === 1 ? a.text : a.text === "\\t" ? "\t" : `⟨${a.text}⟩`;
      if (o.text.length > 400) flush(a.row);
    } else {
      if (o.text && a.s - o.last > S.rate * 1e-4) { flush(a.row); CON.open[a.row] = { t, text: "", last: a.e }; }
      CON.open[a.row].text += a.text + " ";
      CON.open[a.row].last = a.e;
      if (a.text === "P") flush(a.row);
    }
  }
  for (const row in CON.open) if (!uartRows.has(row)) flush(row);
  pre.append(frag);
  while (CON.lines > 5000 && pre.firstChild) { pre.firstChild.remove(); CON.lines--; }
  if (atBottom) pre.parentElement.scrollTop = pre.parentElement.scrollHeight;
}
$("#conClear").onclick = () => { $("#console").innerHTML = ""; CON.lines = 0; CON.open = {}; };
$("#conReplay").onclick = async () => {
  if (!serverDecoders().length) return toast("add a decoder first", "warn");
  $("#conClear").onclick();
  for (const c of S.caps.slice()) await consoleFromCapture(c);
  toast(`decoded ${S.caps.length} captures into the console`, "ok");
};

// ---------------------------------------------------------------------------
// log
// ---------------------------------------------------------------------------
let logErrors = 0;
function addLog(m) {
  const box = $("#log");
  box.append(el("div", { class: m.level }, el("span", { class: "t" }, fmtWall(m.t)), m.text));
  while (box.childElementCount > 500) box.firstChild.remove();
  box.parentElement.scrollTop = box.parentElement.scrollHeight;
  if (m.level === "error" && !$('.tab[data-tab="log"]').classList.contains("active")) {
    logErrors++; $("#logBadge").textContent = logErrors;
  }
}
$("#logClear").onclick = () => { $("#log").innerHTML = ""; };

// tabs
for (const t of $$(".tab")) t.onclick = () => {
  $$(".tab").forEach((x) => x.classList.toggle("active", x === t));
  $$(".tabpane").forEach((p) => p.classList.toggle("active", p.id === "pane-" + t.dataset.tab));
  $$(".tab-tools").forEach((x) => x.hidden = x.dataset.for !== t.dataset.tab);
  if (t.dataset.tab === "log") { logErrors = 0; $("#logBadge").textContent = ""; }
};

// ---------------------------------------------------------------------------
// waveform view
// ---------------------------------------------------------------------------
const cv = $("#wave"), ctx = cv.getContext("2d");
const wrap = $("#waveWrap");
const RULER = 28, GUT = 132, ANN_H = 22;
let rows = [], W = 0, H = 0, dpr = 1;
const plotW = () => Math.max(10, W - GUT - 8);
const spp = () => (S.V.end - S.V.start) / plotW();
const xOf = (s) => GUT + (s - S.V.start) / spp();
const sOf = (x) => S.V.start + (x - GUT) * spp();

function relayout() {
  rows = [];
  let y = RULER + 4;
  const rh = +UI.rowH;
  const drs = enabledDecoders().flatMap(decoderRows);
  const placed = new Set();
  for (let c = 0; c < NCH; c++) {
    if (UI.hidden[c]) continue;
    rows.push({ kind: "ch", ch: c, y, h: rh }); y += rh;
    for (const dr of drs) if (dr.anchor === c) { rows.push({ kind: "ann", ...dr, y, h: ANN_H }); y += ANN_H + 2; placed.add(dr); }
  }
  for (const dr of drs) if (!placed.has(dr)) { rows.push({ kind: "ann", ...dr, y, h: ANN_H }); y += ANN_H + 2; }
  resize(y + 10);
}
function resize(contentH) {
  dpr = window.devicePixelRatio || 1;
  W = wrap.clientWidth;
  H = Math.max(wrap.clientHeight - 2, contentH ?? H);
  cv.style.height = H + "px";
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  requestDraw();
}
new ResizeObserver(() => relayout()).observe(wrap);

let drawPending = false;
function requestDraw() { if (!drawPending) { drawPending = true; requestAnimationFrame(() => { drawPending = false; draw(); drawOverview(); }); } }

function niceStep(minSamples) {
  const p = Math.pow(10, Math.floor(Math.log10(minSamples)));
  for (const m of [1, 2, 5, 10]) if (m * p >= minSamples) return m * p;
  return 10 * p;
}

function draw() {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = TH["wave-bg"]; ctx.fillRect(0, 0, W, H);
  if (!S.cap) return;
  ensureWave();
  const x0 = GUT, x1 = W - 8, sp = spp();

  // grid + ruler
  const step = niceStep(sp * 90);
  ctx.fillStyle = TH.panel; ctx.fillRect(0, 0, W, RULER);
  ctx.strokeStyle = TH.border; ctx.beginPath(); ctx.moveTo(0, RULER + .5); ctx.lineTo(W, RULER + .5); ctx.stroke();
  ctx.font = `11px ${getComputedStyle(document.body).getPropertyValue("--mono")}`;
  ctx.textBaseline = "middle";
  for (let s = Math.ceil(S.V.start / step) * step; s <= S.V.end; s += step) {
    const x = Math.round(xOf(s)) + .5;
    if (UI.grid) { ctx.strokeStyle = TH.grid2; ctx.beginPath(); ctx.moveTo(x, RULER); ctx.lineTo(x, H); ctx.stroke(); }
    ctx.strokeStyle = TH.faint; ctx.beginPath(); ctx.moveTo(x, RULER - 7); ctx.lineTo(x, RULER); ctx.stroke();
    ctx.fillStyle = TH.muted; ctx.textAlign = "left";
    ctx.fillText(fmtSec(s / S.rate, step / S.rate < 1e-6 ? 3 : step / S.rate < 1e-3 ? 2 : 1), x + 4, RULER / 2);
    if (UI.grid) {
      ctx.strokeStyle = TH.grid;
      for (let k = 1; k < 5; k++) { const xx = Math.round(xOf(s + step * k / 5)) + .5; if (xx > x1) break; ctx.beginPath(); ctx.moveTo(xx, RULER); ctx.lineTo(xx, H); ctx.stroke(); }
    }
  }

  // A/B shaded region
  const { a, b } = S.cursors;
  if (a != null && b != null) {
    ctx.fillStyle = TH.dark ? "rgba(167,139,250,.07)" : "rgba(124,92,230,.07)";
    const xa = xOf(Math.min(a, b)), xb = xOf(Math.max(a, b));
    ctx.fillRect(Math.max(x0, xa), RULER, Math.min(x1, xb) - Math.max(x0, xa), H - RULER);
  }

  // rows
  ctx.save();
  ctx.beginPath(); ctx.rect(x0, RULER, x1 - x0, H - RULER); ctx.clip();
  for (const r of rows) {
    if (r.kind === "ch") drawChannelRow(r);
    else drawAnnRow(r);
  }
  // search hits
  for (let i = 0; i < S.search.hits.length; i++) {
    const h = S.search.hits[i];
    if (h.wave) {
      const x = Math.round(xOf(h.s)) + .5;
      if (x < x0 || x > x1) continue;
      ctx.strokeStyle = i === S.search.idx ? TH.warn : TH.accent; ctx.globalAlpha = i === S.search.idx ? 1 : .45;
      ctx.beginPath(); ctx.moveTo(x, RULER); ctx.lineTo(x, H); ctx.stroke(); ctx.globalAlpha = 1;
      continue;
    }
    const r = rows.find((q) => q.row === h.row);
    if (!r) continue;
    const xa = xOf(h.s), xb = xOf(h.e);
    if (xb < x0 || xa > x1) continue;
    ctx.strokeStyle = i === S.search.idx ? TH.warn : TH.accent; ctx.lineWidth = 2;
    ctx.strokeRect(xa - 2, r.y - 2, Math.max(4, xb - xa + 4), r.h + 4); ctx.lineWidth = 1;
  }
  ctx.restore();

  // gutter labels
  ctx.fillStyle = TH.panel; ctx.fillRect(0, RULER + 1, GUT - 6, H);
  ctx.strokeStyle = TH.border; ctx.beginPath(); ctx.moveTo(GUT - 5.5, RULER); ctx.lineTo(GUT - 5.5, H); ctx.stroke();
  ctx.textAlign = "left";
  for (const r of rows) {
    const cy = r.y + r.h / 2;
    if (r.kind === "ch") {
      ctx.fillStyle = UI.colors[r.ch]; ctx.fillRect(8, r.y + 4, 3, r.h - 8);
      ctx.fillStyle = TH.text; ctx.font = `600 12px ${getComputedStyle(document.body).fontFamily}`;
      ctx.fillText(UI.names[r.ch], 18, cy);
      if (S.hover && S.hover.s != null) {
        const lv = levelAt(r.ch, S.hover.s);
        if (lv != null) { ctx.fillStyle = lv ? UI.colors[r.ch] : TH.faint; ctx.font = `10px monospace`; ctx.textAlign = "right"; ctx.fillText(lv ? "1" : "0", GUT - 12, cy); ctx.textAlign = "left"; }
      }
    } else {
      ctx.fillStyle = decColor(r.dec); ctx.globalAlpha = .9;
      ctx.beginPath(); ctx.roundRect(18, r.y + 4, 4, r.h - 8, 2); ctx.fill(); ctx.globalAlpha = 1;
      ctx.fillStyle = TH.muted; ctx.font = `11px ${getComputedStyle(document.body).fontFamily}`;
      ctx.save(); ctx.beginPath(); ctx.rect(0, r.y, GUT - 8, r.h); ctx.clip();
      ctx.fillText(r.label || r.row, 28, cy); ctx.restore();
    }
  }

  // cursors
  for (const [k, col] of [["a", "#ff9f43"], ["b", "#a78bfa"]]) {
    const s = S.cursors[k]; if (s == null) continue;
    const x = Math.round(xOf(s)) + .5; if (x < x0 || x > x1) continue;
    ctx.strokeStyle = col; ctx.setLineDash([4, 3]); ctx.beginPath(); ctx.moveTo(x, RULER); ctx.lineTo(x, H); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = col; ctx.beginPath(); ctx.roundRect(x - 8, 3, 16, 15, 4); ctx.fill();
    ctx.fillStyle = "#111"; ctx.textAlign = "center"; ctx.font = "bold 10px sans-serif"; ctx.fillText(k.toUpperCase(), x, 11);
  }
  // hover line
  if (S.hover && S.hover.x >= x0 && S.hover.x <= x1) {
    ctx.strokeStyle = TH.faint; ctx.beginPath(); ctx.moveTo(S.hover.x + .5, RULER); ctx.lineTo(S.hover.x + .5, H); ctx.stroke();
  }
  updateStatusbar();
}

function levelAt(ch, s) {
  const C = S.cache; if (!C || !C.ch[ch] || s < C.start || s > C.end) return null;
  const d = C.ch[ch];
  if (d.e) { let i = 0, lo = 0, hi = d.e.length; while (lo < hi) { const m = (lo + hi) >> 1; if (d.e[m] <= s) lo = m + 1; else hi = m; } i = lo; return d.l0 ^ (i & 1); }
  const bw = (C.end - C.start) / C.px; const c = d.b[Math.floor((s - C.start) / bw)];
  return c === "1" ? 1 : c === "0" ? 0 : null;
}

function drawChannelRow(r) {
  const C = S.cache; if (!C || C.id !== S.capId) return;
  const d = C.ch[r.ch]; if (!d) return;
  const yH = r.y + 5, yL = r.y + r.h - 5, col = UI.colors[r.ch];
  const x0 = GUT, x1 = W - 8;
  ctx.strokeStyle = TH.grid; ctx.beginPath(); ctx.moveTo(x0, r.y + r.h + .5); ctx.lineTo(x1, r.y + r.h + .5); ctx.stroke();
  ctx.strokeStyle = col; ctx.lineWidth = 1.5; ctx.lineJoin = "miter";
  const fillA = TH.dark ? .14 : .12;
  if (d.e) {
    let lvl = d.l0, xs = Math.max(x0 - 2, xOf(C.start));
    const xEnd = Math.min(x1 + 2, xOf(C.end));
    const highs = [];
    ctx.beginPath(); ctx.moveTo(xs, lvl ? yH : yL);
    let segStart = lvl ? xs : null;
    for (const e of d.e) {
      const x = xOf(e);
      if (x < x0 - 2) { lvl ^= 1; ctx.moveTo(x0 - 2, lvl ? yH : yL); segStart = lvl ? x0 - 2 : null; continue; }
      if (x > xEnd) break;
      ctx.lineTo(x, lvl ? yH : yL);
      if (lvl) { highs.push([segStart, x]); }
      lvl ^= 1;
      ctx.lineTo(x, lvl ? yH : yL);
      segStart = lvl ? x : null;
    }
    ctx.lineTo(xEnd, lvl ? yH : yL);
    if (lvl && segStart != null) highs.push([segStart, xEnd]);
    ctx.stroke();
    if (UI.fill) { ctx.globalAlpha = fillA; ctx.fillStyle = col; for (const [a, b] of highs) ctx.fillRect(a, yH, b - a, yL - yH); ctx.globalAlpha = 1; }
  } else if (d.b) {
    const bw = (C.end - C.start) / C.px;
    const i0 = Math.max(0, Math.floor((S.V.start - C.start) / bw) - 1);
    const i1 = Math.min(C.px, Math.ceil((S.V.end - C.start) / bw) + 1);
    let prev = null, runStart = 0;
    const flushRun = (ch, a, b) => {
      const xa = xOf(C.start + a * bw), xb = xOf(C.start + b * bw);
      if (ch === "2") {
        ctx.globalAlpha = .55; ctx.fillStyle = col; ctx.fillRect(xa, yH, Math.max(1, xb - xa), yL - yH); ctx.globalAlpha = 1;
      } else {
        const y = ch === "1" ? yH : yL;
        ctx.beginPath(); ctx.moveTo(xa, y); ctx.lineTo(xb, y); ctx.stroke();
        if (ch === "1" && UI.fill) { ctx.globalAlpha = fillA; ctx.fillStyle = col; ctx.fillRect(xa, yH, xb - xa, yL - yH); ctx.globalAlpha = 1; }
      }
    };
    for (let i = i0; i <= i1; i++) {
      const ch = i < i1 ? d.b[i] : null;
      if (ch !== prev) {
        if (prev != null) {
          flushRun(prev, runStart, i);
          if (ch != null && prev !== "2" && ch !== "2") { const x = xOf(C.start + i * bw); ctx.beginPath(); ctx.moveTo(x, yH); ctx.lineTo(x, yL); ctx.stroke(); }
        }
        prev = ch; runStart = i;
      }
    }
  }
  ctx.lineWidth = 1;
}

const textW = new Map();
function measure(t) { let w = textW.get(t); if (w == null) { w = ctx.measureText(t).width; if (textW.size > 5000) textW.clear(); textW.set(t, w); } return w; }

function drawAnnRow(r) {
  const list = S.annByRow[r.row]; if (!list || !list.length) return;
  const col = decColor(r.dec), x0 = GUT, x1 = W - 8;
  const yT = r.y + 2, yB = r.y + r.h - 2, yM = (yT + yB) / 2;
  let lo = 0, hi = list.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (list[m].e < S.V.start) lo = m + 1; else hi = m; }
  ctx.font = `11px ${getComputedStyle(document.body).getPropertyValue("--mono")}`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
  let lastTick = -1;
  for (let i = lo; i < list.length; i++) {
    const a = list[i]; if (a.s > S.V.end) break;
    const xa = xOf(a.s), xb = xOf(a.e), w = xb - xa;
    const c = a.kind === "err" ? TH.err : a.kind === "ctrl" ? TH.warn : col, fc = a.kind === "data" && a.color || c;  // WS2812: LED colour
    if (w < 3) {
      const xi = Math.round(xa); if (xi === lastTick) continue; lastTick = xi;
      ctx.fillStyle = c; ctx.fillRect(xi, yT + 3, 1.5, yB - yT - 6); continue;
    }
    const k = Math.min(5, w / 3);
    ctx.beginPath();
    ctx.moveTo(xa, yM); ctx.lineTo(xa + k, yT); ctx.lineTo(xb - k, yT); ctx.lineTo(xb, yM); ctx.lineTo(xb - k, yB); ctx.lineTo(xa + k, yB); ctx.closePath();
    ctx.globalAlpha = fc !== c ? .45 : TH.dark ? .22 : .18; ctx.fillStyle = fc; ctx.fill(); ctx.globalAlpha = 1;
    ctx.strokeStyle = c; ctx.stroke();
    let label = a.text === " " ? "␣" : a.text;
    let tw = measure(label);
    if (tw + 8 >= w && a.texts) {          // sigrok gives shorter forms: use the longest that fits
      for (const t of a.texts.slice(1)) { const m = measure(t); if (m + 8 < w) { label = t; tw = m; break; } }
    }
    if (tw + 8 < w) {
      ctx.fillStyle = TH.text;
      ctx.fillText(label, clamp((xa + xb) / 2, x0 + tw / 2 + 2, x1 - tw / 2 - 2), yM + .5);
    } else if (w > 14) { ctx.fillStyle = TH.text; ctx.fillText("…", (xa + xb) / 2, yM); }
  }
}

// --- wave data fetching ---
let waveCtl = null, waveTimer = null;
function waveOK() {
  const C = S.cache;
  if (!C || C.id !== S.capId) return false;
  if (C.start > S.V.start + 1 || C.end < S.V.end - 1) return false;
  return (C.end - C.start) / C.px <= spp() * 1.25 || C.full;
}
function ensureWave() {
  if (waveOK() || waveTimer) return;
  waveTimer = setTimeout(fetchWave, 25);
}
async function fetchWave() {
  waveTimer = null;
  if (!S.cap || waveOK()) return;
  const id = S.capId, sp = spp(), span = S.V.end - S.V.start;
  let start = Math.max(0, S.V.start - span), end = Math.min(S.n, S.V.end + span);
  let px = Math.round((end - start) / sp);
  if (px > 8000) { const half = 4000 * sp; const mid = (S.V.start + S.V.end) / 2; start = Math.max(0, mid - half); end = Math.min(S.n, mid + half); px = Math.round((end - start) / sp); }
  px = clamp(px, 16, 8000);
  waveCtl?.abort(); waveCtl = new AbortController();
  try {
    const r = await api(`/api/captures/${id}/wave?start=${Math.floor(start)}&end=${Math.ceil(end)}&px=${px}`, { signal: waveCtl.signal });
    if (id !== S.capId) return;
    S.cache = { ...r, full: start <= 0 && end >= S.n && Object.values(r.ch).every((d) => d.e) };   // exact edges of everything
    requestDraw();
  } catch (e) { if (e.name !== "AbortError") { console.warn(e); } }
}

// --- overview (minimap) ---
const ov = $("#overview"), octx = ov.getContext("2d");
async function loadOverview() {
  const id = S.capId; if (!id || S.ov[id]) { drawOverview(); return; }
  const px = Math.max(200, Math.min(4000, ov.clientWidth));
  try {
    const r = await api(`/api/captures/${id}/wave?start=0&end=${S.n}&px=${px}`);
    S.ov[id] = r; drawOverview();
  } catch (e) { }
}
function drawOverview() {
  const w = ov.clientWidth, h = ov.clientHeight, d = window.devicePixelRatio || 1;
  if (ov.width !== Math.round(w * d)) { ov.width = Math.round(w * d); ov.height = Math.round(h * d); }
  octx.setTransform(d, 0, 0, d, 0, 0);
  octx.fillStyle = TH.panel; octx.fillRect(0, 0, w, h);
  const r = S.ov[S.capId]; if (!r || !S.cap) return;
  const vis = [...Array(NCH).keys()].filter((c) => !UI.hidden[c]);
  const bandH = Math.max(1, (h - 6) / Math.max(1, vis.length));
  vis.forEach((c, k) => {
    const dd = r.ch[c], y = 3 + k * bandH; if (!dd) return;
    octx.fillStyle = UI.colors[c];
    if (dd.e) {
      octx.globalAlpha = .9;
      for (const e of dd.e) octx.fillRect(e / S.n * w, y, 1, Math.max(1, bandH - .5));
    } else {
      const bw = w / r.px;
      for (let i = 0; i < dd.b.length; i++) if (dd.b[i] === "2") { octx.globalAlpha = .9; octx.fillRect(i * bw, y, Math.max(1, bw), Math.max(1, bandH - .5)); }
    }
    octx.globalAlpha = 1;
  });
  const xa = S.V.start / S.n * w, xb = S.V.end / S.n * w;
  octx.fillStyle = TH.dark ? "rgba(0,0,0,.45)" : "rgba(255,255,255,.6)";
  octx.fillRect(0, 0, xa, h); octx.fillRect(xb, 0, w - xb, h);
  octx.strokeStyle = TH.accent; octx.lineWidth = 1.5; octx.strokeRect(xa + .75, .75, Math.max(2, xb - xa - 1.5), h - 1.5); octx.lineWidth = 1;
}
function ovNav(e) {
  const r = ov.getBoundingClientRect();
  const s = clamp((e.clientX - r.left) / r.width, 0, 1) * S.n, span = S.V.end - S.V.start;
  setView(s - span / 2, s + span / 2);
}
ov.addEventListener("mousedown", (e) => {
  if (!S.cap) return; ovNav(e);
  const mv = (ev) => ovNav(ev), up = () => { removeEventListener("mousemove", mv); removeEventListener("mouseup", up); };
  addEventListener("mousemove", mv); addEventListener("mouseup", up);
});

// --- view control ---
const MIN_SPAN = 40;
function setView(a, b) {
  let span = clamp(b - a, MIN_SPAN, S.n);
  a = clamp(a, 0, S.n - span);
  S.V = { start: a, end: a + span };
  requestDraw();
  saveHash();
  annFollowView();
}
let hashTimer = null;
function saveHash() {
  clearTimeout(hashTimer);
  hashTimer = setTimeout(() => {
    if (!S.cap) return;
    history.replaceState(null, "", `#cap=${S.cap.seq}&s=${Math.round(S.V.start)}&e=${Math.round(S.V.end)}`);
  }, 300);
}
function applyHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  if (!h.size) return false;
  if (h.has("theme")) { UI.theme = h.get("theme"); saveUI("theme"); applyTheme(); }
  const c = h.has("cap") ? S.caps.find((x) => x.seq === +h.get("cap")) : null;
  if (c) { $("#follow").checked = false; selectCapture(c.id); }
  if (h.has("act")) { const go = () => S.ov[S.capId] ? zoomActivity() : setTimeout(go, 100); go(); }
  else if (h.has("s") && h.has("e")) setView(+h.get("s"), +h.get("e"));
  return !!c;
}
function zoomAt(factor, s) {
  const { start, end } = S.V;
  s = s ?? (start + end) / 2;
  setView(s - (s - start) * factor, s + (end - s) * factor);
}
function zoomTo(s, e, margin = 4) {
  const w = Math.max(e - s, MIN_SPAN / margin);
  const mid = (s + e) / 2;
  setView(mid - w * margin / 2, mid + w * margin / 2);
}
function zoomActivity() {
  const r = S.ov[S.capId]; if (!r) return;
  let lo = Infinity, hi = -Infinity;
  for (let c = 0; c < NCH; c++) {
    if (UI.hidden[c]) continue; const d = r.ch[c]; if (!d) continue;
    if (d.e && d.e.length) { lo = Math.min(lo, d.e[0]); hi = Math.max(hi, d.e[d.e.length - 1]); }
    else if (d.b) { const i = d.b.indexOf("2"), j = d.b.lastIndexOf("2"); const bw = S.n / r.px; if (i >= 0) { lo = Math.min(lo, i * bw); hi = Math.max(hi, (j + 1) * bw); } }
  }
  if (lo === Infinity) { toast("no activity on visible channels"); return; }
  const m = Math.max((hi - lo) * .04, 200);
  setView(lo - m, hi + m);
}
$("#zoomIn").onclick = () => zoomAt(1 / 2);
$("#zoomOut").onclick = () => zoomAt(2);
$("#zoomFit").onclick = () => setView(0, S.n);
$("#zoomAct").onclick = zoomActivity;

// --- mouse ---
function rowAt(y) { return rows.find((r) => y >= r.y && y < r.y + r.h + 2); }
function snap(s, r) {
  if (!r || r.kind !== "ch") return s;
  const d = S.cache?.ch[r.ch]; if (!d?.e?.length) return s;
  let lo = 0, hi = d.e.length - 1;
  while (lo < hi) { const m = (lo + hi) >> 1; if (d.e[m] < s) lo = m + 1; else hi = m; }
  let best = null;
  for (const i of [lo - 1, lo]) if (i >= 0 && i < d.e.length && (best == null || Math.abs(d.e[i] - s) < Math.abs(best - s))) best = d.e[i];
  return best != null && Math.abs(xOf(best) - xOf(s)) < 8 ? best : s;
}
let drag = null;
cv.addEventListener("mousedown", (e) => {
  if (!S.cap) return;
  const r = cv.getBoundingClientRect(), x = e.clientX - r.left;
  if (x < GUT) return;
  drag = { x0: e.clientX, v0: { ...S.V }, moved: false, btn: e.button, shift: e.shiftKey };
  e.preventDefault();
});
addEventListener("mousemove", (e) => {
  if (drag) {
    const dx = e.clientX - drag.x0;
    if (Math.abs(dx) > 3) drag.moved = true;
    if (drag.moved) {
      cv.classList.add("panning");
      const sp = (drag.v0.end - drag.v0.start) / plotW();
      setView(drag.v0.start - dx * sp, drag.v0.end - dx * sp);
    }
  }
});
addEventListener("mouseup", (e) => {
  if (!drag) return;
  cv.classList.remove("panning");
  if (!drag.moved && drag.btn === 0) {
    const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const s = snap(clamp(sOf(x), 0, S.n), rowAt(y));
    if (drag.shift) S.cursors.b = s; else S.cursors.a = s;
    requestDraw();
  }
  drag = null;
});
cv.addEventListener("contextmenu", (e) => {
  e.preventDefault();
  const r = cv.getBoundingClientRect(), row = rowAt(e.clientY - r.top);
  if (e.clientX - r.left < GUT && row?.kind === "ch") return channelMenu(e, row.ch);   // channel name: menu
  hideCtx(); if (!S.cap) return;
  S.cursors.b = snap(clamp(sOf(e.clientX - r.left), 0, S.n), rowAt(e.clientY - r.top)); requestDraw();
});
cv.addEventListener("dblclick", (e) => { const r = cv.getBoundingClientRect(); zoomAt(1 / 4, sOf(e.clientX - r.left)); });
cv.addEventListener("wheel", (e) => {
  if (!S.cap || e.altKey) return;
  e.preventDefault();
  const r = cv.getBoundingClientRect(), x = e.clientX - r.left;
  const span = S.V.end - S.V.start;
  if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
    const d = (e.shiftKey ? e.deltaY : e.deltaX) || e.deltaY;
    setView(S.V.start + d / 600 * span, S.V.end + d / 600 * span);
  } else {
    const f = Math.pow(1.0018, e.deltaY * (e.deltaMode === 1 ? 30 : 1));
    zoomAt(f, x >= GUT ? sOf(x) : undefined);
  }
}, { passive: false });

let measTimer = null, measKey = "";
cv.addEventListener("mousemove", (e) => {
  if (!S.cap) return;
  const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
  const s = x >= GUT ? clamp(sOf(x), 0, S.n) : null;
  S.hover = { x, y, s, row: rowAt(y) };
  requestDraw();
  showTooltip(e);
});
cv.addEventListener("mouseleave", () => { S.hover = null; $("#tooltip").style.display = "none"; requestDraw(); });

function showTooltip(e) {
  const tt = $("#tooltip"), h = S.hover;
  if (!h || h.s == null || drag?.moved) { tt.style.display = "none"; return; }
  const lines = [`<b>${fmtSec(h.s / S.rate, 3)}</b> <span class="k">· sample ${Math.round(h.s).toLocaleString()}</span>`];
  const r = h.row;
  if (r?.kind === "ann") {
    const list = S.annByRow[r.row] || [];
    const a = list.find((q) => q.s <= h.s && q.e >= h.s);
    if (a) {
      lines.push(`<span class="k">${r.row}</span> ${escapeHtml(a.text)}`);
      if (a.val != null) lines.push(`<span class="k">value</span> 0x${a.val.toString(16).toUpperCase().padStart(2, "0")} · ${a.val} · 0b${a.val.toString(2).padStart(8, "0")}`);
      if (a.err) lines.push(`<span style="color:var(--err)">${a.err} error</span>`);
      lines.push(`<span class="k">duration</span> ${fmtSec((a.e - a.s) / S.rate)}`);
    }
    placeTip(tt, e, lines);
  } else if (r?.kind === "ch") {
    const key = `${S.capId}:${r.ch}:${Math.round(h.s)}`;
    placeTip(tt, e, lines.concat(tt._meas && tt._meas.ch === r.ch && Math.abs(tt._meas.t - h.s) < spp() * 6 ? tt._meas.lines : [`<span class="k">${UI.names[r.ch]}</span> …`]));
    clearTimeout(measTimer);
    measTimer = setTimeout(async () => {
      if (key === measKey) return; measKey = key;
      try {
        const m = await api(`/api/captures/${S.capId}/measure?ch=${r.ch}&t=${Math.round(h.s)}`);
        const L = [`<span class="k">${escapeHtml(UI.names[r.ch])}</span> ${m.level ? "HIGH" : "LOW"}`];
        if (m.width) L.push(`<span class="k">pulse</span> ${fmtSec(m.width / S.rate)}`);
        if (m.period) L.push(`<span class="k">period</span> ${fmtSec(m.period / S.rate)} · ${fmtFreq(S.rate / m.period)}`);
        if (m.duty != null) L.push(`<span class="k">duty</span> ${(m.duty * 100).toFixed(1)} %`);
        if (!m.width) L.push(`<span class="k">${m.prev == null && m.next == null ? "no edges" : "open-ended"}</span>`);
        tt._meas = { ch: r.ch, t: h.s, lines: L };
        if (S.hover?.row === r) placeTip(tt, null, [lines[0], ...L]);
      } catch (err) { }
    }, 60);
  } else placeTip(tt, e, lines);
}
function placeTip(tt, e, lines) {
  tt.innerHTML = lines.join("<br>");
  tt.style.display = "block";
  if (e) { tt._x = e.clientX; tt._y = e.clientY; }
  const r = wrap.getBoundingClientRect();
  let x = tt._x - r.left + 16, y = tt._y - r.top + wrap.scrollTop + 14;
  if (x + tt.offsetWidth > r.width - 8) x = tt._x - r.left - tt.offsetWidth - 16;
  tt.style.left = x + "px"; tt.style.top = y + "px";
}
const escapeHtml = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function updateStatusbar() {
  const h = S.hover;
  $("#sbCursor").textContent = h?.s != null ? `t ${fmtSec(h.s / S.rate, 3)}` : "—";
  const { a, b } = S.cursors;
  $("#sbA").textContent = a != null ? `A ${fmtSec(a / S.rate, 3)}` : "";
  $("#sbB").textContent = b != null ? `B ${fmtSec(b / S.rate, 3)}` : "";
  $("#sbDelta").textContent = a != null && b != null ? `Δ ${fmtSec(Math.abs(b - a) / S.rate, 3)}  ·  1/Δ ${fmtFreq(S.rate / Math.abs(b - a))}  ·  ${Math.abs(b - a).toLocaleString()} samples` : "";
  $("#sbZoom").textContent = S.cap ? `view ${fmtSec((S.V.end - S.V.start) / S.rate, 2)}  ·  ${(spp() / S.rate * 1e9).toFixed(spp() < 1 ? 2 : 0)} ns/px` : "";
}

// ---------------------------------------------------------------------------
// keyboard
// ---------------------------------------------------------------------------
addEventListener("keydown", (e) => {
  const tag = document.activeElement?.tagName;
  if (["INPUT", "SELECT", "TEXTAREA"].includes(tag) || document.querySelector("dialog[open]")) return;
  const span = S.V.end - S.V.start;
  const k = e.key;
  if (k === " ") { e.preventDefault(); doCapture(); }
  else if (k === "r" || k === "R") toggleRun();
  else if (k === "f" || k === "F") setView(0, S.n);
  else if (k === "a" || k === "A") zoomActivity();
  else if (k === "+" || k === "=") zoomAt(1 / 2);
  else if (k === "-" || k === "_") zoomAt(2);
  else if (k === "ArrowLeft") setView(S.V.start - span * .2, S.V.end - span * .2);
  else if (k === "ArrowRight") setView(S.V.start + span * .2, S.V.end + span * .2);
  else if (k === "Escape") { S.cursors = { a: null, b: null }; requestDraw(); }
  else if (k === "t" || k === "T") cycleTheme();
  else if (k === "[" || k === "]") {
    const i = S.caps.findIndex((c) => c.id === S.capId);
    const j = clamp(i + (k === "]" ? 1 : -1), 0, S.caps.length - 1);
    if (S.caps[j]) { $("#follow").checked = false; selectCapture(S.caps[j].id); }
  } else if (k === "/") { e.preventDefault(); $("#search").focus(); }
});

// ---------------------------------------------------------------------------
// export
// ---------------------------------------------------------------------------
const menu = $("#btnExport").parentElement;
$("#btnExport").onclick = (e) => { e.stopPropagation(); menu.classList.toggle("open"); };
addEventListener("click", () => menu.classList.remove("open"));
for (const b of $$("[data-exp]", menu)) b.onclick = async () => {
  if (b.dataset.scope === "cur" && !S.capId) return toast("no capture selected", "warn");
  if (!S.caps.length) return toast("no captures", "warn");
  const body = { fmt: b.dataset.exp, ids: b.dataset.scope === "cur" ? [S.capId] : "all", names: UI.names, decoders: serverDecoders() };
  toast("exporting…");
  try {
    const r = await fetch("/api/export", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(await r.text());
    const name = (r.headers.get("Content-Disposition") || "").match(/filename="(.+)"/)?.[1] || `atk.${body.fmt}`;
    download(await r.blob(), name);
    toast(`saved ${name}`, "ok");
  } catch (e) { toast("export failed: " + e.message, "error"); }
};
$("#expConsole").onclick = () => download(new Blob([$("#console").innerText]), `atk_console_${Date.now()}.txt`);
function download(blob, name) {
  const a = el("a", { href: URL.createObjectURL(blob), download: name }); document.body.append(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

// ---------------------------------------------------------------------------
// settings
// ---------------------------------------------------------------------------
// ---- acquisition limits (same formula as atk.protocol.max_depth) ----
const LIM = () => S.status.limits || { stream_bits_s: 320e6, device_bits: 3.5e9, stream_bits: 16e9, max_depth: 2e9,
  drain: 30e6, max_channels: { "1000000000": 8 } };
function maxDepth(rate, nch, pre, rle) {
  const L = LIM();
  if (rle) return L.max_depth;
  if (!pre && rate * nch <= L.stream_bits_s) return Math.min(L.max_depth, Math.floor(L.stream_bits / nch / 8) * 8);
  if (pre) return Math.min(L.max_depth, Math.floor(L.device_bits / nch / 8) * 8);
  const per = nch / 8 - L.drain / rate;                   // bytes per sample that pile up in the memory
  return Math.min(L.max_depth, Math.floor(Math.min(L.stream_bits / nch, L.device_bits / 8 / per) / 8) * 8);
}
const DUR_PRESETS = [1e-3, 2e-3, 5e-3, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600];
function fmtDur(t) {
  if (t < 1e-3) return `${+(t * 1e6).toPrecision(4)} µs`;
  if (t < 1) return `${+(t * 1000).toPrecision(4)} ms`;
  if (t < 120) return `${+t.toPrecision(4)} s`;
  return `${+(t / 60).toPrecision(3)} min`;
}
function fillRateSelect(sel, nch, cur, shown = shownChans().length) {
  // nch: channels recorded now; a rate allowing fewer (1 GS/s: 8) is offered when no more than
  // that are shown — choosing it records only the shown ones (rateChannels)
  const L = LIM();
  sel.innerHTML = "";
  for (const r of S.status.rates || []) {
    const maxch = L.max_channels[String(r)] || NCH;
    const n = nch > maxch ? shown : nch;
    const o = el("option", { value: r }, fmtRate(r) + (n > maxch ? ` — show ≤ ${maxch} channels` : nch > maxch ? ` — records the ${n} shown` : r * n > L.stream_bits_s ? " · buffered" : ""));
    o.disabled = n > maxch;
    sel.append(o);
  }
  sel.value = cur;
}
// channels to send with a new rate: null = keep; the shown channels when the rate allows fewer
// than are recorded now
function rateChannels(rate) {
  const st = S.status.settings || {}, maxch = LIM().max_channels[String(rate)] || NCH;
  if (recordedCount(st) <= maxch) return null;
  const rec = shownChans();
  return rec.length <= maxch ? rec : null;
}
function fillDurSelect(sel, cur, maxS, custom = true) {
  sel.innerHTML = "";
  const same = (a, b) => Math.abs(a - b) <= 1e-9 * Math.max(a, b);
  let found = false;
  for (const t of DUR_PRESETS) {
    if (!found && cur < t && !DUR_PRESETS.some((p) => same(p, cur))) { sel.append(el("option", { value: cur }, fmtDur(cur))); found = true; }
    const o = el("option", { value: t }, fmtDur(t) + (t > maxS * 1.000001 ? " — too long" : ""));
    o.disabled = t > maxS * 1.000001;
    if (same(t, cur)) found = true;
    sel.append(o);
  }
  if (!found) sel.append(el("option", { value: cur }, fmtDur(cur)));
  if (custom) sel.append(el("option", { value: "custom" }, "custom…"));
  sel.value = [...sel.options].find((o) => o.value !== "custom" && same(+o.value, cur))?.value ?? "custom";
}
const recordedCount = (st) => (st.channels || []).length || NCH;
const hasPre = (st) => Object.keys(st.trigger || {}).length > 0 && (st.trigger_position ?? 0) > 0;

// ---- settings dialog ----
function setPane(p) {
  for (const b of $$("#setTabs button")) b.classList.toggle("on", b.dataset.pane === p);
  for (const sec of $$("#dlgSettings section[data-pane]")) sec.hidden = sec.dataset.pane !== p;
}
for (const b of $$("#setTabs button")) b.onclick = () => setPane(b.dataset.pane);
function runMode() { return $("#setRunMode input:checked")?.value || "back"; }
function formState() {
  const st = S.status.settings || {};
  const rate = +$("#setRate").value || st.sample_rate || 20e6;
  const dur = $("#setDurSel").value === "custom" ? (+$("#setDurMs").value || 500) / 1000 : +$("#setDurSel").value;
  const nch = $("#setRecVisible").checked ? Math.max(1, UI.hidden.filter((h) => !h).length) : NCH;
  const pre = Object.keys(st.trigger || {}).length > 0 && (+$("#setTrigPos").value || 0) > 0;
  return { rate, dur, nch, pre, rle: $("#setRle").checked, gapless: runMode() === "gapless" };
}
function updateSummary() {
  const f = formState(), L = LIM();
  const max = maxDepth(f.rate, f.nch, f.pre, f.rle), depth = Math.round(f.rate * f.dur);
  const streams = f.rate * f.nch <= L.stream_bits_s;
  const mode = f.rle ? "RLE, buffered" : f.pre ? "buffered (pre-trigger)" : streams ? "streams in real time" : "buffered on the analyzer";
  const over = depth > max;
  $("#setSummary").innerHTML = `<b>${fmtCount(depth)}</b> samples × <b>${f.nch}</b> ch · ${fmtBytes(depth * f.nch / 8)} raw · ${mode}`
    + ` · max <b>${fmtDur(max / f.rate)}</b>` + (over ? ` <span class="warn">— too long</span>` : "");
  $("#setDurHint").textContent = `= ${fmtCount(depth)} samples per channel; longest at this rate: ${fmtDur(max / f.rate)}`;
  $("#setCapNote").textContent = f.rle
    ? "RLE: the analyzer compresses in hardware; quiet signals allow up to 2 G samples, a busy signal fills the memory sooner and the capture ends early (marked truncated)."
    : streams && !f.pre
      ? `At ${fmtRate(f.rate)} × ${f.nch} channels the data streams over USB as it is sampled, so the length is limited only by host memory.`
      : `At ${fmtRate(f.rate)} × ${f.nch} channels USB can't keep up${f.pre ? " (and a pre-trigger needs the memory)" : ""}: the analyzer buffers in its 3.5 Gbit memory and sends the data afterwards. Fewer channels allow longer captures.`;
}
function syncSettingsForm() {
  const st = S.status.settings || {};
  if (!st.sample_rate) return;
  if (document.activeElement && $("#dlgSettings").contains(document.activeElement) && $("#dlgSettings").open) return;
  const nch = recordedCount(st), pre = hasPre(st), dur = st.depth / st.sample_rate;
  fillRateSelect($("#setRate"), nch, st.sample_rate);   // (offers 1 GS/s when ≤ 8 are shown)
  fillDurSelect($("#setDurSel"), dur, maxDepth(st.sample_rate, nch, pre, st.rle) / st.sample_rate);
  $("#setDurMs").value = +(dur * 1000).toPrecision(6);
  $("#setDurCustom").hidden = $("#setDurSel").value !== "custom";
  const thrOpt = [...$("#setThrSel").options].find((o) => o.value !== "custom" && Math.abs(+o.value - st.threshold_v) < 1e-6);
  $("#setThrSel").value = thrOpt ? thrOpt.value : "custom";
  $("#setThr").value = st.threshold_v;
  $("#setThrCustom").hidden = !!thrOpt;
  $("#setRle").checked = !!st.rle;
  $("#setRecVisible").checked = (st.channels || []).length > 0;
  $("#setGlitch").value = Object.entries(st.glitch || {}).map(([c, ns]) => `${+c + 1}:${ns}`).join(", ");
  const pos = Math.round((st.trigger_position ?? 0.1) * 100);
  $("#setTrigPos").value = pos; $("#setTrigPosRange").value = pos;
  $("#setTrigWait").value = st.trigger_timeout ?? 10;
  const trig = Object.entries(st.trigger || {});
  $("#setTrigList").textContent = trig.length ? "Now: " + trig.map(([c, v]) => `${UI.names[+c]} ${(TRIG.find((t) => t[0] === v) || [])[2] || v}`).join(" and ") + "." : "Now: none — captures start immediately.";
  $("#tabTrigBadge").hidden = !trig.length; $("#tabTrigBadge").textContent = trig.length;
  const mode = st.gapless ? "gapless" : st.interval_s > 0 ? "interval" : "back";
  for (const r of $$("#setRunMode input")) r.checked = r.value === mode;
  $("#setInterval").value = st.interval_s || 60;
  $("#setKeep").value = st.keep || "all";
  $("#setRunDetect").checked = !!UI.runDetect;
  $("#rowKeepCh").hidden = $("#setKeep").value !== "activity";
  $("#rowUart").hidden = $("#setKeep").value !== "uart";
  $("#rowDecoded").hidden = $("#setKeep").value !== "decoded";
  fillKeepDecoders((st.keep_decoded || {}).decoder);
  $("#setKeepMatch").value = (st.keep_decoded || {}).match || "";
  $("#setKeepCh").value = (st.keep_channels || []).map((c) => c + 1).join(",");
  const ku = st.keep_uart || {};
  $("#setUartCh").value = (ku.ch ?? 1) + 1; $("#setUartBaud").value = ku.baud ?? 115200; $("#setUartData").value = hexToInput(ku.data || "");
  $("#setStopAct").checked = !!st.stop_on_activity;
  $("#setStopAfter").value = st.stop_after || "";
  $("#setMax").value = st.max_captures || 200;
  $("#setRearm").value = st.rearm || "fast";
  let on = 0;
  for (const ch of [0, 1]) {
    const p = (st.pwm || {})[String(ch)];
    $(`#pwm${ch}State`).textContent = p ? `running · ${p.freq} Hz · ${p.duty} %` : "off";
    $(`#pwm${ch}State`).classList.toggle("on", !!p);
    on += !!p;
  }
  $("#tabPwmBadge").hidden = !on; $("#tabPwmBadge").textContent = "on";
  updateSummary();
}
// UART match bytes: stored as hex; shown as text when printable, else as 0x…
function hexToInput(h) {
  const b = (h.match(/../g) || []).map((x) => parseInt(x, 16));
  const t = String.fromCharCode(...b);
  return b.every((x) => x >= 32 && x < 127) && !/^0x/i.test(t) ? t : "0x" + h;
}
function inputToHex(v) {
  if (/^0x/i.test(v)) return v.replace(/0x|[\s,]/gi, "");
  return [...new TextEncoder().encode(v)].map((x) => x.toString(16).padStart(2, "0")).join("");
}
function pushSettings() {
  const ch = $("#setKeepCh").value.split(/[ ,]+/).map((x) => parseInt(x) - 1).filter((x) => x >= 0 && x < NCH);
  const f = formState();
  const glitch = {};
  for (const t of $("#setGlitch").value.split(/[\s,]+/).filter(Boolean)) {
    const m = t.match(/^(\d+):([\d.]+)$/);
    if (!m || +m[1] < 1 || +m[1] > NCH) { toast(`glitch filter: "${t}" is not channel:ns`, "error"); return; }
    glitch[m[1] - 1] = +m[2];
  }
  const thr = $("#setThrSel").value === "custom" ? +$("#setThr").value : +$("#setThrSel").value;
  const rec = $("#setRecVisible").checked ? [...Array(NCH).keys()].filter((c) => !UI.hidden[c]) : [];
  const mode = runMode();
  updateSummary();
  post("/api/settings", { sample_rate: f.rate, depth: Math.round(f.rate * f.dur), threshold_v: thr,
    trigger_position: (+$("#setTrigPos").value || 0) / 100, trigger_timeout: +$("#setTrigWait").value || 10,
    channels: rec, rle: f.rle, glitch, gapless: mode === "gapless",
    keep_uart: { ch: (+$("#setUartCh").value || 2) - 1, baud: +$("#setUartBaud").value || 115200, data: inputToHex($("#setUartData").value) },
    keep_decoded: { decoder: keepDecoderConfig(), match: $("#setKeepMatch").value },
    rearm: $("#setRearm").value, keep: $("#setKeep").value, keep_channels: ch,
    stop_on_activity: $("#setStopAct").checked, stop_after: +$("#setStopAfter").value || 0,
    interval_s: mode === "interval" ? clamp(+$("#setInterval").value || 1, 0.1, 86400) : 0,
    max_captures: clamp(+$("#setMax").value || 200, 5, 5000) }).catch((e) => toast(e.message, "error"));
}
for (const ch of [0, 1]) {
  $(`#pwm${ch}Start`).onclick = () => post("/api/pwm", { channel: ch, freq: +$(`#pwm${ch}Freq`).value, duty: +$(`#pwm${ch}Duty`).value }).catch((e) => toast(e.message, "error"));
  $(`#pwm${ch}Stop`).onclick = () => post("/api/pwm", { channel: ch, stop: true }).catch((e) => toast(e.message, "error"));
}
$("#trigClear").onclick = () => post("/api/settings", { trigger: {} });
for (const id of ["setKeepDec", "setKeepMatch", "setRle", "setGlitch", "setUartCh", "setUartBaud", "setUartData", "setTrigWait", "setRecVisible", "setRate", "setDurMs", "setThr", "setRearm", "setKeepCh", "setStopAct", "setStopAfter", "setMax"]) $("#" + id).addEventListener("change", pushSettings);
$("#setRate").addEventListener("change", () => {        // keep the length within the new limit
  const maxch = LIM().max_channels[String(+$("#setRate").value)] || NCH;
  if (!$("#setRecVisible").checked && maxch < NCH && shownChans().length <= maxch) {
    $("#setRecVisible").checked = true;
    toast(`${fmtRate(+$("#setRate").value)}: recording only the ${shownChans().length} shown channels`, "ok");
  }
  const f = formState(), max = maxDepth(f.rate, f.nch, f.pre, f.rle) / f.rate;
  if (f.dur > max) { toast(`capture length shortened to ${fmtDur(max)} (the longest at ${fmtRate(f.rate)})`, "warn"); $("#setDurMs").value = max * 1000; $("#setDurSel").value = "custom"; $("#setDurCustom").hidden = false; }
}, true);
$("#setDurSel").onchange = () => {
  const custom = $("#setDurSel").value === "custom";
  $("#setDurCustom").hidden = !custom;
  if (custom) { $("#setDurMs").focus(); $("#setDurMs").select(); updateSummary(); } else pushSettings();
};
$("#setThrSel").onchange = () => {
  const custom = $("#setThrSel").value === "custom";
  $("#setThrCustom").hidden = !custom;
  if (custom) $("#setThr").focus(); else pushSettings();
};
$("#setTrigPosRange").oninput = () => { $("#setTrigPos").value = $("#setTrigPosRange").value; updateSummary(); };
$("#setTrigPosRange").onchange = pushSettings;
$("#setTrigPos").onchange = () => { $("#setTrigPosRange").value = $("#setTrigPos").value; pushSettings(); };
for (const r of $$("#setRunMode input[type=radio]")) r.onchange = pushSettings;
$("#setInterval").onchange = () => { $("#setRunMode input[value=interval]").checked = true; pushSettings(); };
$("#setInterval").onfocus = () => { $("#setRunMode input[value=interval]").checked = true; };
$("#setRunDetect").onchange = (e) => { UI.runDetect = e.target.checked; saveUI("runDetect"); };
$("#setKeep").onchange = () => {
  $("#rowKeepCh").hidden = $("#setKeep").value !== "activity"; $("#rowUart").hidden = $("#setKeep").value !== "uart";
  $("#rowDecoded").hidden = $("#setKeep").value !== "decoded"; pushSettings();
};
// "keep only with a decoded match": one of the decoders from the Decoders panel (its config is
// sent along — the server has no decoder list of its own)
function fillKeepDecoders(cur) {
  const sel = $("#setKeepDec"), decs = UI.decoders.filter((d) => d.type !== "auto");
  sel.innerHTML = "";
  if (!decs.length) { sel.append(el("option", { value: "" }, "— add a decoder first —")); return; }
  for (const d of decs) sel.append(el("option", { value: d.id }, `${d.name} (${decDesc(d)})`));
  const hit = cur && decs.find((d) => d.name === cur.name && d.type === cur.type);
  sel.value = hit ? hit.id : decs[0].id;
}
function keepDecoderConfig() {
  const d = UI.decoders.find((x) => x.id === $("#setKeepDec").value);
  if (!d) return null;
  const { id, enabled, color, ...cfg } = d;
  return cfg;
}
$("#dlgSettings").addEventListener("input", updateSummary);

// ---- toolbar: sample rate and capture length ----
function pushAcq(rate, dur) {
  const st = S.status.settings || {};
  const chans = rateChannels(rate);
  const max = maxDepth(rate, chans ? chans.length : recordedCount(st), hasPre(st), st.rle) / rate;
  if (dur > max * 1.000001) { toast(`capture length shortened to ${fmtDur(max)} (the longest at ${fmtRate(rate)} with these settings)`, "warn"); dur = max; }
  if (chans) toast(`${fmtRate(rate)}: recording only the ${chans.length} shown channels (${chans.map((c) => UI.names[c]).join(", ")})`, "ok");
  post("/api/settings", { sample_rate: rate, depth: Math.max(8, Math.round(rate * dur)), ...(chans ? { channels: chans } : {}) })
    .catch((e) => toast(e.message, "error"));
}
$("#tbRate").onchange = () => { const st = S.status.settings || {}; pushAcq(+$("#tbRate").value, st.depth / st.sample_rate); $("#tbRate").blur(); };
$("#tbDur").onchange = () => {
  const st = S.status.settings || {};
  let dur = +$("#tbDur").value;
  if ($("#tbDur").value === "custom") {
    const v = prompt("Capture length in milliseconds", +(st.depth / st.sample_rate * 1000).toPrecision(6));
    if (v == null || !(+v > 0)) { renderAcq(true); return; }
    dur = +v / 1000;
  }
  pushAcq(st.sample_rate, dur); $("#tbDur").blur();
};
for (const id of ["acqDepth", "acqRle", "acqCh"]) $("#" + id).onclick = () => { setPane("capture"); $("#btnSettings").click(); };
$("#acqTrig").onclick = () => { setPane("trigger"); $("#btnSettings").click(); };
$("#btnSettings").onclick = () => {
  syncSettingsForm();
  $("#setTheme").value = UI.theme; $("#setRowH").value = UI.rowH; $("#setFill").checked = UI.fill; $("#setGrid").checked = UI.grid;
  renderSwatches();
  $("#dlgSettings").showModal();
};
$("#setTheme").onchange = (e) => { UI.theme = e.target.value; saveUI("theme"); applyTheme(); };
$("#setRowH").onchange = (e) => { UI.rowH = +e.target.value; saveUI("rowH"); relayout(); };
$("#setFill").onchange = (e) => { UI.fill = e.target.checked; saveUI("fill"); requestDraw(); };
$("#setGrid").onchange = (e) => { UI.grid = e.target.checked; saveUI("grid"); requestDraw(); };
function renderSwatches() {
  const box = $("#accentSwatches"); box.innerHTML = "";
  for (const c of ACCENTS) box.append(el("button", { type: "button", class: c === UI.accent ? "sel" : "", style: `background:${c}`,
    onclick: () => { UI.accent = c; saveUI("accent"); applyTheme(); renderSwatches(); } }));
}
function cycleTheme() {
  const cur = document.documentElement.dataset.theme;
  UI.theme = cur === "dark" ? "light" : "dark"; saveUI("theme"); applyTheme();
}
$("#btnTheme").onclick = cycleTheme;

// recordings
$("#btnRecordings").onclick = async () => {
  fillCopyChannel();
  const box = $("#recList"); box.innerHTML = "<div class='muted'>loading…</div>";
  $("#dlgRec").showModal();
  try {
    const recs = await api("/api/recordings");
    box.innerHTML = "";
    if (!recs.length) box.append(el("div", { class: "muted" }, "No recordings yet — press Rec, then Run."));
    for (const r of recs) {
      const started = r.started ? new Date(r.started * 1000).toLocaleString() : r.name;
      box.append(el("div", { class: "rec" },
        el("span", { class: "nm" }, r.name),
        el("span", { class: "meta" }, `${started} · ${r.captures} captures · ${fmtBytes(r.bytes)}`),
        el("button", { type: "button", class: "mini", onclick: async () => {
          try { await post("/api/recordings/load", { name: r.name }); $("#follow").checked = false; $("#dlgRec").close(); toast(`loaded ${r.name}`, "ok"); }
          catch (e) { toast(e.message, "error"); }
        } }, "Load")));
    }
  } catch (e) { box.innerHTML = ""; box.append(el("div", { class: "muted" }, e.message)); }
};

// ---------------------------------------------------------------------------
// resizers
// ---------------------------------------------------------------------------
function dragResize(handle, onMove) {
  handle.addEventListener("mousedown", (e) => {
    e.preventDefault(); handle.classList.add("dragging");
    const mv = (ev) => onMove(ev), up = () => { handle.classList.remove("dragging"); removeEventListener("mousemove", mv); removeEventListener("mouseup", up); saveUI("sbw"); saveUI("bph"); };
    addEventListener("mousemove", mv); addEventListener("mouseup", up);
  });
}
dragResize($("#sbResize"), (e) => { UI.sbw = clamp(e.clientX - 2, 200, 520); document.documentElement.style.setProperty("--sbw", UI.sbw + "px"); });
dragResize($("#bpResize"), (e) => {
  const bottomEdge = $("#bottom").getBoundingClientRect().bottom;
  UI.bph = clamp(bottomEdge - e.clientY, 80, innerHeight * .7); document.documentElement.style.setProperty("--bph", UI.bph + "px");
});

// ---------------------------------------------------------------------------
// boot
// ---------------------------------------------------------------------------
applyTheme();
renderChannels();
renderDecoders();
relayout();
connectWS();
