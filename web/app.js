const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);
let cfg = null;
let desktop = false;        // запущено как программа (своё окно), а не в браузере
let upload = null;          // {upload_id, name, duration}
let src = "file";
let topClips = [];          // найденные клипы
let channelName = "";
const selected = new Set();

// ---------- утилиты ----------
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show" + (err ? " err" : "");
  clearTimeout(t._h);
  t._h = setTimeout(() => (t.className = "toast"), 3200);
}
async function api(url, opts = {}) {
  if (opts.json !== undefined) {
    opts.method = opts.method || "POST";
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(opts.json);
  }
  const r = await fetch(url, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || "Ошибка " + r.status);
  return data;
}
function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}
function fmtViews(n) {
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(n);
}
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// ---------- вкладки ----------
function openTab(name) {
  $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
}
$$(".tabs button").forEach((b) => (b.onclick = () => openTab(b.dataset.tab)));

$$("#srcSeg button").forEach((b) => (b.onclick = () => {
  src = b.dataset.src;
  $$("#srcSeg button").forEach((x) => x.classList.toggle("active", x === b));
  $("#srcFile").classList.toggle("hidden", src !== "file");
  $("#srcUrl").classList.toggle("hidden", src !== "url");
}));

// ---------- статус ----------
async function loadStatus() {
  const st = await api("/api/status");
  cfg = st.config;
  desktop = st.desktop;
  const pills = [];
  pills.push(st.ffmpeg ? `<span class="pill ok">FFmpeg</span>` : `<span class="pill bad">FFmpeg не установлен</span>`);
  pills.push(st.groq ? `<span class="pill ok">Субтитры</span>` : `<span class="pill warn click" data-go="settings">Субтитры: нужен ключ</span>`);
  pills.push(st.banner ? `<span class="pill ok">Баннер</span>` : `<span class="pill warn click" data-go="settings">Баннер не загружен</span>`);
  $("#pills").innerHTML = pills.join("");
  $$("#pills [data-go]").forEach((p) => (p.onclick = () => openTab(p.dataset.go)));
  fillSettings();
}

// ---------- загрузка файла ----------
// файл, брошенный мимо зоны загрузки, не должен открываться вместо программы
["dragover", "drop"].forEach((e) => window.addEventListener(e, (ev) => ev.preventDefault()));
const drop = $("#drop");
["dragenter", "dragover"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (ev) => ev.dataTransfer.files[0] && uploadFile(ev.dataTransfer.files[0]));
$("#fileInput").onchange = (ev) => ev.target.files[0] && uploadFile(ev.target.files[0]);
$("#fileChange").onclick = () => {
  upload = null;
  $("#localVideo").removeAttribute("src");
  $("#filePreview").classList.add("hidden");
  drop.classList.remove("hidden");
  $("#fileInput").value = "";
};

function uploadFile(file) {
  const bar = $("#upBar");
  bar.classList.remove("hidden");
  const fd = new FormData();
  fd.append("file", file);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/upload");
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.firstElementChild.style.width = (e.loaded / e.total * 100) + "%"; };
  xhr.onload = () => {
    bar.classList.add("hidden");
    bar.firstElementChild.style.width = "0";
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch {}
    if (xhr.status !== 200) return toast(data.detail || "Не удалось загрузить файл", true);
    upload = data;
    $("#fileName").textContent = data.name;
    $("#fileDur").textContent = fmtTime(data.duration);
    $("#localVideo").src = URL.createObjectURL(file);
    drop.classList.add("hidden");
    $("#filePreview").classList.remove("hidden");
    if (!$("#title").value) $("#title").value = data.name.replace(/\.[^.]+$/, "");
  };
  xhr.onerror = () => { bar.classList.add("hidden"); toast("Не удалось загрузить файл", true); };
  xhr.send(fd);
}
$("#markStart").onclick = () => ($("#tStart").value = fmtTime($("#localVideo").currentTime));
$("#markEnd").onclick = () => ($("#tEnd").value = fmtTime($("#localVideo").currentTime));
$("#markCam").onclick = () => {
  if (!upload) return;
  setCamImage(`/api/frame?upload_id=${encodeURIComponent(upload.upload_id)}&at=${$("#localVideo").currentTime || 1}`);
  openTab("settings");
  $("#camBox").scrollIntoView({ behavior: "smooth", block: "center" });
};

// ---------- сделать видео ----------
$("#makeBtn").onclick = async () => {
  const item = {
    start: $("#tStart").value, end: $("#tEnd").value, title: $("#title").value,
    layout: $("#layout").value || null, subs: $("#subs").checked,
  };
  if (src === "file") {
    if (!upload) return toast("Сначала выбери видео", true);
    Object.assign(item, { kind: "file", upload_id: upload.upload_id, name: upload.name, folder: "my_videos" });
  } else {
    const url = $("#urlInput").value.trim();
    if (!/^https?:\/\//.test(url)) return toast("Вставь ссылку, начинающуюся с https://", true);
    const m = url.match(/twitch\.tv\/([^/?#]+)/);
    const ch = m && m[1] !== "videos" ? m[1] : null;
    Object.assign(item, { kind: "url", url, folder: ch || "links", tags: ch ? [ch] : [] });
  }
  try {
    await api("/api/jobs", { json: { items: [item] } });
    toast("Добавлено в очередь");
    $("#makeHint").textContent = "Можно сразу выбрать следующий момент из этого же видео.";
    $("#tStart").value = $("#tEnd").value = "";
    $("#title").value = "";
    refreshJobs();
  } catch (e) { toast(e.message, true); }
};

// ---------- топ-клипы ----------
$("#findBtn").onclick = findClips;
$("#channel").onkeydown = (e) => e.key === "Enter" && findClips();
async function findClips() {
  const ch = $("#channel").value.trim();
  if (!ch) return toast("Введи ник стримера", true);
  $("#findBtn").disabled = true;
  $("#findBtn").innerHTML = `<span class="spin"></span>Ищу`;
  try {
    const d = await api(`/api/clips?channel=${encodeURIComponent(ch)}&range=${$("#range").value}&count=24`);
    channelName = d.channel;
    topClips = d.clips;
    selected.clear();
    renderClips();
    if (!topClips.length) toast("Клипов нет, попробуй период подлиннее");
  } catch (e) { toast(e.message, true); }
  $("#findBtn").disabled = false;
  $("#findBtn").textContent = "Найти";
}
function renderClips() {
  $("#topActions").classList.toggle("hidden", !topClips.length);
  $("#clips").innerHTML = topClips.map((c, i) => `
    <div class="clip ${selected.has(i) ? "sel" : ""}" data-i="${i}">
      <div class="tick">${selected.has(i) ? "✓" : ""}</div>
      <img src="${esc(c.thumbnail)}" loading="lazy" alt="">
      <div class="meta"><div class="t" title="${esc(c.title)}">${esc(c.title)}</div>
        <div class="s"><span>${fmtViews(c.views)} просм. · ${Math.round(c.duration)}с</span>
        <button class="btn ghost cam" data-cam="${i}">Вебка</button></div></div>
    </div>`).join("");
  $$(".clip").forEach((el) => (el.onclick = (e) => {
    const i = +el.dataset.i;
    if (e.target.dataset.cam !== undefined) {
      setCamImage(topClips[i].thumbnail);
      openTab("settings");
      $("#camBox").scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    selected.has(i) ? selected.delete(i) : selected.add(i);
    renderClips();
  }));
  $("#selAll").checked = topClips.length && selected.size === topClips.length;
  $("#makeSelected").textContent = `Сделать выбранные (${selected.size})`;
  $("#makeSelected").disabled = !selected.size;
}
$("#selAll").onchange = (e) => {
  selected.clear();
  if (e.target.checked) topClips.forEach((_, i) => selected.add(i));
  renderClips();
};
$("#makeSelected").onclick = async () => {
  const items = [...selected].map((i) => topClips[i]).map((c) => ({
    kind: "url", url: c.url, title: c.title, folder: channelName, tags: [channelName], subs: true,
  }));
  try {
    await api("/api/jobs", { json: { items } });
    toast(`Добавлено в очередь: ${items.length}`);
    selected.clear();
    renderClips();
    refreshJobs();
  } catch (e) { toast(e.message, true); }
};

// ---------- разметка вебки ----------
const camBox = $("#camBox"), camRect = $("#camRect"), camImg = $("#camImg");
let camDraft = null;
function setCamImage(url) {
  camImg.src = url;
  $("#camEmpty").classList.add("hidden");
}
camImg.onload = drawCamRect;
window.addEventListener("resize", drawCamRect);
function drawCamRect() {
  const w = cfg?.split?.webcam;
  if (!w || !camImg.naturalWidth) return camRect.classList.add("hidden");
  camRect.classList.remove("hidden");
  Object.assign(camRect.style, { left: w.x * 100 + "%", top: w.y * 100 + "%", width: w.w * 100 + "%", height: w.h * 100 + "%" });
}
camBox.addEventListener("mousedown", (e) => {
  if (!camImg.naturalWidth) return;
  const r = camImg.getBoundingClientRect();
  const sx = (e.clientX - r.left) / r.width, sy = (e.clientY - r.top) / r.height;
  camDraft = { sx, sy };
  const move = (ev) => {
    const x = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
    const y = Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height));
    const w = { x: Math.min(sx, x), y: Math.min(sy, y), w: Math.abs(x - sx), h: Math.abs(y - sy) };
    if (w.w > 0.02 && w.h > 0.02) { cfg.split.webcam = round(w); drawCamRect(); }
  };
  const up = () => {
    window.removeEventListener("mousemove", move);
    window.removeEventListener("mouseup", up);
    if (camDraft) toast("Вебка выделена. Не забудь «Сохранить настройки»");
    camDraft = null;
  };
  window.addEventListener("mousemove", move);
  window.addEventListener("mouseup", up);
});
const round = (w) => Object.fromEntries(Object.entries(w).map(([k, v]) => [k, Math.round(v * 1000) / 1000]));

// ---------- настройки ----------
function bindRange(id) {
  const el = $("#" + id), o = $("#" + id + "O");
  el.oninput = () => (o.textContent = el.value);
  o.textContent = el.value;
}
function fillSettings() {
  $$("input[name=lay]").forEach((r) => (r.checked = r.value === cfg.layout));
  const b = cfg.banner, s = cfg.subtitles;
  $("#bEnabled").checked = b.enabled !== false;
  $("#bPos").value = b.position;
  $("#bWidth").value = b.width;
  $("#bMargin").value = b.margin;
  $("#sEnabled").checked = s.enabled;
  $("#sFont").value = s.font;
  $("#sSize").value = s.size;
  $("#sWords").value = s.words_per_line;
  $("#sColor").value = "#" + s.color;
  $("#sHl").value = "#" + s.highlight;
  $("#sPos").value = s.position_y;
  $("#sUpper").checked = s.uppercase;
  $("#encoder").value = cfg.encoder;
  $("#maxDur").value = cfg.max_duration;
  $("#minViews").value = cfg.min_views;
  $("#hashtags").value = (cfg.hashtags || []).join(" ");
  ["bWidth", "bMargin", "sSize", "sPos"].forEach(bindRange);
  loadBanner();
  drawCamRect();
}
function readSettings() {
  const lay = [...$$("input[name=lay]")].find((r) => r.checked);
  cfg.layout = lay ? lay.value : "blur";
  Object.assign(cfg.banner, {
    enabled: $("#bEnabled").checked, position: $("#bPos").value,
    width: +$("#bWidth").value, margin: +$("#bMargin").value,
  });
  Object.assign(cfg.subtitles, {
    enabled: $("#sEnabled").checked, font: $("#sFont").value || "Arial Black", size: +$("#sSize").value,
    words_per_line: +$("#sWords").value || 2, color: $("#sColor").value.slice(1).toUpperCase(),
    highlight: $("#sHl").value.slice(1).toUpperCase(), position_y: +$("#sPos").value, uppercase: $("#sUpper").checked,
  });
  cfg.encoder = $("#encoder").value;
  cfg.max_duration = +$("#maxDur").value || 90;
  cfg.min_views = +$("#minViews").value || 0;
  cfg.hashtags = $("#hashtags").value.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean);
}
$("#saveSettings").onclick = async () => {
  readSettings();
  try { await api("/api/config", { json: cfg }); toast("Настройки сохранены"); loadStatus(); }
  catch (e) { toast(e.message, true); }
};
$("#saveKey").onclick = async () => {
  const k = $("#groqKey").value.trim();
  if (!k) return toast("Вставь ключ", true);
  await api("/api/key", { json: { groq: k } });
  $("#groqKey").value = "";
  toast("Ключ сохранён, субтитры включены");
  loadStatus();
};
function loadBanner() {
  fetch("/api/banner", { cache: "no-store" }).then((r) => {
    $("#bannerPrev").innerHTML = r.ok ? `<img src="/api/banner?t=${Date.now()}">` : `<span class="muted">нет баннера</span>`;
  });
}
$("#bannerFile").onchange = async (e) => {
  const fd = new FormData();
  fd.append("file", e.target.files[0]);
  try { await api("/api/banner", { method: "POST", body: fd }); toast("Баннер загружен"); loadStatus(); }
  catch (err) { toast(err.message, true); }
  e.target.value = "";
};
$("#bannerDel").onclick = async () => { await api("/api/banner", { method: "DELETE" }); loadStatus(); };

// ---------- очередь и готовые ----------
const jobEls = {};
const LABEL = { queued: "в очереди", running: "делается", done: "готово", error: "ошибка" };
async function refreshJobs() {
  let data;
  try { data = await api("/api/jobs"); } catch { return; }
  const list = $("#jobs");
  $("#noJobs").classList.toggle("hidden", data.jobs.length > 0);
  const ids = new Set(data.jobs.map((j) => j.id));
  Object.keys(jobEls).forEach((id) => { if (!ids.has(id)) { jobEls[id].el.remove(); delete jobEls[id]; } });
  data.jobs.forEach((j, idx) => {
    let rec = jobEls[j.id];
    const key = j.status + "|" + j.stage;
    if (!rec) {
      rec = jobEls[j.id] = { el: document.createElement("div"), key: "" };
      list.insertBefore(rec.el, list.children[idx + 1] || null);
    }
    if (rec.key === key) return;
    rec.key = key;
    rec.el.className = "job " + j.status;
    const media = j.status === "done"
      ? `<video src="/media/${encodeURI(j.video)}" controls preload="metadata"></video>`
      : `<div class="ph">${j.status === "running" ? '<span><span class="spin"></span><br>' + esc(j.stage) + "</span>" : j.status === "error" ? "не получилось" : "ждёт"}</div>`;
    const period = j.start != null || j.end != null ? ` · ${fmtTime(j.start || 0)}–${j.end != null ? fmtTime(j.end) : "конец"}` : "";
    rec.el.innerHTML = `${media}
      <div class="body">
        <div class="title">${esc(j.title)}<span class="badge ${j.status}">${LABEL[j.status]}</span></div>
        <div class="stage">${esc(j.status === "done" ? (j.folder + period) : j.stage)}</div>
        ${j.status === "done" ? `<textarea readonly>${esc(j.description)}</textarea>` : ""}
        <div class="acts">
          ${j.status === "done" ? `
            <button class="btn primary" data-a="copy">Копировать описание</button>
            ${desktop ? "" : `<a class="btn" href="/media/${encodeURI(j.video)}" download>Скачать</a>`}
            <button class="btn" data-a="reveal">Показать файл</button>` : ""}
          ${j.status === "error" ? `<button class="btn" data-a="retry">Повторить</button>` : ""}
          <button class="btn danger" data-a="del">Удалить</button>
        </div>
      </div>`;
    rec.el.querySelectorAll("[data-a]").forEach((b) => (b.onclick = () => jobAction(j, b.dataset.a, rec.el)));
  });
}
async function jobAction(j, a, el) {
  if (a === "copy") {
    const ta = el.querySelector("textarea");
    try { await navigator.clipboard.writeText(ta.value); } catch { ta.select(); document.execCommand("copy"); }
    toast("Описание скопировано");
  } else if (a === "reveal") {
    api("/api/reveal", { json: { video: j.video } }).catch((e) => toast(e.message, true));
  } else if (a === "retry") {
    await api(`/api/jobs/${j.id}/retry`, { method: "POST" });
    refreshJobs();
  } else if (a === "del") {
    if (j.status === "done" && !confirm("Удалить видео и файл с диска?")) return;
    await api(`/api/jobs/${j.id}`, { method: "DELETE" });
    refreshJobs();
  }
}
$("#openOut").onclick = () => api("/api/open-folder", { json: {} });

loadStatus().catch((e) => toast("Не удалось подключиться к программе: " + e.message, true));
refreshJobs();
setInterval(refreshJobs, 1500);
