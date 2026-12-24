"use strict";
/* Arma Forge front-end. No external libraries. All user data goes through textContent (no innerHTML). */

const $ = (s, r = document) => r.querySelector(s);
const main = () => $("#main");

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = !!v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(method, url, body) {
  const opt = { method, headers: { "X-FW": "1" }, credentials: "same-origin" };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (r.status === 401 && url !== "/api/login") { showLogin(); throw new Error("กรุณาเข้าสู่ระบบ"); }
  if (!r.ok) throw new Error((data && data.error) || r.statusText);
  return data;
}

let toastTimer;
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), err ? 8000 : 3500);
}
async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(typeof okMsg === "function" ? okMsg(r) : okMsg); return r; }
  catch (e) { toast(e.message, true); return undefined; }
}

const fmtSize = (n) => !n ? "-" : n > 1e9 ? (n / 1e9).toFixed(2) + " GB" : n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.round(n / 1e3) + " KB";
const fmtDate = (t) => t ? new Date(t * 1000).toLocaleString() : "-";
const fmtUptime = (t) => { if (!t) return "-"; const s = Math.floor(Date.now() / 1000 - t); return `${Math.floor(s / 3600)}h ${Math.floor(s % 3600 / 60)}m`; };

// ------------------------------------------------------------------ polling registry
let timers = [];
/** Run fn now and every ms; skips a turn while the last one is still waiting for its answer. */
function every(ms, fn) {
  let busy = false;
  const run = async () => { if (busy) return; busy = true; try { await fn(); } catch { /* next turn */ } finally { busy = false; } };
  run(); timers.push(setInterval(run, ms));
}
function clearTimers() { timers.forEach(clearInterval); timers = []; }

// ------------------------------------------------------------------ forms
function getPath(o, p) { return p.split(".").reduce((a, k) => (a == null ? a : a[k]), o); }
function setPath(o, p, v) { const ks = p.split("."); const last = ks.pop(); ks.reduce((a, k) => a[k] ??= {}, o)[last] = v; }

/** field: [path, label, type, extra]  type: text|password|number|bool|select|textarea */
function field(obj, [path, label, type = "text", extra = {}], onChange) {
  const val = getPath(obj, path);
  const set = (v) => { setPath(obj, path, v); onChange && onChange(path, v); };
  if (type === "bool") {
    return h("label", { class: "check" + (extra.wide ? " wide" : ""), title: extra.help || "" },
      h("input", { type: "checkbox", checked: !!val, onchange: (e) => set(e.target.checked) }), label);
  }
  let input;
  if (type === "select") {
    const known = extra.options.some(([v]) => String(v) === String(val));
    if (!known && val !== "" && val != null) extra = { ...extra, options: [...extra.options, [val, String(val)]] };
    input = h("select", { onchange: (e) => set(isNaN(+e.target.value) || e.target.value === "" ? e.target.value : +e.target.value) },
      extra.options.map(([v, l]) => h("option", { value: v, selected: String(v) === String(val) ? "selected" : null }, l)));
  } else if (type === "textarea") {
    input = h("textarea", { rows: extra.rows || 4, value: val ?? "", oninput: (e) => set(e.target.value) });
  } else {
    input = h("input", {
      type: type === "number" ? "number" : type === "password" ? "password" : "text",
      step: type === "number" ? (extra.step || "any") : null, value: val ?? "",
      placeholder: extra.placeholder || null, autocomplete: type === "password" ? "new-password" : "off",
      oninput: (e) => set(type === "number" ? (e.target.value === "" ? 0 : +e.target.value) : e.target.value),
    });
  }
  return h("label", { class: extra.wide || type === "textarea" ? "wide" : null }, label, input,
    extra.help ? h("p", { class: "help" }, extra.help) : null);
}
function section(title, obj, fields, onChange) {
  return h("div", { class: "card" }, h("h3", {}, title), h("div", { class: "grid" }, fields.map((f) => field(obj, f, onChange))));
}

/** navigator.clipboard only exists on https and localhost; fall back to the old way elsewhere. */
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* try below */ }
  const t = h("textarea", { value: text, class: "offscreen" });
  document.body.append(t); t.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { /* not allowed */ }
  t.remove();
  return ok;
}

// ------------------------------------------------------------------ job console
function jobConsole(container) {
  const box = h("div", { class: "console" });
  const title = h("span", { class: "muted" }, "ยังไม่มีงาน");
  const status = h("span", { class: "badge" }, "-");
  const input = h("input", { placeholder: "Steam Guard code / ข้อความที่จะส่งให้ SteamCMD" });
  const send = h("button", { onclick: async () => { if (!job) return; await act(() => api("POST", `/api/jobs/${job}/input`, { text: input.value })); input.value = ""; } }, "ส่ง");
  const kill = h("button", { class: "danger", onclick: () => job && act(() => api("POST", `/api/jobs/${job}/kill`), "หยุดงานแล้ว") }, "หยุด");
  let job = null, since = 0, timer = null, waiting = false, busy = false;
  container.append(h("div", { class: "card" },
    h("div", { class: "row" }, h("h3", {}, "Console Output"), h("span", { class: "spacer" }), title, status),
    box, h("div", { class: "row" }, input, send, kill)));
  async function poll() {
    if (!job || busy) return;
    busy = true;
    const id = job;
    try {
      const j = await api("GET", `/api/jobs/${id}?since=${since}`);
      if (id !== job) return; // another job was attached meanwhile
      title.textContent = j.title;
      status.textContent = j.waiting ? "รอยืนยัน Steam Guard" : j.status;
      if (j.waiting && !waiting) input.focus();
      waiting = !!j.waiting;
      status.className = "badge " + (j.status === "done" ? "ok" : j.status === "failed" ? "bad" : "warn");
      const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
      for (const l of j.lines) { box.append(l.text + "\n"); since = l.seq; }
      if (atBottom) box.scrollTop = box.scrollHeight;
      if (j.status !== "running" && j.status !== "starting") { clearInterval(timer); timer = null; }
    } catch { /* ignore */ } finally { busy = false; }
  }
  return {
    attach(info) {
      if (!info || !box.isConnected || info.id === job) return;
      job = info.id; since = 0; box.textContent = "";
      clearInterval(timer); timer = setInterval(poll, 1000); timers.push(timer); poll();
    },
  };
}

// ------------------------------------------------------------------ navigation
let profilesCache = [];
async function refreshProfileLinks() {
  profilesCache = await api("GET", "/api/profiles");
  const box = $("#profile-links");
  box.textContent = "";
  for (const p of profilesCache) {
    box.append(h("a", { "data-page": "profile:" + p.id, onclick: () => go("profile:" + p.id) },
      h("span", { class: "dot" + (p.running ? " on" : "") }), p.name));
  }
  markActive();
}
let current = "status";
function markActive() {
  document.querySelectorAll(".side a[data-page]").forEach((a) => a.classList.toggle("active", a.dataset.page === current));
}
function go(page) {
  current = page; location.hash = page; clearTimers(); markActive();
  main().replaceWith(h("main", { id: "main", class: main().className }));
  const [name, arg] = page.split(":");
  ({ status: pageStatus, steam: pageSteam, mods: pageMods, profile: pageProfile, logs: pageLogs, settings: pageSettings, admins: pageAdmins, missions: pageMissions, scoreboard: pageScoreboard }[name] || pageStatus)(arg)?.catch?.((e) => toast(e.message, true));
}

// ------------------------------------------------------------------ Server Status
function pageStatus() {
  const wrap = h("div", { class: "cards" });
  const jobsBox = h("div");
  main().append(h("h2", {}, "Server Status"), wrap, h("h3", {}, "งานที่กำลังทำ"), jobsBox);
  const press = (id, what, msg) => async (e) => {
    e.target.disabled = true;
    await act(() => api("POST", `/api/profiles/${id}/${what}`), msg);
    refreshProfileLinks().catch(() => {}); draw();
  };
  const draw = async () => {
    const s = await api("GET", "/api/status").catch(() => null);
    if (!s) return;
    wrap.textContent = "";
    if (!s.servers.length) wrap.append(h("div", { class: "card muted" }, "ยังไม่มีโปรไฟล์เซิร์ฟ กด ＋ ที่ Profiles เพื่อสร้าง"));
    for (const v of s.servers) {
      const q = v.query;
      wrap.append(h("div", { class: "card" },
        h("div", { class: "row" }, h("h3", {}, v.name), h("span", { class: "spacer" }),
          h("span", { class: "badge " + (v.running ? "ok" : "") }, v.running ? "Running" : "Stopped")),
        h("div", { class: "stat" }, q ? `${q.players} / ${q.max_players}` : v.running ? "starting…" : "-"),
        h("p", { class: "muted" }, q ? `${q.name} · ${q.map || "no mission"}` : `port ${v.port}`),
        h("p", { class: "muted" }, v.running ? `PID ${v.server_pid} · uptime ${fmtUptime(v.started)} · HC ${v.hc_running}` : ""),
        h("div", { class: "row" },
          v.running
            ? h("button", { class: "danger", onclick: press(v.id, "stop", "หยุดเซิร์ฟแล้ว") }, "Stop")
            : h("button", { class: "primary", onclick: press(v.id, "launch", "เปิดเซิร์ฟแล้ว") }, "Launch"),
          h("button", { onclick: () => go("profile:" + v.id) }, "Edit"))));
    }
    jobsBox.textContent = "";
    if (!s.jobs.length) jobsBox.append(h("p", { class: "muted" }, "ไม่มี"));
    for (const j of s.jobs) jobsBox.append(h("div", { class: "card row" }, h("span", {}, j.title), h("span", { class: "spacer" }), h("span", { class: "badge warn" }, j.status)));
  };
  every(5000, draw);
}

// ------------------------------------------------------------------ Steam Updater
async function pageSteam() {
  const root = main();
  const s = await api("GET", "/api/settings");
  if (root !== main()) return;
  s.steam_pass = "";
  let passTouched = false;
  const branchOpts = [["stable", "Stable"], ["creatordlc", "Creator DLC"], ["contact", "Contact"], ["profiling", "Performance / Profiling"], ["custom", "Custom beta…"]];
  const save = async () => {
    const body = { ...s }; if (!passTouched) delete body.steam_pass;
    const r = await api("PUT", "/api/settings", body); passTouched = false; return r;
  };
  // admins may start updates but only the owner can change these settings, so don't try to save for them
  const run = async (start) => {
    if (me.role === "owner" && !(await act(save))) return;
    con.c.attach(await act(start));
  };
  const guard = h("input", { placeholder: "Steam Guard code (ถ้ามี)" });
  const con = h("div");
  main().append(
    h("h2", {}, "Steam Updater"),
    section("Steam Login", s, [
      ["steam_user", "Steam Username", "text", { help: "บัญชีที่เป็นเจ้าของ Arma 3 (ต้องใช้โหลดม็อด Workshop)" }],
      ["steam_pass", "Steam Password", "password", { placeholder: s.has_steam_pass ? "•••••• (บันทึกไว้แล้ว — เว้นว่างเพื่อใช้ค่าเดิม)" : "", help: (IS_LINUX() ? "เข้ารหัสด้วยคีย์ใน data/secret.key" : "เข้ารหัสด้วย Windows DPAPI") + " · ปล่อยว่างได้ถ้าเคย login SteamCMD ไว้แล้ว" }],
    ], (p) => { if (p === "steam_pass") passTouched = true; }),
    section("Arma 3 Server", s, [
      ["steamcmd_dir", "SteamCMD Directory", "text", { wide: true }],
      ["arma_dir", "Arma 3 Server Install Directory", "text", { wide: true }],
      ["mod_staging_dir", "Mod Staging Directory", "text", { wide: true, help: "ม็อด Workshop จะถูกโหลดมาเก็บที่นี่ แล้วลิงก์ (junction) เข้าโฟลเดอร์เซิร์ฟ" }],
      ["branch", "Branch / Version", "select", { options: branchOpts }],
      ["custom_beta", "Custom beta name", "text"],
      ["custom_beta_password", "Custom beta password", "text"],
      ["validate", "Validate files", "bool"],
    ]),
    h("div", { class: "card row" },
      h("button", { onclick: () => act(save, "บันทึกแล้ว") }, "💾 Save settings"),
      h("button", { onclick: () => run(() => api("POST", "/api/steamcmd/install")) }, "Install SteamCMD"),
      h("span", { class: "spacer" }), guard,
      h("button", { onclick: () => run(() => api("POST", "/api/steam/login", { guard_code: guard.value })) }, "Test login"),
      h("button", { class: "primary", onclick: () => run(() => api("POST", "/api/server/update", { guard_code: guard.value })) }, "⬇ Install / Update Server")),
    con);
  con.c = jobConsole(con);
  const running = (await api("GET", "/api/jobs")).find((j) => j.status === "running");
  if (running) con.c.attach(running);
}

// ------------------------------------------------------------------ Mods
async function pageMods() {
  const con = h("div");
  const tableBox = h("div", { class: "card" });
  const selected = new Set();
  const addText = h("input", { placeholder: "Workshop ID หรือลิงก์ (หลายอันคั่นด้วยเว้นวรรค)" });
  const localPath = h("input", { placeholder: "D:\\mods\\@MyMod" });
  const presetFile = h("input", { type: "file", accept: ".html,.htm", class: "hidden" });
  const runJob = async (fn, msg) => { const r = await act(fn, msg); if (r && (r.job || r.id)) con.c.attach(r.job || r); load(); };
  const autoBox = h("div", { class: "card" });
  let autoDirty = false; const dirtyAuto = () => { autoDirty = true; };
  async function renderAuto() {
    const a = await api("GET", "/api/mods/auto-update").catch(() => null);
    if (!a) return;
    autoDirty = false;
    const form = { enabled: a.enabled, check_time: a.check_time, empty_minutes: a.empty_minutes, webhook: "" };
    const hookNote = a.has_webhook ? "ใช้ webhook ที่ตั้งไว้ในการ์ดนี้"
      : a.scoreboard_webhook ? "ยังไม่ได้ใส่ในการ์ดนี้ → ใช้ webhook เดียวกับหน้า 🏆 Scoreboard"
      : "⚠️ ยังไม่มี webhook: ใส่ลิงก์ในช่องนี้ (หรือที่หน้า 🏆 Scoreboard) ไม่งั้นจะไม่มีแจ้งเตือนเข้า Discord";
    let pend = null;
    const p = a.pending;
    if (p) {
      const srv = p.servers.map((s) => `${s.name} (${!s.running ? "ปิดอยู่" : s.players == null ? "ยังเช็กไม่ได้" : s.players + " คนออนไลน์"})`).join(", ");
      pend = h("div", { class: "row" },
        h("span", { class: "badge warn" }, p.stage === "downloading" ? "กำลังโหลดม็อด" : "รอเซิร์ฟว่างแล้วรีสตาร์ท"),
        h("span", {}, `${p.mods.join(", ")}${srv ? " · " + srv : ""}`), h("span", { class: "spacer" }),
        h("button", { class: "danger", onclick: async () => { if (confirm("ยกเลิกงานอัปเดตที่ค้าง? (ไฟล์ที่โหลดแล้วยังอยู่ กด ⟳ Update all ทีหลังได้)") && await act(() => api("POST", "/api/mods/auto-update/cancel"), "ยกเลิกแล้ว")) renderAuto(); } }, "ยกเลิก"));
    }
    autoBox.replaceChildren(h("h3", {}, "⏰ อัปเดตม็อดอัตโนมัติ"),
      h("p", { class: "muted" }, "เช็ก Steam Workshop วันละครั้งตามเวลาที่ตั้ง ถ้ามีม็อดอัปเดตจะโหลดให้ แล้วรอจนเซิร์ฟที่ใช้ม็อดนั้นไม่มีผู้เล่นออนไลน์ค่อยรีสตาร์ท พร้อมแจ้งเข้า Discord ว่าม็อดไหนอัปเดต · ม็อดที่ไม่มีเซิร์ฟไหนเปิดใช้อยู่จะติดตั้งทันทีโดยไม่ต้องรีสตาร์ท"),
      h("div", { class: "grid" },
        field(form, ["enabled", "เปิดอัปเดตอัตโนมัติทุกวัน", "bool", { wide: true }], dirtyAuto),
        field(form, ["check_time", "เวลาเช็ก (HH:MM เวลาเครื่องนี้)", "text", { placeholder: "05:00" }], dirtyAuto),
        field(form, ["empty_minutes", "เซิร์ฟต้องว่างต่อเนื่องกี่นาทีก่อนรีสตาร์ท", "number", { step: 1 }], dirtyAuto),
        field(form, ["webhook", "Discord webhook URL สำหรับแจ้งอัปเดตม็อด", "password", { wide: true,
          placeholder: a.has_webhook ? "•••••• ตั้งไว้แล้ว (เว้นว่าง = ใช้อันเดิม)" : "https://discord.com/api/webhooks/... (เว้นว่าง = ใช้ของหน้า Scoreboard)",
          help: hookNote + " · Discord: ตั้งค่าห้อง → Integrations → Webhooks → New Webhook → Copy Webhook URL" }], dirtyAuto)),
      h("div", { class: "row" },
        h("button", { class: "primary", onclick: async () => {
          const body = { ...form }; if (!body.webhook) delete body.webhook;
          if (await act(() => api("PUT", "/api/mods/auto-update", body), "บันทึกแล้ว")) renderAuto();
        } }, "💾 Save"),
        h("button", { onclick: async () => { if (await act(() => api("POST", "/api/mods/auto-update/run"), "เริ่มเช็กอัปเดตแล้ว ดูผลที่บรรทัดด้านล่าง")) setTimeout(() => { renderAuto(); load(); }, 4000); } }, "🔎 เช็กตอนนี้"),
        h("button", { onclick: () => act(() => api("POST", "/api/mods/auto-update/test"), "ส่งข้อความทดสอบเข้า Discord แล้ว") }, "🔔 ทดสอบแจ้งเตือน"),
        h("span", { class: "spacer" }),
        h("span", { class: "muted" }, a.last_check ? `เช็กล่าสุด ${fmtDate(a.last_check)}: ${a.last_result}` : "ยังไม่เคยเช็ก")),
      pend);
  }
  every(15000, () => { if (!autoDirty && !autoBox.contains(document.activeElement)) renderAuto(); });
  presetFile.onchange = async () => {
    const f = presetFile.files[0]; if (!f) return;
    const html = await f.text();
    await runJob(() => api("POST", "/api/mods/import-preset", { html }), (r) => r.warning || `นำเข้า ${r.ids.length} ม็อด`);
    presetFile.value = "";
  };
  main().append(h("h2", {}, "Arma Mods"),
    h("div", { class: "card" },
      h("div", { class: "row" }, addText, h("button", { class: "primary", onclick: () => runJob(() => api("POST", "/api/mods/steam", { text: addText.value }), (r) => r.warning || `เพิ่ม ${r.added.length} ม็อด`) }, "＋ Add Workshop mod")),
      h("div", { class: "row" }, localPath,
        h("button", { onclick: () => runJob(() => api("POST", "/api/mods/local", { path: localPath.value }), "เพิ่มม็อด local แล้ว") }, "📁 Add local mod"),
        h("button", { onclick: () => runJob(() => api("POST", "/api/mods/scan-local"), (r) => `เจอ ${r.added.length} ม็อด`) }, "Scan local folders")),
      h("div", { class: "row" },
        h("button", { onclick: () => presetFile.click() }, "📄 Import Launcher preset"), presetFile,
        h("button", { onclick: () => runJob(() => api("POST", "/api/mods/check-updates"), (r) => r.outdated.length ? `มีอัปเดต ${r.outdated.length} ม็อด` : "ทุกม็อดเป็นเวอร์ชันล่าสุด") }, "🕑 Check for updates"),
        h("button", { onclick: () => runJob(() => api("POST", "/api/mods/download", { all: true, outdated_only: true }), (r) => r.message || "เริ่มอัปเดต") }, "⟳ Update all"),
        h("span", { class: "spacer" }),
        h("button", { class: "danger", onclick: () => confirm("ลบม็อดที่ไม่มีโปรไฟล์ไหนใช้ (รวมไฟล์)?") && runJob(() => api("POST", "/api/mods/purge-unused"), (r) => `ลบ ${r.removed.length} ม็อด`) }, "🧹 Purge unused"),
        h("button", { class: "danger", onclick: () => confirm("ลบ Workshop mods ทั้งหมดแล้วโหลดใหม่?") && runJob(() => api("POST", "/api/mods/download", { all: true, purge: true }), "เริ่มโหลดใหม่ทั้งหมด") }, "☢ Purge & reinstall all"),
        h("button", { class: "danger", onclick: () => confirm("ลบม็อดทั้งหมด (รวมไฟล์ Workshop)?") && runJob(() => api("POST", "/api/mods/delete", { all: true }), "ลบทั้งหมดแล้ว") }, "🗑 Delete all"))),
    autoBox, tableBox, con);
  con.c = jobConsole(con);
  const statusCells = new Map(); // mod id -> { td, normal }
  let progJob = null;
  const LABEL = { queued: "รอคิว", downloading: "กำลังโหลด", downloaded: "โหลดเสร็จ · รอติดตั้ง", failed: "โหลดไม่สำเร็จ", skipped: "ไม่ได้โหลด" };
  function showProgress(items) {
    for (const [id, cell] of statusCells) {
      const p = items[id];
      cell.td.textContent = "";
      if (!p) { cell.td.append(cell.normal); continue; }
      const pct = p.state === "downloading" ? p.percent : p.state === "downloaded" ? 100 : 0;
      cell.td.append(h("div", { class: "prog-label" }, `${LABEL[p.state] || p.state}${p.state === "downloading" ? ` ${p.percent}%` : ""}`,
        p.state === "downloading" && p.total ? h("span", { class: "muted" }, ` / ${fmtSize(p.total)}`) : ""),
      (() => { const fill = h("div", { class: "prog-fill" }); fill.style.width = pct + "%"; // CSSOM, allowed by CSP
        return h("div", { class: "prog" + (p.state === "failed" ? " bad" : "") }, fill); })(),
      p.error ? h("div", { class: "help bad-text" }, p.error) : "");
    }
  }
  let reloadedFor = null;
  async function pollProgress() {
    const r = await api("GET", "/api/mods/progress").catch(() => null);
    if (!r || !r.job) { if (progJob) { progJob = null; await load(); } return; }
    if (r.job !== progJob) { progJob = r.job; if (r.status === "running" || r.status === "starting") con.c.attach({ id: r.job }); }
    if (r.status === "running" || r.status === "starting") return showProgress(r.items);
    // job finished: reload the table once (Installed / Up to date), then keep only failures highlighted
    if (reloadedFor !== r.job) { reloadedFor = r.job; await load(); }
    showProgress(Object.fromEntries(Object.entries(r.items).filter(([, p]) => p.state === "failed")));
  }
  every(2000, pollProgress);
  api("GET", "/api/jobs").then((js) => { const j = js.find((x) => x.status === "running"); if (j && !progJob) con.c.attach(j); }).catch(() => {});

  async function load() {
    statusCells.clear();
    const mods = await api("GET", "/api/mods").catch((e) => { toast(e.message, true); return []; });
    tableBox.textContent = "";
    for (const id of selected) if (!mods.some((m) => m.id === id)) selected.delete(id); // deleted meanwhile
    const selBar = h("div", { class: "row" },
      h("span", { class: "muted" }, `${mods.length} ม็อด`), h("span", { class: "spacer" }),
      h("button", { onclick: () => selected.size && runJob(() => api("POST", "/api/mods/download", { ids: [...selected] }), "เริ่มอัปเดต") }, "Update selected"),
      h("button", { onclick: () => selected.size && confirm("ลบแล้วโหลดใหม่ที่เลือก?") && runJob(() => api("POST", "/api/mods/download", { ids: [...selected], purge: true }), "เริ่มโหลดใหม่") }, "Purge & reinstall selected"),
      h("button", { class: "danger", onclick: () => selected.size && confirm(`ลบ ${selected.size} ม็อด?`) && runJob(() => api("POST", "/api/mods/delete", { ids: [...selected] }), "ลบแล้ว") }, "Delete selected"));
    const rows = mods.map((m) => {
      const cb = h("input", { type: "checkbox", checked: selected.has(m.id), onchange: (e) => e.target.checked ? selected.add(m.id) : selected.delete(m.id) });
      const status = !m.installed ? h("span", { class: "badge bad" }, "Not installed")
        : m.staged_ok ? h("span", { class: "badge warn" }, "โหลดแล้ว · ติดตั้งตอน Launch")
        : m.update_available ? h("span", { class: "badge warn" }, "Update available") : h("span", { class: "badge ok" }, "Up to date");
      const nameInput = h("input", { value: m.name, onchange: (e) => act(() => api("PUT", `/api/mods/${m.id}`, { name: e.target.value }), "เปลี่ยนชื่อแล้ว").then(load) });
      return h("tr", {},
        h("td", { class: "c" }, cb), h("td", {}, nameInput, h("div", { class: "help" }, m.folder)),
        h("td", {}, m.type === "steam" ? h("a", { href: `https://steamcommunity.com/sharedfiles/filedetails/?id=${m.id}`, target: "_blank", rel: "noopener" }, m.id) : h("span", { class: "muted", title: m.path }, "local")),
        (() => { const td = h("td", { class: "status-cell" }, status); statusCells.set(m.id, { td, normal: status }); return td; })(),
        h("td", {}, fmtSize(m.size)), h("td", {}, fmtDate(m.steam_updated || m.installed_updated)),
        h("td", { class: "c" }, m.keys.length ? `🔑 ${m.keys.length}` : h("span", { class: "warn" }, "no key")),
        h("td", { class: "c" }, m.used ? "✔" : ""));
    });
    tableBox.append(selBar, h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}), h("th", {}, "Name / folder"), h("th", {}, "ID"), h("th", {}, "Status"), h("th", {}, "Size"), h("th", {}, "Updated"), h("th", { class: "c" }, "Keys"), h("th", { class: "c" }, "Used"))),
      h("tbody", {}, rows))));
  }
  await load();
}

// ------------------------------------------------------------------ Profile editor
const SERVER_SECTIONS = [
  ["Server Options", [
    ["server.hostname", "Server Hostname", "text", { wide: true }], ["server.password", "Password", "password"],
    ["server.password_admin", "Admin Password", "password"], ["server.server_command_password", "Server Command Password", "password"],
    ["server.max_players", "Max Players", "number"], ["server.admins", "Admin Steam64 IDs (comma)", "text", { wide: true }],
    ["server.battleye", "BattlEye", "bool"], ["server.ranking", "Server Ranking (stats file)", "bool"]]],
  ["Network Settings", [
    ["server.loopback", "Loopback (LAN only)", "bool"], ["server.upnp", "UPNP", "bool"],
    ["server.disconnect_timeout", "Disconnect Timeout (5-90 s)", "number"], ["server.max_desync", "Max Desync", "number"],
    ["server.max_ping", "Max Ping", "number"], ["server.max_packet_loss", "Max Packet Loss", "number"],
    ["server.kick_slow_network", "Kick on slow network", "bool"], ["server.steam_protocol_max_data_size", "Steam Protocol Max Data Size", "number"],
    ["server.arma_units_timeout", "Arma Units Timeout (s)", "number"], ["server.mission_http_url", "Mission HTTP Download URL", "text", { wide: true }]]],
  ["AntiFlood", [
    ["server.antiflood_enabled", "Enable AntiFlood", "bool"], ["server.cycle_time", "Cycle Time", "number"],
    ["server.cycle_limit", "Cycle Limit", "number"], ["server.cycle_hard_limit", "Cycle Hard Limit", "number"],
    ["server.antiflood_kick", "Enable Kick (off = log only)", "bool"]]],
  ["Server Advanced", [
    ["server.allowed_file_patching", "Allow File Patching", "select", { options: [[0, "No Clients"], [1, "Headless only"], [2, "All Clients"]] }],
    ["server.verify_signatures", "Verify Signatures", "select", { options: [[2, "v2 (recommended)"], [0, "Off"]] }],
    ["server.kick_duplicate", "Kick duplicates", "bool"], ["server.log_objects_not_found", "Log Objects Not Found", "bool"],
    ["server.skip_description_parsing", "Skip Description Parsing", "bool"], ["server.ignore_mission_load_errors", "Ignore Mission Load Errors", "bool"],
    ["server.lobby_idle_timeout", "Lobby Idle Timeout", "number"], ["server.role_timeout", "Role Timeout", "number"],
    ["server.briefing_timeout", "Briefing Timeout", "number"], ["server.debriefing_timeout", "Debriefing Timeout", "number"],
    ["server.voting_timeout", "Voting Timeout", "number"], ["server.queue_size_log_g", "Queue Size LogG (0 = off)", "number"],
    ["server.required_build", "Required Build (0 = any)", "number"]]],
  ["VON", [["server.von_enabled", "VON On", "bool"], ["server.von_codec", "VoN Codec", "select", { options: [[0, "SPEEX"], [1, "OPUS"]] }], ["server.von_codec_quality", "Codec Quality (1-30)", "number"]]],
  ["Voting", [["server.voting_enabled", "Voting On", "bool"], ["server.vote_min_players", "Min Players", "number"], ["server.vote_threshold", "Vote Threshold (0-1)", "number"]]],
  ["Headless Clients", [["headless.enabled", "Headless Clients On", "bool"], ["headless.count", "Number of HCs (launched locally)", "number"],
    ["headless.headless_ips", "Headless IPs (comma)", "text"], ["headless.local_ips", "Local Client IPs (comma)", "text"]]],
  ["Permissions", [["server.drawing_in_map", "Enable drawing on map", "bool"], ["server.skip_lobby", "Skip Lobby", "bool"]]],
  ["Logging", [["server.netlog", "NetLog", "bool"], ["server.log_file", "Log File", "text"],
    ["server.timestamp_format", "Timestamp format", "select", { options: [["none", "none"], ["short", "short"], ["full", "full"]] }]]],
  ["MOTD", [["server.motd", "Message of the Day (1 line = 1 message)", "textarea"], ["server.motd_interval", "Delay between lines (s)", "number"]]],
  ["Event scripts", [
    ["server.on_user_connected", "onUserConnected", "text"], ["server.on_user_disconnected", "onUserDisconnected", "text"],
    ["server.on_user_kicked", "onUserKicked", "text"], ["server.double_id_detected", "doubleIdDetected", "text"],
    ["server.on_unsigned_data", "onUnsignedData", "text", { placeholder: "kick (_this select 0)" }],
    ["server.on_hacked_data", "onHackedData", "text", { placeholder: "kick (_this select 0)" }],
    ["server.on_different_data", "onDifferentData", "text"]]],
  ["Scripting / extra server.cfg lines", [["server.extra_config", "Appended as-is to server.cfg", "textarea", { rows: 5 }]]],
];
const PERF_SECTIONS = [
  ["Performance", [
    ["basic.language", "Server Language", "select", { options: ["English", "Czech", "French", "German", "Italian", "Polish", "Portuguese", "Russian", "Spanish", "Turkish", "Chinese", "Chinesesimp", "Japanese", "Korean"].map((x) => [x, x]) }],
    ["launch.max_mem", "Force Maximum Memory MB (0 = auto)", "number"], ["launch.cpu_count", "Force CPU Count (0 = auto)", "number"],
    ["launch.ex_threads", "exThreads (0 = auto, e.g. 7)", "number"], ["launch.limit_fps", "-limitFPS (0 = default)", "number"], ["launch.enable_ht", "Enable Hyper Threading", "bool"],
    ["launch.huge_pages", "-hugePages", "bool"], ["launch.load_mission_to_memory", "-loadMissionToMemory", "bool"],
    ["launch.enable_steam_logs", "-enableSteamLogs", "bool"], ["launch.no_logs", "-noLogs", "bool"],
    ["launch.be_path", "-bePath", "text"], ["launch.keys_folder", "-keysFolder", "text"],
    ["launch.extra_args", "Extra command line arguments", "text", { wide: true }]]],
  ["Bandwidth (basic.cfg)", [
    ["basic.max_msg_send", "MaxMsgSend", "number"], ["basic.max_size_guaranteed", "MaxSizeGuaranteed", "number"],
    ["basic.max_size_nonguaranteed", "MaxSizeNonguaranteed", "number"], ["basic.min_bandwidth", "MinBandwidth", "number"],
    ["basic.max_bandwidth", "MaxBandwidth", "number"], ["basic.min_error_to_send", "MinErrorToSend", "number"],
    ["basic.min_error_to_send_near", "MinErrorToSendNear", "number"], ["basic.max_custom_file_size", "MaxCustomFileSize (bytes)", "number"],
    ["basic.max_packet_size", "maxPacketSize", "number"],
    ["basic.terrain_grid", "terrainGrid", "number"], ["basic.view_distance", "viewDistance", "number"]]],
];
const DLCS = [["contact", "Contact"], ["gm", "Global Mobilization"], ["vn", "S.O.G. Prairie Fire"], ["csla", "CSLA Iron Curtain"],
  ["ws", "Western Sahara"], ["spe", "Spearhead 1944"], ["rf", "Reaction Forces"], ["ef", "Expeditionary Forces"]];
const lvl = (n) => [[0, "Off / Never"], [1, "On / Limited"], [2, "Always"]].slice(0, n);
const DIFFICULTY_FIELDS = [
  ["difficulty.reducedDamage", "Reduced damage", "select", { options: lvl(2) }], ["difficulty.groupIndicators", "Group indicators", "select", { options: lvl(3) }],
  ["difficulty.friendlyTags", "Friendly name tags", "select", { options: lvl(3) }], ["difficulty.enemyTags", "Enemy name tags", "select", { options: lvl(3) }],
  ["difficulty.detectedMines", "Detected mines", "select", { options: lvl(3) }], ["difficulty.commands", "Commands", "select", { options: lvl(3) }],
  ["difficulty.waypoints", "Waypoints", "select", { options: lvl(3) }], ["difficulty.tacticalPing", "Tactical ping", "select", { options: [[0, "Off"], [1, "3D"], [2, "Map"], [3, "3D + Map"]] }],
  ["difficulty.weaponInfo", "Weapon info", "select", { options: lvl(3) }], ["difficulty.stanceIndicator", "Stance indicator", "select", { options: lvl(3) }],
  ["difficulty.staminaBar", "Stamina bar", "select", { options: lvl(2) }], ["difficulty.weaponCrosshair", "Weapon crosshair", "select", { options: lvl(2) }],
  ["difficulty.visionAid", "Vision aid", "select", { options: lvl(2) }], ["difficulty.thirdPersonView", "3rd person view", "select", { options: [[0, "Off"], [1, "On"], [2, "Vehicles only"]] }],
  ["difficulty.cameraShake", "Camera shake", "select", { options: lvl(2) }], ["difficulty.scoreTable", "Score table", "select", { options: lvl(2) }],
  ["difficulty.deathMessages", "Killed by", "select", { options: lvl(2) }], ["difficulty.vonID", "VON ID", "select", { options: lvl(2) }],
  ["difficulty.mapContentFriendly", "Map: friendlies", "select", { options: lvl(2) }], ["difficulty.mapContentEnemy", "Map: enemies", "select", { options: lvl(2) }],
  ["difficulty.mapContentMines", "Map: mines", "select", { options: lvl(2) }], ["difficulty.autoReport", "Auto report", "select", { options: lvl(2) }],
  ["difficulty.multipleSaves", "Multiple saves", "select", { options: lvl(2) }],
  ["difficulty.ai_level_preset", "AI level preset", "select", { options: [[0, "Low"], [1, "Normal"], [2, "High"], [3, "Custom"]] }],
  ["difficulty.skill_ai", "AI skill (0-1)", "number"], ["difficulty.precision_ai", "AI precision (0-1)", "number"],
];

async function pageProfile(pid) {
  const root = main();
  let p;
  try { p = await api("GET", `/api/profiles/${pid}`); } catch (e) { toast(e.message, true); return root === main() && go("status"); }
  if (root !== main()) return;
  let dirty = false;
  const markDirty = () => { dirty = true; saveBtn.classList.add("primary"); };
  const runBadge = h("span", { class: "badge" }, "…");
  const saveBtn = h("button", { onclick: () => doSave() }, "💾 Save");
  const tabsBar = h("div", { class: "tabs" });
  let body = h("div");
  const nameInput = h("input", { value: p.name, oninput: (e) => { p.name = e.target.value; markDirty(); } });

  // Manual text (every profile imported from FASTER has it) is what the server reads. Saving carries form
  // changes over to it; whatever still differs from the form is listed here.
  const diffBox = h("div");
  function showDifferences(list) {
    diffBox.textContent = "";
    if (!list || !list.length) return;
    diffBox.append(h("div", { class: "card" }, h("h3", {}, `⚠️ ${list.length} ค่าในฟอร์มไม่ตรงกับที่เซิร์ฟใช้จริง`),
      h("p", { class: "help" }, "โปรไฟล์นี้ใช้ข้อความ manual edit (เช่น นำเข้าจาก FASTER) เซิร์ฟใช้ค่าในคอลัมน์ 'เซิร์ฟใช้' · ถ้าอยากใช้ค่าในฟอร์มให้กดปุ่ม · จากนี้ไปแก้ฟอร์มแล้ว Save จะมีผลทันที"),
      h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "ค่า"), h("th", {}, "เซิร์ฟใช้"), h("th", {}, "ฟอร์ม"), h("th", {}))),
        h("tbody", {}, list.map((d) => h("tr", {}, h("td", {}, d.name), h("td", {}, d.used), h("td", {}, d.form),
          h("td", {}, h("button", { class: "tiny", onclick: async () => {
            if (dirty && !(await doSave())) return;
            const r = await act(() => api("POST", `/api/profiles/${pid}/take-form`, { panel: d.panel, key: d.key }), "ใช้ค่าจากฟอร์มแล้ว (มีผลเมื่อเปิดเซิร์ฟครั้งหน้า)");
            if (r) { Object.assign(p.manual, r.manual); showDifferences(r.differences); if (tab === "output") showTab("output"); }
          } }, "ใช้ค่าในฟอร์ม")))))))));
  }
  async function doSave(redraw = true) {
    dirty = false; // set again if something is typed while this is being saved
    const r = await act(() => api("POST", `/api/profiles/${pid}/save`, { profile: p }), (r) => `บันทึกไฟล์ config ไว้ที่ ${r.dir}`);
    if (!r) markDirty();
    else {
      if (!dirty) saveBtn.classList.remove("primary");
      refreshProfileLinks();
      Object.assign(p.manual, r.manual); showDifferences(r.preview.differences);
      if (redraw && tab === "output") showTab("output");
    }
    return !!r;
  }
  const header = h("div", { class: "card" },
    h("div", { class: "row" }, h("label", {}, "Profile Name", nameInput), h("span", { class: "spacer" }), runBadge),
    h("div", { class: "row" }, saveBtn,
      h("button", { class: "primary", onclick: async () => { if (dirty && !confirm("ยังไม่ได้ Save — เปิดด้วยไฟล์ config เดิม?")) return; await act(() => api("POST", `/api/profiles/${pid}/launch`), "เปิดเซิร์ฟแล้ว"); refreshProfileLinks(); } }, "▶ Launch"),
      h("button", { class: "danger", onclick: async () => { await act(() => api("POST", `/api/profiles/${pid}/stop`), "หยุดเซิร์ฟแล้ว"); refreshProfileLinks(); } }, "■ Stop"),
      h("button", { onclick: async () => { const r = await act(() => api("GET", `/api/profiles/${pid}/preview`)); if (r) { if (await copyText(r.command_line)) toast("คัดลอก command line แล้ว"); else toast("เบราว์เซอร์ไม่ให้คัดลอก ดู command line ได้ในแท็บ Config files", true); } } }, "📋 Copy command line"),
      h("span", { class: "spacer" }),
      h("button", { onclick: async () => { const n = prompt("ชื่อโปรไฟล์ใหม่", p.name + " (copy)"); if (!n) return; const c = await act(() => api("POST", "/api/profiles", { name: n, copy_from: pid })); if (c) { await refreshProfileLinks(); go("profile:" + c.id); } } }, "Clone"),
      h("button", { class: "danger", onclick: async () => { if (!confirm(`ลบโปรไฟล์ ${p.name}?`)) return; if (await act(() => api("DELETE", `/api/profiles/${pid}`), "ลบแล้ว")) { await refreshProfileLinks(); go("status"); } } }, "Delete")));
  main().append(h("h2", {}, "Profile: " + p.name), header, diffBox, tabsBar, body);
  api("GET", `/api/profiles/${pid}/preview`).then((r) => showDifferences(r.differences)).catch(() => {});
  every(5000, async () => {
    const st = (await api("GET", "/api/status").catch(() => ({ servers: [] }))).servers.find((x) => x.id === pid);
    runBadge.textContent = st && st.running ? `Running · ${st.query ? st.query.players + "/" + st.query.max_players : "starting"}` : "Stopped";
    runBadge.className = "badge " + (st && st.running ? "ok" : "");
  });

  const TABS = { profile: "Profile", mods: "Mods", missions: "Missions", server: "Server", performance: "Performance", output: "Config files", rpt: "Server log (RPT)" };
  let tab = "profile";
  for (const [k, label] of Object.entries(TABS)) tabsBar.append(h("button", { "data-tab": k, onclick: () => showTab(k) }, label));

  async function showTab(t) {
    tab = t;
    const fresh = h("div"); body.replaceWith(fresh); body = fresh;
    tabsBar.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.tab === t));
    if (t === "profile") {
      body.append(section("Profile", p, [
        ["executable", "Server File", "select", { options: IS_LINUX() ? [["arma3server_x64", "arma3server_x64"], ["arma3server", "arma3server (32-bit)"]] : [["arma3server_x64.exe", "arma3server_x64.exe"], ["arma3server.exe", "arma3server.exe (32-bit)"], ["arma3serverprofiling_x64.exe", "arma3serverprofiling_x64.exe"]] }],
        ["port", "Port", "number", { help: "เปิด UDP port นี้ถึง +4 ที่ firewall/router (เช่น 2302-2306)" }],
      ], markDirty), h("div", { class: "card" }, h("h3", {}, "Creator DLC"),
        h("p", { class: "help" }, "โหลดใน -mod ก่อนม็อด · ต้องเลือก Branch เป็น Creator DLC ที่หน้า Steam Updater แล้วติดตั้งก่อน"),
        h("div", { class: "grid" }, DLCS.map(([id, label]) => h("label", { class: "check" }, h("input", { type: "checkbox",
          checked: p.launch.dlc.includes(id), onchange: (e) => {
            p.launch.dlc = p.launch.dlc.filter((x) => x !== id).concat(e.target.checked ? [id] : []); markDirty();
          } }), label)))));
    } else if (t === "mods") {
      await modsTab();
    } else if (t === "missions") {
      await missionsTab();
    } else if (t === "server") {
      SERVER_SECTIONS.forEach(([title, f]) => body.append(section(title, p, f, markDirty)));
    } else if (t === "performance") {
      PERF_SECTIONS.forEach(([title, f]) => body.append(section(title, p, f, markDirty)));
    } else if (t === "output") {
      await outputTab();
    } else if (t === "rpt") {
      rptTab();
    }
  }

  async function modsTab() {
    const here = body;
    const all = await api("GET", "/api/mods");
    if (here !== body) return;
    const byId = Object.fromEntries(all.map((m) => [m.id, m]));
    const box = h("div", { class: "card" });
    body.append(box);
    const render = () => {
      box.textContent = "";
      const inProfile = p.mods.filter((e) => byId[e.id]);
      const others = all.filter((m) => !p.mods.some((e) => e.id === m.id));
      const gone = p.mods.filter((e) => !byId[e.id]);
      const count = { c: 0, s: 0, hc: 0, o: 0 };
      inProfile.forEach((e) => { count.c += !!e.client; count.s += !!e.server; count.hc += !!e.hc; count.o += !!e.opt; });
      const toggle = (id, key, val) => {
        let e = p.mods.find((x) => x.id === id);
        if (!e) { e = { id, client: false, server: false, hc: false, opt: false }; p.mods.push(e); }
        e[key] = val;
        if (key === "client" && val) { e.server = false; e.opt = false; }
        if ((key === "server" || key === "opt") && val) e.client = false;
        if (!e.client && !e.server && !e.hc && !e.opt) p.mods = p.mods.filter((x) => x.id !== id);
        markDirty(); render();
      };
      const move = (i, d) => { const j = i + d; if (j < 0 || j >= p.mods.length) return; [p.mods[i], p.mods[j]] = [p.mods[j], p.mods[i]]; markDirty(); render(); };
      const row = (m, e, i) => h("tr", { class: e ? "" : "off" },
        h("td", { class: "c" }, e ? h("span", {}, h("button", { class: "tiny", onclick: () => move(i, -1) }, "▲"), h("button", { class: "tiny", onclick: () => move(i, 1) }, "▼")) : ""),
        h("td", {}, m.name, m.installed ? "" : h("span", { class: "badge bad" }, " not installed")),
        h("td", { class: "muted" }, m.type === "steam" ? m.id : "local"),
        ...["client", "server", "hc", "opt"].map((k) => h("td", { class: "c" }, h("input", { type: "checkbox", checked: e && e[k], onchange: (ev) => toggle(m.id, k, ev.target.checked) }))));
      if (gone.length) box.append(h("div", { class: "row" },
        h("span", { class: "badge bad" }, "ถูกลบจากคลังม็อดแล้ว"), h("span", {}, gone.map((e) => e.id).join(", ")), h("span", { class: "spacer" }),
        h("button", { onclick: () => { p.mods = p.mods.filter((e) => byId[e.id]); markDirty(); render(); } }, "เอาออกจากโปรไฟล์")));
      box.append(
        h("div", { class: "row" }, h("h3", {}, "Mods"), h("span", { class: "spacer" }),
          h("span", { class: "muted" }, `Server+Client ${count.c} · Server only ${count.s} · HC ${count.hc} · Optional ${count.o}`)),
        h("div", { class: "row" },
          h("button", { onclick: () => act(() => api("POST", `/api/profiles/${pid}/keys/copy`), (r) => `คัดลอก ${r.copied.length} key ไปที่ keys/`) }, "🔑 Copy Mods keys"),
          h("button", { class: "danger", onclick: () => confirm("ลบทุก .bikey ยกเว้น a3.bikey?") && act(() => api("POST", "/api/keys/clear"), (r) => `ลบ ${r.removed.length} key`) }, "Clear Keys"),
          h("span", { class: "muted" }, "กด Launch แล้วจะคัดลอก key ให้เอง (เมื่อเปิด verifySignatures)"),
          h("label", { class: "check" }, "Import Launcher preset →", h("input", { type: "file", accept: ".html", onchange: async (ev) => {
            const f = ev.target.files[0]; if (!f) return;
            if (!confirm("ใช้รายการ Server + Client ตาม preset นี้? ม็อด Server + Client เดิมที่ไม่อยู่ใน preset จะถูกเอาติ๊กออก (Server only / HC / Optional ยังอยู่)")) { ev.target.value = ""; return; }
            if (dirty && !(await doSave())) return;
            const html = await f.text();
            await act(() => api("POST", "/api/mods/import-preset", { html, profile_id: pid }), (r) => `นำเข้า ${r.ids.length} ม็อดเข้าโปรไฟล์` + (r.warning ? " · " + r.warning : r.job ? " (กำลังโหลดม็อดใหม่ในหน้า Arma Mods)" : ""));
            p = await api("GET", `/api/profiles/${pid}`); render();
          } }))),
        h("p", { class: "help" }, "Server+Client = -mod (ผู้เล่นต้องมี) · Server only = -serverMod · HC = โหลดใน Headless Client · Optional = ไม่โหลด แต่ copy key ให้ผู้เล่นใช้ได้ · ลำดับ ▲▼ = load order"),
        h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Order"), h("th", {}, "Name"), h("th", {}, "ID"), h("th", { class: "c" }, "Server + Client"), h("th", { class: "c" }, "Server only"), h("th", { class: "c" }, "HC"), h("th", { class: "c" }, "Optional"))),
          h("tbody", {}, inProfile.map((e) => row(byId[e.id], e, p.mods.indexOf(e))), others.map((m) => row(m, null, -1))))));
    };
    render();
  }

  async function missionsTab() {
    const here = body;
    const available = await api("GET", "/api/missions").catch(() => []);
    if (here !== body) return;
    body.append(section("Mission settings", p, [
      ["missions.override", "Mission Override (no class Missions, use admin #missions)", "bool"],
      ["missions.difficulty_preset", "Difficulty Preset (forcedDifficulty)", "select", { options: [["Recruit", "Recruit"], ["Regular", "Regular"], ["Veteran", "Veteran"], ["Custom", "Custom"]] }],
      ["missions.persistent", "Persistent Battlefield", "bool"], ["missions.auto_init", "AutoInit (needs Persistent)", "bool"],
      ["missions.auto_select", "AutoSelect mission", "bool"], ["missions.random_order", "Random Order", "bool"],
    ], markDirty));
    const listBox = h("div", { class: "card" });
    body.append(listBox);
    // FASTER and the Launcher write "Op%20Name.Altis" for a file called "Op Name.Altis"
    const plain = (x) => { try { return decodeURIComponent(x).toLowerCase(); } catch { return x.toLowerCase(); } };
    const same = (a, b) => plain(a) === plain(b);
    const renderList = () => {
      listBox.textContent = "";
      const chosen = p.missions.list;
      listBox.append(h("div", { class: "row" }, h("h3", {}, "Missions (mpmissions)"), h("span", { class: "spacer" }),
        h("button", { onclick: () => { p.missions.list = available.map((t) => ({ template: t, difficulty: "", enabled: true })); markDirty(); renderList(); } }, "เลือกทั้งหมด"),
        h("button", { onclick: () => { p.missions.list = []; markDirty(); renderList(); } }, "ล้าง")));
      if (!available.length) listBox.append(h("p", { class: "muted" }, "ไม่พบไฟล์ .pbo ใน <Arma dir>\\mpmissions"));
      const gone = chosen.filter((x) => !available.some((t) => same(t, x.template)));
      if (gone.length) listBox.append(h("div", { class: "row" },
        h("span", { class: "badge bad" }, "เลือกไว้แต่ไม่พบไฟล์"), h("span", {}, gone.map((x) => x.template).join(", ")), h("span", { class: "spacer" }),
        h("button", { onclick: () => { p.missions.list = chosen.filter((x) => !gone.includes(x)); markDirty(); renderList(); } }, "เอาออก")));
      listBox.append(h("table", {}, h("tbody", {}, available.map((t) => {
        const e = chosen.find((x) => same(t, x.template));
        return h("tr", { class: e ? "" : "off" },
          h("td", { class: "c" }, h("input", { type: "checkbox", checked: !!e, onchange: (ev) => {
            if (ev.target.checked) p.missions.list.push({ template: t, difficulty: "", enabled: true });
            else p.missions.list = p.missions.list.filter((x) => !same(t, x.template));
            markDirty(); renderList();
          } })),
          h("td", {}, t),
          h("td", {}, e ? h("select", { onchange: (ev) => { e.difficulty = ev.target.value; markDirty(); } },
            ["", "Recruit", "Regular", "Veteran", "Custom"].map((d) => h("option", { value: d, selected: d === (e.difficulty || "") ? "selected" : null }, d || "(preset)"))) : ""));
      }))));
    };
    renderList();
    body.append(section("Custom Difficulty (Arma3Profile)", p, DIFFICULTY_FIELDS, markDirty));
  }

  async function outputTab() {
    const here = body;
    if (dirty) await doSave(false);
    const r = await api("GET", `/api/profiles/${pid}/preview`);
    if (here !== body) return;
    const panel = (key, title) => {
      const ta = h("textarea", { value: r[key], spellcheck: "false" });
      ta.readOnly = !r.manual[key];
      const cb = h("input", { type: "checkbox", checked: r.manual[key], onchange: (e) => {
        p.manual[key] = e.target.checked ? ta.value : null; ta.readOnly = !e.target.checked; markDirty();
      } });
      ta.addEventListener("input", () => { if (!ta.readOnly) { p.manual[key] = ta.value; markDirty(); } });
      return h("div", { class: "card" }, h("div", { class: "row" }, h("h3", {}, title), h("span", { class: "spacer" }),
        h("label", { class: "check row" }, cb, "แก้เอง (manual edit)")), ta);
    };
    body.append(h("div", { class: "card" }, h("h3", {}, "Command line"), h("div", { class: "cmd" }, r.command_line)),
      h("div", { class: "outputs" }, panel("server_cfg", "server.cfg"), panel("basic_cfg", "basic.cfg"), panel("arma3profile", "server.Arma3Profile")),
      h("p", { class: "help" }, "ถ้าติ๊ก manual edit เซิร์ฟจะใช้ข้อความในช่องนั้น · แก้ค่าในฟอร์มแล้วกด Save ระบบจะแก้เฉพาะบรรทัดของค่านั้นในข้อความให้ ส่วนอื่นคงเดิม · มิชชั่นใช้ตามที่เลือกในแท็บ Missions เสมอ"));
  }

  function rptTab() {
    const box = h("div", { class: "console tall" });
    const name = h("span", { class: "muted" });
    body.append(h("div", { class: "card" }, h("div", { class: "row" }, h("h3", {}, "RPT"), h("span", { class: "spacer" }), name), box));
    let offset = -1, file = "";
    const here = body;
    every(2000, async () => {
      if (here !== body) return;
      const r = await api("GET", `/api/profiles/${pid}/rpt?offset=${offset}&file=${encodeURIComponent(file)}`).catch(() => null);
      if (!r) return;
      if (!r.file) { name.textContent = "ยังไม่มีไฟล์ RPT (เปิดเซิร์ฟก่อน)"; return; }
      if (file && r.file !== file) box.textContent = "";
      file = name.textContent = r.file;
      const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
      if (r.text) box.append(r.text);
      if (box.textContent.length > 400000) box.textContent = box.textContent.slice(-200000);
      offset = r.offset;
      if (atBottom) box.scrollTop = box.scrollHeight;
    });
  }

  showTab("profile");
}

// ------------------------------------------------------------------ Logs & Settings
function pageLogs() {
  const box = h("div", { class: "console tall" });
  main().append(h("h2", {}, "Arma Forge log"), box);
  let since = 0;
  every(2000, async () => {
    const lines = await api("GET", `/api/log?since=${since}`).catch(() => []);
    for (const l of lines) { box.append(l.text + "\n"); since = l.seq; }
    if (lines.length) box.scrollTop = box.scrollHeight;
  });
}

// ------------------------------------------------------------------ Settings > Web access (owner)
function webAccessCard() {
  const box = h("div", { class: "card" }, h("h3", {}, "Web access"), h("p", { class: "muted" }, "กำลังโหลด…"));
  (async () => {
    const w = await api("GET", "/api/web");
    const st = { port: w.port, host: w.host, hosts: (w.public_hosts || []).join("\n") };
    const keyOut = h("p", { class: "help" });
    const badge = h("span", { class: "badge" + (w.api_key ? " ok" : "") }, w.api_key ? "มีคีย์แล้ว" : "ยังไม่มีคีย์");
    box.textContent = "";
    box.append(h("h3", {}, "Web access (พอร์ตและที่อยู่เว็บ)"),
      h("div", { class: "grid" },
        field(st, ["port", "Web port", "number", { step: 1, help: `ตอนนี้รันที่พอร์ต ${w.running_port} · เปลี่ยนแล้วต้องรีสตาร์ตเว็บ และเปิดพอร์ตใหม่ที่ไฟร์วอลล์` }]),
        field(st, ["host", "Listen address", "select", { options: [
          ["0.0.0.0", "0.0.0.0: เข้าได้ผ่าน IP ของเครื่อง (VPS / LAN)"],
          ["127.0.0.1", "127.0.0.1: เฉพาะเครื่องนี้ (ใช้กับ tunnel / reverse proxy)"],
          ["::", "::: IPv6 และ IPv4"]], help: `ตอนนี้ฟังที่ ${w.running_host}` }]),
        field(st, ["hosts", "Public address: โดเมน หรือ IP:พอร์ต ที่คนใช้เข้าเว็บ (บรรทัดละ 1)", "textarea", { rows: 3,
          help: "ใช้ตรวจที่อยู่ตอนล็อกอินด้วย Steam · ถ้าเข้าผ่านโดเมน, reverse proxy หรือ tunnel ต้องใส่โดเมนนั้น · เข้าผ่าน IP ของเครื่องตรงๆ ไม่ต้องใส่" }])),
      h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
        const r = await act(() => api("PUT", "/api/web", { port: st.port, host: st.host, public_hosts: st.hosts }));
        if (r) toast(r.restart_needed ? "บันทึกแล้ว: พอร์ต/address ใหม่มีผลหลังรีสตาร์ตเว็บ" : "บันทึกแล้ว");
      } }, "💾 Save web access")),
      h("h3", {}, "Public API key (สำหรับบอทที่อยู่คนละเครื่อง)"),
      h("p", { class: "help" }, "/api/public/servers และ /api/public/active-mods เรียกจากเครื่องนี้ได้โดยไม่ต้องใช้คีย์ · ถ้าบอทอยู่เครื่องอื่น ให้ส่ง header  Authorization: Bearer <key>"),
      h("div", { class: "row" }, badge,
        h("button", { onclick: async () => {
          if (w.api_key && !confirm("สร้างคีย์ใหม่? คีย์เก่าจะใช้ไม่ได้ทันที")) return;
          const r = await act(() => api("POST", "/api/web/api-key"));
          if (r) { keyOut.textContent = "คีย์ใหม่ (แสดงครั้งเดียว คัดลอกเก็บไว้): " + r.key; w.api_key = true; badge.textContent = "มีคีย์แล้ว"; badge.className = "badge ok"; }
        } }, "สร้างคีย์ใหม่"),
        h("button", { class: "danger", onclick: async () => {
          if (!confirm("ยกเลิกคีย์? บอทที่อยู่เครื่องอื่นจะดึงข้อมูลไม่ได้")) return;
          if (await act(() => api("DELETE", "/api/web/api-key"), "ยกเลิกคีย์แล้ว")) { keyOut.textContent = ""; w.api_key = false; badge.textContent = "ยังไม่มีคีย์"; badge.className = "badge"; }
        } }, "ยกเลิกคีย์")),
      keyOut);
  })().catch((e) => { box.textContent = ""; box.append(h("h3", {}, "Web access"), h("p", { class: "error" }, e.message)); });
  return box;
}

// ------------------------------------------------------------------ Arma Forge self-update
function updateCard() {
  const box = h("div", { class: "card" }, h("h3", {}, "อัปเดต Arma Forge"), h("p", { class: "muted" }, "กำลังโหลด…"));
  const short = (x) => x ? x.slice(0, 7) : "ไม่ทราบ";
  async function waitBack() {
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 3000));
      try { await api("GET", "/api/selfupdate"); location.reload(); return; } catch { /* still restarting */ }
    }
    toast("Arma Forge ยังไม่กลับมา ดู data\\service.log หรือเปิด start.bat ใหม่", true);
  }
  function render(u) {
    const r = u.result || {};
    const kids = [h("h3", {}, "อัปเดต Arma Forge"),
      h("p", { class: "muted" }, `ดึงจาก github.com/${u.repo} เท่านั้น · ติดตั้งแบบ ${u.kind === "git" ? "git" : "zip"} · เวอร์ชันที่ใช้อยู่ ${short(u.local)}`)];
    if (u.error) kids.push(h("p", { class: "error" }, u.error));
    if (!u.checked) kids.push(h("p", {}, "ยังไม่ได้เช็ก"));
    else if (r.status === "up_to_date") kids.push(h("p", {}, "✅ เป็นเวอร์ชันล่าสุดแล้ว"));
    else if (r.status === "local_newer" || r.status === "diverged") kids.push(h("p", {}, "เครื่องนี้มีคอมมิตที่ยังไม่ได้ push ขึ้น GitHub จึงไม่อัปเดตทับให้"));
    else if (r.status === "update") {
      kids.push(h("p", {}, `🆕 มีเวอร์ชันใหม่ ${short(r.remote)}` + (r.behind ? ` (ใหม่กว่า ${r.behind} คอมมิต)` : "") + ` · ${r.remote_message || ""}`));
      if (r.changes && r.changes.length) kids.push(h("ul", {}, r.changes.map((c) => h("li", {}, c))));
      if (r.launcher_changed && r.launcher_changed.length)
        kids.push(h("p", { class: "muted" }, "อัปเดตนี้แก้ไฟล์ " + r.launcher_changed.join(", ") + " ด้วย ต้องอัปเดตเองโดยปิด Arma Forge ก่อน"));
      else if (me.role === "owner") kids.push(h("div", { class: "row" }, h("button", { class: "primary", onclick: async (e) => {
        if (!confirm(`อัปเดต Arma Forge เป็น ${short(r.remote)} แล้วรีสตาร์ทหน้าแผงนี้? เซิร์ฟ Arma ที่รันอยู่จะไม่ถูกปิด`)) return;
        e.target.disabled = true;
        const res = await act(() => api("POST", "/api/selfupdate/apply", { sha: r.remote }), "อัปเดตแล้ว กำลังรีสตาร์ท…");
        if (res) waitBack(); else e.target.disabled = false;
      } }, "⬇ อัปเดตเลย")));
    }
    if (u.checked) kids.push(h("p", { class: "help" }, "เช็กล่าสุด " + fmtDate(u.checked)));
    if (me.role === "owner") kids.push(h("div", { class: "row" }, h("button", { onclick: async (e) => {
      e.target.disabled = true;
      const n = await act(() => api("POST", "/api/selfupdate/check"));
      e.target.disabled = false;
      if (n) render(n);
    } }, "🔄 เช็กอัปเดตตอนนี้")));
    else kids.push(h("p", { class: "help" }, "เฉพาะเจ้าของเท่านั้นที่เช็กและกดอัปเดตได้"));
    box.replaceChildren(...kids);
  }
  api("GET", "/api/selfupdate").then(render).catch((e) => box.replaceChildren(h("h3", {}, "อัปเดต Arma Forge"), h("p", { class: "error" }, e.message)));
  return box;
}

async function pageSettings() {
  const root = main();
  const s = await api("GET", "/api/settings");
  const folders = { text: (s.local_mod_folders || []).join("\n") };
  const found = await api("GET", "/api/import/faster").catch(() => ({}));
  if (root !== main()) return;
  const imp = { path: found.path || "", overwrite: false };
  main().append(h("h2", {}, "Settings"),
    me.role === "owner" ? webAccessCard() : null,
    h("div", { class: "card" }, h("h3", {}, "Import from FASTER (desktop app)"),
      h("p", { class: "muted" }, "ดึงโปรไฟล์เซิร์ฟ, รายการม็อด และ path จาก FASTER มาใช้ต่อ — ไม่โหลดม็อดใหม่ ไม่ย้ายไฟล์ · รหัส Steam ต้องใส่ใหม่ในหน้า Steam Updater"),
      h("div", { class: "grid" }, field(imp, ["path", "FASTER user.config", "text", { wide: true }]),
        field(imp, ["overwrite", "เขียนทับโปรไฟล์ที่นำเข้าไปแล้ว", "bool"])),
      h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
        const r = await act(() => api("POST", "/api/import/faster", imp),
          (r) => `นำเข้าแล้ว: ${r.mods_added} ม็อด, โปรไฟล์ ${r.profiles_imported.length}` + (r.profiles_skipped.length ? ` (ข้าม ${r.profiles_skipped.length} ที่มีอยู่แล้ว)` : ""));
        if (r) refreshProfileLinks();
      } }, "⇪ Import"))),
    section("Mods", s, [["check_mod_updates_on_start", "Check for mod updates when Arma Forge starts", "bool", { wide: true }]]),
    section("Local mod folders", folders, [["text", "โฟลเดอร์ที่มี @mod (1 บรรทัดต่อ 1 โฟลเดอร์) — ใช้กับปุ่ม Scan local folders", "textarea"]]),
    h("div", { class: "card row" }, h("button", { class: "primary", onclick: () => act(() => api("PUT", "/api/settings", {
      check_mod_updates_on_start: s.check_mod_updates_on_start,
      local_mod_folders: folders.text.split("\n").map((x) => x.trim()).filter(Boolean),
    }), "บันทึกแล้ว") }, "💾 Save")),
    updateCard(),
    h("div", { class: "card" }, h("h3", {}, "About"),
      h("p", {}, "Arma Forge 0.1 — Arma 3 server manager for Windows and Linux · ทำโดย Arawan Special Force (A.W.S.F.) · ทำตามแนวทางของ FASTER (Foxlider/FASTER, GPL-3.0)"),
      h("p", { class: "muted" }, `HTTPS ตั้งได้ที่ data/web.json (certfile/keyfile) หรือใช้ reverse proxy · ตั้งรหัสเจ้าของใหม่ทางคอนโซลด้วย ${SETUP_PW()}`)));
}

// ------------------------------------------------------------------ Discord scoreboard
const SB_STATUS = (s) => s === "posted" ? "ส่งแล้ว" : s === "new" ? "ใหม่" :
  s.startsWith("skipped") ? "ข้าม" + s.slice(8) : s.startsWith("covered") ? "ไม่ต้องส่ง" + s.slice(8) :
  s.startsWith("error") ? "ส่งไม่สำเร็จ" + s.slice(6) : s;

async function pageScoreboard() {
  const root = main();
  const s = await api("GET", "/api/scoreboard");
  if (root !== main()) return;
  const form = { enabled: s.enabled, webhook: "", recordings_dir: s.recordings_dir,
    min_players: s.min_players, min_minutes: s.min_minutes };
  const logBox = h("div", {}), ocapBox = h("div", {});
  const sendBtn = (it) => h("button", { onclick: async (e) => {
    e.target.disabled = true;
    const r = await act(() => api("POST", "/api/scoreboard/post", { key: it.key }), "ส่งเข้า Discord แล้ว");
    e.target.disabled = false;
    if (r) render(await api("GET", "/api/scoreboard"));
  } }, "📤 ส่งเข้า Discord");
  const status = (it) => h("td", { class: it.status.startsWith("error") ? "bad-text" : null }, SB_STATUS(it.status));
  function render(d) {
    logBox.replaceChildren(d.sessions.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "เซิร์ฟ"), h("th", {}, "มิชชั่น"), h("th", {}, "จบเมื่อ"), h("th", {}, "ผู้เล่น"), h("th", {}, "สถานะ"), h("th", {}, ""))),
      h("tbody", {}, d.sessions.map((it) => h("tr", {},
        h("td", {}, it.server), h("td", {}, it.mission),
        h("td", {}, (it.finished ? it.finished + " · " : "") + new Date(it.mtime * 1000).toLocaleDateString()),
        h("td", {}, String(it.players)), status(it), h("td", {}, sendBtn(it)))))))
      : h("p", { class: "muted" }, "ยังไม่พบสกอร์บอร์ดใน server_console_*.log ของเซิร์ฟไหนเลย"));
    ocapBox.replaceChildren(d.files.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "มิชชั่น (OCAP)"), h("th", {}, "เวลา"), h("th", {}, "สถานะ"), h("th", {}, ""))),
      h("tbody", {}, d.files.map((it) => h("tr", {},
        h("td", { title: it.name }, it.mission), h("td", {}, fmtDate(it.mtime)), status(it), h("td", {}, sendBtn(it)))))))
      : h("p", { class: "muted" }, d.dir_exists ? "ยังไม่มีไฟล์ recording" : `ไม่พบโฟลเดอร์ ${d.effective_dir || "(ยังไม่ได้ตั้ง Arma dir)"}`));
  }
  render(s);
  main().append(h("h2", {}, "🏆 Discord Scoreboard"),
    h("div", { class: "card" },
      h("p", { class: "muted" }, "พอมิชชั่นจบ (end scenario) เซิร์ฟจะเขียนสกอร์บอร์ดลง server_console_*.log ในโฟลเดอร์ของเซิร์ฟนั้น — เว็บจะอ่านแล้วส่งเข้าห้อง Discord ผ่าน webhook พร้อมชื่อเซิร์ฟ · ถ้ามิชชั่นจบไม่ได้และไม่มีสกอร์ใน log จะใช้ไฟล์ OCAP แทน (เฉพาะเซิร์ฟที่เปิดม็อด OCAP) · ของเก่าไม่ส่งซ้ำ"),
      h("div", { class: "grid" },
        field(form, ["enabled", "ส่งสกอร์บอร์ดอัตโนมัติเมื่อจบมิชชั่น", "bool", { wide: true }]),
        field(form, ["webhook", "Discord webhook URL", "password", { wide: true,
          placeholder: s.has_webhook ? "•••••• ตั้งไว้แล้ว (เว้นว่าง = ใช้อันเดิม)" : "https://discord.com/api/webhooks/...",
          help: "Discord: ตั้งค่าห้อง → Integrations → Webhooks → New Webhook → Copy Webhook URL · เก็บแบบเข้ารหัส ไม่แสดงกลับในหน้าเว็บ" }]),
        field(form, ["min_players", "ส่งเมื่อมีผู้เล่นอย่างน้อย (คน)", "number", { step: 1 }]),
        field(form, ["min_minutes", "ข้ามมิชชั่นที่สั้นกว่า (นาที)", "number", { step: 1 }]),
        field(form, ["recordings_dir", "โฟลเดอร์ recordings ของ OCAP", "text", { wide: true, placeholder: s.effective_dir, help: "เว้นว่าง = ใช้ <Arma dir>\\recordings" }])),
      h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
        const body = { ...form };
        if (!body.webhook) delete body.webhook;
        const r = await act(() => api("PUT", "/api/scoreboard", body), "บันทึกแล้ว");
        if (r) go("scoreboard");
      } }, "💾 Save"))),
    h("div", { class: "card" }, h("h3", {}, "สกอร์บอร์ดจาก server log (หลัก)"),
      h("p", { class: "muted" }, "กด 📤 เพื่อส่งสกอร์บอร์ดของมิชชั่นนั้นเข้า Discord เองได้ (ใช้ทดสอบ webhook ได้ด้วย)"), logBox),
    h("div", { class: "card" }, h("h3", {}, "ไฟล์ OCAP (สำรอง)"), ocapBox));
}

// ------------------------------------------------------------------ Missions (.pbo upload / download)
function uploadMission(file, overwrite, onProgress) {
  // XHR (not fetch) so we get upload progress; body is the raw file
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", `/api/missions/upload?name=${encodeURIComponent(file.name)}&overwrite=${overwrite ? 1 : 0}`);
    x.setRequestHeader("X-FW", "1");
    x.setRequestHeader("Content-Type", "application/octet-stream");
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onload = () => {
      let d = null; try { d = JSON.parse(x.responseText); } catch { /* empty */ }
      if (x.status === 401) { showLogin(); return reject(new Error("กรุณาเข้าสู่ระบบ")); }
      if (x.status === 413 && !d) return reject(new Error("ไฟล์ใหญ่เกินที่ Cloudflare รับ (100 MB)"));
      x.status === 200 ? resolve(d) : reject(new Error((d && d.error) || `HTTP ${x.status}`));
    };
    x.onerror = () => reject(new Error("อัปโหลดไม่สำเร็จ (การเชื่อมต่อขาด)"));
    x.send(file);
  });
}

function downloadMission(name) {
  // plain link: the browser saves straight to disk and shows its own progress
  h("a", { href: `/api/missions/download?name=${encodeURIComponent(name)}`, download: name }).click();
}

async function pageMissions() {
  const listBox = h("div");
  const picker = h("input", { type: "file", accept: ".pbo", multiple: true });
  const bar = h("progress", { max: 1, value: 0, class: "hidden" });
  const status = h("span", { class: "muted" });
  let known = new Set(), maxUpload = 0;
  const go_ = async () => {
    const files = [...picker.files];
    if (!files.length) return toast("เลือกไฟล์ .pbo ก่อน", true);
    for (const f of files) {
      if (!f.name.toLowerCase().endsWith(".pbo")) { toast(`${f.name}: ต้องเป็นไฟล์ .pbo`, true); continue; }
      if (maxUpload && f.size > maxUpload) { toast(`${f.name}: ไฟล์ใหญ่เกิน ${fmtSize(maxUpload)}`, true); continue; }
      let overwrite = false;
      if (known.has(f.name.toLowerCase())) {
        if (!confirm(`มี ${f.name} อยู่แล้ว เขียนทับไหม? (ไฟล์เก่าจะถูกเก็บสำรองไว้ใน data/mission-backups)`)) continue;
        overwrite = true;
      }
      bar.classList.remove("hidden"); bar.value = 0; status.textContent = `กำลังอัปโหลด ${f.name}…`;
      await act(() => uploadMission(f, overwrite, (p) => { bar.value = p; }),
        (r) => `อัปโหลด ${r.name} แล้ว${r.replaced ? " (เขียนทับของเดิม)" : ""}`);
      await load();
    }
    bar.classList.add("hidden"); status.textContent = ""; picker.value = "";
  };
  main().append(h("h2", {}, "Missions"),
    h("div", { class: "card" }, h("h3", {}, "อัปโหลดมิชชั่น (.pbo)"),
      h("div", { class: "row" }, picker, h("button", { class: "primary", onclick: go_ }, "⬆ อัปโหลด"), bar, status),
      h("p", { class: "help" }, "ไฟล์จะไปอยู่ในโฟลเดอร์ MPMissions ของเซิร์ฟ แล้วไปติ๊กเลือกในแท็บ Missions ของโปรไฟล์ · ถ้าเข้าผ่าน Cloudflare Tunnel อัปได้ไม่เกิน 100 MB ต่อไฟล์ (ข้อจำกัดของ Cloudflare)")),
    listBox);
  async function load() {
    const d = await api("GET", "/api/missions/files");
    known = new Set(d.missions.map((m) => m.name.toLowerCase())); maxUpload = d.max_upload;
    listBox.textContent = "";
    listBox.append(h("div", { class: "card" }, h("h3", {}, `ไฟล์ใน MPMissions (${d.missions.length})`),
      h("p", { class: "help" }, d.dir),
      d.missions.length ? h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "ไฟล์"), h("th", {}, "ขนาด"), h("th", {}, "แก้ไขล่าสุด"), h("th", {}, ""))),
        h("tbody", {}, d.missions.map((m) => h("tr", {}, h("td", {}, m.name), h("td", {}, fmtSize(m.size)), h("td", { class: "muted" }, fmtDate(m.modified)),
          h("td", {}, h("button", { title: `ดาวน์โหลด ${m.name}`, onclick: () => downloadMission(m.name) }, "⬇ ดาวน์โหลด")))))))
        : h("p", { class: "muted" }, "ยังไม่มีไฟล์")));
  }
  await act(load);
}

// ------------------------------------------------------------------ Admins (owner only)
const avatarImg = (url) => url && url.startsWith("https://") ? h("img", { class: "avatar", src: url, alt: "" }) : h("span", { class: "avatar" });
const steamLink = (sid) => h("a", { href: `https://steamcommunity.com/profiles/${sid}`, target: "_blank", rel: "noopener" }, sid);

async function pageAdmins() {
  if (me.role !== "owner") { toast("เฉพาะเจ้าของเท่านั้น", true); return go("status"); }
  const box = h("div");
  const input = h("input", { placeholder: "SteamID64 / ลิงก์โปรไฟล์ Steam / STEAM_0:X:Y" });
  const note = h("input", { placeholder: "ชื่อเล่น / ยศในยูนิต (ไม่ใส่ก็ได้)" });
  const add = async () => {
    const r = await act(() => api("POST", "/api/admins", { text: input.value, note: note.value }), (a) => `เพิ่ม ${a.name} เป็นแอดมินแล้ว`);
    if (r) { input.value = ""; note.value = ""; load(); }
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") add(); });
  main().append(h("h2", {}, "Admins"),
    h("div", { class: "card" }, h("h3", {}, "เพิ่มแอดมิน"),
      h("div", { class: "row" }, input, note, h("button", { class: "primary", onclick: add }, "＋ เพิ่ม")),
      h("p", { class: "help" }, "แอดมินล็อกอินด้วย Steam ได้ทันทีหลังเพิ่ม และใช้ได้ทุกหน้า ยกเว้นหน้านี้ · ลบแล้วจะถูกเตะออกจากเว็บทันที")),
    box);
  async function load() {
    const d = await api("GET", "/api/admins");
    box.textContent = "";
    const o = d.owner;
    box.append(h("div", { class: "card" }, h("h3", {}, "เจ้าของ (Owner)"),
      o ? h("div", { class: "row" }, avatarImg(o.avatar), h("b", {}, o.name || "-"), steamLink(o.steamid), h("span", { class: "badge ok" }, "owner"))
        : h("p", { class: "muted" }, "ยังไม่ได้ผูกบัญชี Steam ของเจ้าของ"),
      h("div", { class: "row" }, h("button", { onclick: () => {
        if (o && !confirm("เปลี่ยนบัญชี Steam ของเจ้าของเป็นบัญชีที่คุณจะล็อกอินต่อจากนี้?")) return;
        location.href = "/auth/steam?purpose=link";
      } }, o ? "เปลี่ยนบัญชี Steam ของเจ้าของ" : "ผูก Steam ของฉันเป็นเจ้าของ")),
      h("p", { class: "help" }, d.has_password ? `มีรหัสผ่านสำรองของเจ้าของ (เปลี่ยนได้ด้วย ${SETUP_PW()})` : `ยังไม่มีรหัสผ่านสำรอง — ถ้า Steam ล่มจะเข้าไม่ได้ ตั้งได้ด้วย ${SETUP_PW()}`)));
    box.append(h("div", { class: "card" }, h("h3", {}, `แอดมิน (${d.admins.length})`),
      d.admins.length ? h("table", {}, h("thead", {}, h("tr", {}, h("th", {}), h("th", {}, "ชื่อ"), h("th", {}, "SteamID64"), h("th", {}, "เพิ่มโดย"), h("th", {}, "เมื่อ"), h("th", {}))),
        h("tbody", {}, d.admins.map((a) => h("tr", {},
          h("td", {}, avatarImg(a.avatar)), h("td", {}, a.name || "-"), h("td", {}, steamLink(a.steamid)),
          h("td", { class: "muted" }, a.added_by || "-"), h("td", { class: "muted" }, fmtDate(a.added)),
          h("td", { class: "c" }, h("button", { class: "danger", onclick: async () => {
            if (!confirm(`ลบ ${a.name || a.steamid} ออกจากแอดมิน? (จะถูกเตะออกจากเว็บทันที)`)) return;
            if (await act(() => api("DELETE", `/api/admins/${a.steamid}`), "ลบแล้ว")) load();
          } }, "ลบ"))))))
        : h("p", { class: "muted" }, "ยังไม่มีแอดมิน")));
    box.append(h("div", { class: "card" }, h("h3", {}, "กำลังออนไลน์ในเว็บ"),
      d.sessions.length ? h("table", {}, h("tbody", {}, d.sessions.map((s) => h("tr", {},
        h("td", {}, s.user), h("td", {}, h("span", { class: "badge" + (s.role === "owner" ? " ok" : "") }, s.role)),
        h("td", { class: "muted" }, s.method === "steam" ? "Steam" : "รหัสผ่าน"), h("td", { class: "muted" }, "ตั้งแต่ " + fmtDate(s.since))))))
        : h("p", { class: "muted" }, "-")));
  }
  load();
}

// ------------------------------------------------------------------ boot
let me = {};
const IS_LINUX = () => me.platform === "linux";
const SETUP_PW = () => IS_LINUX() ? "./setup-password.sh" : "setup-password.bat";
function showLogin() { $("#app").classList.add("hidden"); $("#setup").classList.add("hidden"); $("#login").classList.remove("hidden"); clearTimers(); }
function showSetup() { $("#app").classList.add("hidden"); $("#login").classList.add("hidden"); $("#setup").classList.remove("hidden"); clearTimers(); }
async function showApp() {
  $("#setup").classList.add("hidden");
  me = await api("GET", "/api/me");
  const meBox = $("#me");
  meBox.textContent = "";
  meBox.append(avatarImg(me.avatar), h("div", {}, h("div", {}, me.user), h("div", { class: "help" }, me.role === "owner" ? "เจ้าของ" : "แอดมิน")));
  $("#admins-link").classList.toggle("hidden", me.role !== "owner");
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  await refreshProfileLinks();
  go(location.hash.slice(1) || "status");
}

document.addEventListener("DOMContentLoaded", async () => {
  document.querySelectorAll(".side a[data-page]").forEach((a) => a.addEventListener("click", () => go(a.dataset.page)));
  $("#logout").addEventListener("click", async () => { await api("POST", "/api/logout").catch(() => {}); showLogin(); });
  $("#new-profile").addEventListener("click", async () => {
    const n = prompt("ชื่อโปรไฟล์ใหม่", "Arma 3 Server"); if (!n) return;
    const p = await act(() => api("POST", "/api/profiles", { name: n }));
    if (p) { await refreshProfileLinks(); go("profile:" + p.id); }
  });
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    $("#login-error").textContent = "";
    try { await api("POST", "/api/login", { username: f.get("username"), password: f.get("password") }); e.target.reset(); showApp(); }
    catch (err) { $("#login-error").textContent = err.message; }
  });
  const setupErr = (m) => { $("#setup-error").textContent = m; };
  $("#setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    setupErr("");
    if (String(f.get("password")).length < 10) return setupErr("รหัสผ่านต้องยาวอย่างน้อย 10 ตัว");
    if (f.get("password") !== f.get("password2")) return setupErr("รหัสผ่านสองช่องไม่ตรงกัน");
    try {
      await api("POST", "/api/setup", { action: "password", code: f.get("code"), username: f.get("username"), password: f.get("password"), password2: f.get("password2") });
      e.target.reset(); showApp();
    } catch (err) { setupErr(err.message); }
  });
  $("#setup-steam").addEventListener("click", async () => {
    setupErr("");
    try {
      const r = await api("POST", "/api/setup", { action: "steam", code: new FormData($("#setup-form")).get("code") });
      location.href = r.redirect;
    } catch (err) { setupErr(err.message); }
  });
  try { await api("GET", "/api/me"); showApp(); } catch {
    const st = await fetch("/api/setup", { credentials: "same-origin" }).then((r) => r.json()).catch(() => ({}));
    if (st.needed) showSetup(); else showLogin();
  }
  setInterval(() => { if (!$("#app").classList.contains("hidden")) refreshProfileLinks().catch(() => {}); }, 15000);
});
