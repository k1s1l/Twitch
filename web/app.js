const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

let cfg = null;             // настройки (config.json)
let info = { layouts: {}, title_styles: {} };
let desktop = false;        // запущено как программа (своё окно), а не в браузере
let upload = null;          // {upload_id, name, duration}
let src = "url";
let tab = "new";
let topClips = [];
let channelName = "";
const selected = new Set();
const clipTitles = {};      // индекс клипа -> свой заголовок
let memes = [];
let selMeme = localStorage.getItem("meme") || null;
let editCamp = null;        // id кампании, открытой в настройках
let markMode = "cam";
let hasKey = false;
let aiData = null;          // результат анализа
const aiSel = new Set();    // индексы выбранных моментов
const aiTitles = {};
const aiChats = {};           // правки сообщения из чата по моментам
const MEME_LAYOUTS = ["three", "cam_meme", "meme"];

// ---------- утилиты ----------
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show" + (err ? " err" : "");
  clearTimeout(t._h);
  t._h = setTimeout(() => (t.className = "toast"), 3400);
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
const options = (obj, first) => (first ? `<option value="">${esc(first)}</option>` : "") +
  Object.entries(obj).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
const camp = (id) => cfg.campaigns[id] || Object.values(cfg.campaigns)[0];

// ---------- вкладки ----------
function openTab(name) {
  tab = name;
  $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
  $("#stylePanel").classList.toggle("hidden", name === "settings");
  $("#titleLabel").classList.toggle("hidden", name === "top" || name === "ai");
  updateMakeBtn();
}
$$(".tabs button").forEach((b) => (b.onclick = () => openTab(b.dataset.tab)));
function updateMakeBtn() {
  $("#makeBtn").textContent = tab === "top" ? `Сделать выбранные (${selected.size})`
    : tab === "ai" ? `Сделать выбранные (${aiSel.size})` : "Сделать видео";
}

$$("#srcSeg button").forEach((b) => (b.onclick = () => {
  src = b.dataset.src;
  $$("#srcSeg button").forEach((x) => x.classList.toggle("active", x === b));
  $("#srcFile").classList.toggle("hidden", src !== "file");
  $("#srcUrl").classList.toggle("hidden", src !== "url");
}));

// ---------- статус и настройки ----------
async function loadStatus() {
  const st = await api("/api/status");
  cfg = st.config;
  desktop = st.desktop;
  hasKey = st.groq;
  $("#aiKeyHint").innerHTML = hasKey ? "Ищет всплески эмоций по звуку, потом ИИ слушает речь, оценивает моменты и придумывает заголовки."
    : `<span class="warnline">Нет ключа Groq: поиск будет только по громкости, без оценки ИИ и заголовков.</span> Ключ: Настройки → Субтитры.`;
  info = { layouts: st.layouts, title_styles: st.title_styles };
  gameTypes = st.games || {};
  const pills = [];
  pills.push(st.ffmpeg ? `<span class="pill ok">FFmpeg</span>` : `<span class="pill bad">FFmpeg не установлен</span>`);
  pills.push(st.groq ? `<span class="pill ok">Субтитры</span>` : `<span class="pill warn click" data-go="settings">Субтитры: нужен ключ</span>`);
  const ch = st.chat || {};
  if (ch.channels?.length)
    pills.push(`<span class="pill ${ch.connected ? "ok" : "warn"} click" data-go="settings" title="Запись чата">Чат: ${ch.connected ? "пишу " + esc(ch.channels.join(", ")) : "нет связи"}</span>`);
  $("#aiChatHint").innerHTML = ch.channels?.length
    ? `Чат ${esc(ch.channels.join(", "))} записывается, пока программа открыта${ch.count ? ` (сегодня ${ch.count} сообщ.)` : ""}.`
    : "Запись чата выключена (Настройки → Запись чата).";
  $("#pills").innerHTML = pills.join("");
  $$("#pills [data-go]").forEach((p) => (p.onclick = () => openTab(p.dataset.go)));
  return st;
}
function fillSelects() {
  const camps = Object.fromEntries(Object.entries(cfg.campaigns).map(([k, v]) => [k, v.name]));
  const keep = $("#jCampaign").value || localStorage.getItem("campaign") || cfg.campaign;
  $("#jCampaign").innerHTML = options(camps);
  $("#jCampaign").value = cfg.campaigns[keep] ? keep : Object.keys(camps)[0];
  $("#jLayout").innerHTML = options(info.layouts, "как в кампании");
  $("#jTitleStyle").innerHTML = options(info.title_styles);
  $("#cLayout").innerHTML = options(info.layouts);
  $("#cTitleStyle").innerHTML = options(info.title_styles);
  $("#campSel").innerHTML = options(camps);
}
function applyCampaignDefaults() {
  const c = camp($("#jCampaign").value);
  $("#jTitleOn").checked = !!c.title_on_video;
  $("#jSubs").checked = !!c.subtitles;
  $("#jTitleStyle").value = c.title_style || "yellow";
  $("#jLayout").value = "";
  updateMemeBox();
}
$("#jCampaign").onchange = () => { localStorage.setItem("campaign", $("#jCampaign").value); applyCampaignDefaults(); };
$("#jLayout").onchange = updateMemeBox;
function currentLayout() { return $("#jLayout").value || camp($("#jCampaign").value).layout; }
function updateMemeBox() { $("#memeBox").classList.toggle("hidden", !MEME_LAYOUTS.includes(currentLayout())); }

function styleFields() {
  return {
    campaign: $("#jCampaign").value,
    layout: $("#jLayout").value || null,
    title_on_video: $("#jTitleOn").checked,
    title_style: $("#jTitleStyle").value,
    chat_nick: $("#chatNick").value,
    chat_text: $("#chatText").value,
    meme: MEME_LAYOUTS.includes(currentLayout()) ? selMeme : null,
    subs: $("#jSubs").checked,
  };
}

// ---------- мемы ----------
async function loadMemes() {
  memes = (await api("/api/memes")).memes;
  if (!memes.find((m) => m.name === selMeme)) selMeme = memes[0]?.name || null;
  const tile = (m, del) => `<div class="meme ${!del && m.name === selMeme ? "sel" : ""}" data-name="${esc(m.name)}" title="${esc(m.name)}">
      <img src="/api/memes/${encodeURIComponent(m.name)}/thumb" loading="lazy" alt="">
      ${m.video ? '<span class="vid">видео</span>' : ""}${del ? '<button class="x" title="Удалить">×</button>' : ""}</div>`;
  const add = `<button class="meme add" data-add="1">+ загрузить<br>мем</button>`;
  $("#memePicker").innerHTML = memes.map((m) => tile(m, false)).join("") + add;
  $("#memeLib").innerHTML = memes.map((m) => tile(m, true)).join("") + add;
  $$("#memePicker .meme[data-name]").forEach((el) => (el.onclick = () => {
    selMeme = el.dataset.name;
    localStorage.setItem("meme", selMeme);
    loadMemes();
  }));
  $$("#memeLib .x").forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    const name = b.parentElement.dataset.name;
    if (!confirm(`Удалить мем «${name}»?`)) return;
    await api(`/api/memes/${encodeURIComponent(name)}`, { method: "DELETE" });
    loadMemes();
  }));
  $$("[data-add]").forEach((b) => (b.onclick = () => $("#memeFile").click()));
}
$("#memeFile").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api("/api/memes", { method: "POST", body: fd });
    selMeme = r.name;
    localStorage.setItem("meme", selMeme);
    toast("Мем добавлен в библиотеку");
    loadMemes();
  } catch (err) { toast(err.message, true); }
};

// ---------- загрузка файла ----------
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
  };
  xhr.onerror = () => { bar.classList.add("hidden"); toast("Не удалось загрузить файл", true); };
  xhr.send(fd);
}
$("#markStart").onclick = () => ($("#tStart").value = fmtTime($("#localVideo").currentTime));
$("#markEnd").onclick = () => ($("#tEnd").value = fmtTime($("#localVideo").currentTime));
$("#markCam").onclick = () => {
  if (!upload) return;
  setCamImage(`/api/frame?upload_id=${encodeURIComponent(upload.upload_id)}&at=${$("#localVideo").currentTime || 1}`);
};

// ---------- задания ----------
function newVideoItem() {
  const item = { start: $("#tStart").value, end: $("#tEnd").value, title: $("#title").value, ...styleFields() };
  if (src === "file") {
    if (!upload) throw new Error("Сначала выбери видео");
    Object.assign(item, { kind: "file", upload_id: upload.upload_id, name: upload.name, folder: "my_videos" });
    if (!item.title) item.title = upload.name.replace(/\.[^.]+$/, "");
  } else {
    const url = $("#urlInput").value.trim();
    if (!/^https?:\/\//.test(url)) throw new Error("Вставь ссылку, начинающуюся с https://");
    const m = url.match(/twitch\.tv\/([^/?#]+)/);
    const ch = m && m[1] !== "videos" ? m[1] : null;
    Object.assign(item, { kind: "url", url, folder: ch || camp(item.campaign).channel || "links" });
  }
  return item;
}
function clipItem(i) {
  const c = topClips[i];
  return { kind: "url", url: c.url, title: clipTitles[i] ?? c.title, folder: channelName, ...styleFields() };
}
function aiItem(i) {
  const m = aiData.moments[i];
  const item = { start: m.start, end: m.end, ...styleFields(), title: aiTitles[i] ?? (m.title || ""),
                 folder: aiData.channel || "vods" };
  if (aiData.upload_id) Object.assign(item, { kind: "file", upload_id: aiData.upload_id, name: aiData.title });
  else Object.assign(item, { kind: "url", url: aiData.url });
  const c = aiChats[i] || {};
  const nick = c.nick ?? m.chat_nick ?? "", text = c.text ?? m.chat_text ?? "";
  if (text) Object.assign(item, { chat_nick: nick, chat_text: text });  // сообщение момента важнее общего
  return item;
}
function itemsForAction() {
  if (tab === "ai") {
    if (!aiSel.size) throw new Error("Отметь моменты галочками");
    return [...aiSel].map(aiItem);
  }
  if (tab === "top") {
    if (!selected.size) throw new Error("Отметь клипы галочками");
    return [...selected].map(clipItem);
  }
  return [newVideoItem()];
}
$("#makeBtn").onclick = async () => {
  let items;
  try { items = itemsForAction(); } catch (e) { return toast(e.message, true); }
  if (items.some((it) => MEME_LAYOUTS.includes(currentLayout())) && !selMeme)
    return toast("Для этого вида нужен мем: загрузи его в блоке «Мем снизу»", true);
  try {
    await api("/api/jobs", { json: { items } });
    toast(items.length > 1 ? `Добавлено в очередь: ${items.length}` : "Добавлено в очередь");
    if (tab === "new") {
      $("#makeHint").textContent = "Можно сразу выбрать следующий момент из этого же видео.";
      $("#tStart").value = $("#tEnd").value = $("#title").value = "";
      $("#chatNick").value = $("#chatText").value = "";
    } else if (tab === "ai") {
      aiSel.clear();
      renderMoments();
    } else {
      selected.clear();
      renderClips();
    }
    refreshJobs();
  } catch (e) { toast(e.message, true); }
};
$("#previewBtn").onclick = async () => {
  let item;
  try {
    if (tab === "top" && !topClips.length) throw new Error("Сначала найди клипы");
    if (tab === "ai" && !aiData) throw new Error("Сначала найди моменты");
    item = tab === "top" ? clipItem(selected.size ? [...selected][0] : 0)
      : tab === "ai" ? aiItem(aiSel.size ? [...aiSel][0] : 0) : newVideoItem();
  } catch (e) { return toast(e.message, true); }
  const b = $("#previewBtn");
  b.disabled = true;
  b.innerHTML = `<span class="spin"></span>Готовлю`;
  try {
    const r = await fetch("/api/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Не получилось");
    $("#previewImg").src = URL.createObjectURL(await r.blob());
    $("#previewModal").classList.remove("hidden");
  } catch (e) { toast(e.message, true); }
  b.disabled = false;
  b.textContent = "Предпросмотр";
};
$("#previewClose").onclick = () => $("#previewModal").classList.add("hidden");
$("#previewModal").onclick = (e) => { if (e.target.id === "previewModal") $("#previewModal").classList.add("hidden"); };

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
    Object.keys(clipTitles).forEach((k) => delete clipTitles[k]);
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
      <div class="meta">
        ${selected.has(i) ? `<input class="ctitle" data-t="${i}" value="${esc(clipTitles[i] ?? c.title)}" title="Заголовок (на видео и в описании)">`
          : `<div class="t" title="${esc(c.title)}">${esc(c.title)}</div>`}
        <div class="s"><span>${fmtViews(c.views)} просм. · ${Math.round(c.duration)}с</span>
        <button class="btn cam" data-cam="${i}" title="Взять кадр для разметки вебки и рекламы">Кадр</button></div></div>
    </div>`).join("");
  $$(".clip").forEach((el) => (el.onclick = (e) => {
    const i = +el.dataset.i;
    if (e.target.dataset.t !== undefined) return;
    if (e.target.dataset.cam !== undefined) return setCamImage(topClips[i].thumbnail);
    selected.has(i) ? selected.delete(i) : selected.add(i);
    renderClips();
  }));
  $$(".ctitle").forEach((inp) => (inp.oninput = () => (clipTitles[inp.dataset.t] = inp.value)));
  $("#selAll").checked = topClips.length && selected.size === topClips.length;
  updateMakeBtn();
}
$("#selAll").onchange = (e) => {
  selected.clear();
  if (e.target.checked) topClips.forEach((_, i) => selected.add(i));
  renderClips();
};

// ---------- ИИ-поиск ----------
const twTime = (sec) => { sec = Math.floor(sec); return `${Math.floor(sec / 3600)}h${Math.floor(sec % 3600 / 60)}m${sec % 60}s`; };
function openTwitch(url) {
  if (desktop) api("/api/open-url", { json: { url } }).catch((e) => toast(e.message, true));
  else window.open(url, "_blank");
}
$("#aiFind").onclick = aiFind;
$("#aiInput").onkeydown = (e) => e.key === "Enter" && aiFind();
async function aiFind() {
  const v = $("#aiInput").value.trim() || camp($("#jCampaign").value).channel;
  if (!v) return toast("Введи ник стримера или ссылку на запись", true);
  if (/twitch\.tv\/(videos\/|[^/]+\/v\/)\d+/.test(v)) return startAnalysis(v);
  $("#aiFind").disabled = true;
  $("#aiFind").innerHTML = `<span class="spin"></span>Ищу`;
  try {
    const d = await api(`/api/vods?channel=${encodeURIComponent(v)}`);
    $("#aiResult").classList.add("hidden");
    $("#vodList").innerHTML = d.vods.length ? d.vods.map((x) => `
      <div class="vod"><img src="${esc(x.thumbnail)}" loading="lazy" alt="">
        <div class="info"><div class="t" title="${esc(x.title)}">${esc(x.title)}</div>
          <div class="s">${x.timestamp ? new Date(x.timestamp * 1000).toLocaleDateString("ru") + " · " : ""}${fmtTime(x.duration)}</div></div>
        <button class="btn primary" data-url="${esc(x.url)}">Найти моменты</button></div>`).join("")
      : `<p class="muted">У ${esc(d.channel)} нет сохранённых записей стримов.</p>`;
    $$("#vodList [data-url]").forEach((b) => (b.onclick = () => startAnalysis(b.dataset.url)));
  } catch (e) { toast(e.message, true); }
  $("#aiFind").disabled = false;
  $("#aiFind").textContent = "Найти";
}
$("#aiAuto").onchange = updateAutoHint;
$("#aiCount").oninput = updateAutoHint;
function updateAutoHint() {
  const on = $("#aiAuto").checked, n = +$("#aiCount").value || 12;
  $("#aiMinBox").classList.toggle("hidden", !on);
  $("#aiAutoHint").classList.toggle("hidden", !on);
  $("#aiAutoHint").textContent = `Программа найдёт до ${n} моментов и сама поставит их в очередь с оформлением ниже ` +
    `(кампания, вид, заголовки от ИИ). Видео будут появляться справа одно за другим, можно заниматься своими делами.`;
}
$("#aiMode").onchange = () => {
  $("#aiModeHint").classList.toggle("hidden", $("#aiMode").value !== "chat");
  if ($("#aiMode").value === "chat" && !hasKey) toast("Для этого режима нужен ключ Groq: Настройки → Субтитры", true);
};
$("#aiFile").onclick = async () => {
  if (desktop) {  // в окне программы: файл читается с места, без копирования
    try {
      const r = await api("/api/pick-file", { json: {} });
      if (!r.cancelled) startAnalysis({ upload_id: r.upload_id });
    } catch (e) { toast(e.message, true); }
  } else $("#aiFileInput").click();
};
$("#aiFileInput").onchange = () => {
  const f = $("#aiFileInput").files[0];
  if (!f) return;
  const bar = $("#aiUpBar"), fd = new FormData(), xhr = new XMLHttpRequest();
  fd.append("file", f);
  bar.classList.remove("hidden");
  xhr.open("POST", "/api/upload");
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.firstElementChild.style.width = (e.loaded / e.total * 100) + "%"; };
  xhr.onload = () => {
    bar.classList.add("hidden");
    let d = {};
    try { d = JSON.parse(xhr.responseText); } catch {}
    if (xhr.status !== 200) return toast(d.detail || "Не удалось загрузить файл", true);
    startAnalysis({ upload_id: d.upload_id, name: d.name });
  };
  xhr.onerror = () => { bar.classList.add("hidden"); toast("Не удалось загрузить файл", true); };
  xhr.send(fd);
  $("#aiFileInput").value = "";
};
async function startAnalysis(src) {
  if (typeof src === "string") src = { url: src };
  const count = Math.max(4, Math.min(90, +$("#aiCount").value || 12));
  const cmp = camp($("#jCampaign").value);
  const body = { ...src, count, streamer: cmp.name, channel: cmp.channel || "", mode: $("#aiMode").value };
  if ($("#aiAuto").checked) body.auto = { ...styleFields(), min_score: +$("#aiMin").value };
  try {
    await api("/api/analyze", { json: body });
  } catch (e) { return toast(e.message, true); }
  $("#vodList").innerHTML = "";
  $("#aiResult").classList.add("hidden");
  pollAnalysis();
}
async function pollAnalysis() {
  const a = await api("/api/analysis").catch(() => ({}));
  const box = $("#aiProgress");
  if (a.status === "running") {
    box.classList.remove("hidden");
    $("#aiStage").textContent = a.stage || "Работаю";
    $("#aiPct").textContent = Math.round((a.progress || 0) * 100) + "%";
    $("#aiBar").style.width = (a.progress || 0) * 100 + "%";
    setTimeout(pollAnalysis, 1000);
  } else {
    box.classList.add("hidden");
    if (a.status === "done" && a.id && (!aiData || aiData.id !== a.id || a.id !== box.dataset.last)) {
      box.dataset.last = a.id;
      loadAnalysis(a.id);
      toast(a.queued ? `Моменты найдены, в очереди ${a.queued} видео` : "Моменты найдены");
      if (a.queued) refreshJobs();
    } else if (a.status === "error") toast(a.stage, true);
  }
}
async function loadAnalysis(id) {
  try { aiData = await api(`/api/analyses/${encodeURIComponent(id)}`); } catch (e) { return toast(e.message, true); }
  aiSel.clear();
  Object.keys(aiTitles).forEach((k) => delete aiTitles[k]);
  Object.keys(aiChats).forEach((k) => delete aiChats[k]);
  $("#vodList").innerHTML = "";
  $("#aiResult").classList.remove("hidden");
  $("#aiTitle").textContent = aiData.title;
  $("#aiMeta").innerHTML = `${esc(aiData.channel || "файл")} · ${fmtTime(aiData.duration)} · ` +
    (aiData.mode === "chat" ? `где читает чат: ${aiData.moments.length}` : aiData.ai ? "оценка ИИ по речи"
      : `<span class="warnline">только по громкости</span>`) +
    (aiData.ai_error ? ` <span class="warnline">(ИИ: ${esc(aiData.ai_error.slice(0, 80))})</span>` : "") +
    (aiData.chat_count ? ` · записанный чат: ${aiData.chat_count} сообщ.` : "") +
    (!aiData.moments.length ? `<br><span class="warnline">Ничего не нашлось.</span>` : "");
  renderMoments();
  loadHistory();
}
function watchFile(m) {
  const v = $("#vidPlayer");
  const src = `/api/video/${encodeURIComponent(aiData.upload_id)}`;
  if (!v.src.endsWith(src)) v.src = src;
  $("#vidInfo").textContent = `${fmtTime(m.start)}–${fmtTime(m.end)} · ${m.title || ""}`;
  $("#vidModal").classList.remove("hidden");
  const go = () => { v.currentTime = m.start; v.play().catch(() => {}); };
  v.readyState >= 1 ? go() : (v.onloadedmetadata = go);
  v.ontimeupdate = () => { if (v.currentTime > m.end + 1) v.pause(); };
}
$("#vidClose").onclick = () => { $("#vidPlayer").pause(); $("#vidModal").classList.add("hidden"); };
$("#aiBack").onclick = () => { $("#aiResult").classList.add("hidden"); aiFind(); };
function drawChart() {
  const L = aiData.loudness || [];
  if (!L.length) return ($("#aiChart").innerHTML = "");
  const min = Math.min(...L), max = Math.max(...L), dur = aiData.duration || L.length * 5;
  const pts = L.map((v, i) => `${(i / (L.length - 1)) * 1000},${115 - ((v - min) / (max - min || 1)) * 105}`).join(" ");
  const rects = aiData.moments.map((m, i) => `<rect class="m ${aiSel.has(i) ? "sel" : ""}" data-i="${i}" x="${m.start / dur * 1000}" y="0"
      width="${Math.max(4, (m.end - m.start) / dur * 1000)}" height="120"><title>${fmtTime(m.start)} ${esc(m.title || "")}</title></rect>`).join("");
  $("#aiChart").innerHTML = rects + `<polyline points="${pts}" fill="none" stroke="#b28cff" stroke-width="1.2" vector-effect="non-scaling-stroke"/>`;
  $$("#aiChart rect.m").forEach((r) => (r.onclick = () =>
    document.querySelector(`.moment[data-i="${r.dataset.i}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" })));
}
function renderMoments() {
  if (!aiData) return;
  const cls = (s) => (s >= 7 ? "hi" : s >= 4 ? "mid" : "lo");
  $("#aiMoments").innerHTML = aiData.moments.map((m, i) => `
    <div class="moment ${aiSel.has(i) ? "sel" : ""}" data-i="${i}">
      <div class="tick" data-tick="${i}">${aiSel.has(i) ? "✓" : ""}</div>
      <div class="head"><span class="time">${fmtTime(m.start)}–${fmtTime(m.end)}</span>
        <span class="muted">${Math.round(m.end - m.start)} сек</span>
        <span class="score ${cls(m.score)}">${m.score}/10</span>
        ${m.risk ? `<span class="risk" title="Может нарушать правила кампании">⚠ ${esc(m.risk)}</span>` : ""}</div>
      <input class="mtitle" data-mt="${i}" value="${esc(aiTitles[i] ?? m.title)}" placeholder="Заголовок для ролика">
      <div class="why">${esc(m.why || (m.text ? "«" + m.text.slice(0, 140) + "…»" : "Громкий всплеск: проверь, что там"))}</div>
      ${(aiChats[i]?.text ?? m.chat_text) ? `<div class="mchat">
        <span class="muted small">💬 сообщение на видео ${m.chat_exact ? "(точное, из записанного чата)" : "(по речи стримера, проверь)"}</span>
        <div class="row"><input class="mnick" data-cn="${i}" value="${esc(aiChats[i]?.nick ?? m.chat_nick ?? "")}" placeholder="ник">
          <input class="mtext" data-ct="${i}" value="${esc(aiChats[i]?.text ?? m.chat_text ?? "")}" placeholder="сообщение (пусто — без плашки)"></div>
      </div>` : ""}
      ${!(aiChats[i]?.text ?? m.chat_text) && m.chat_near?.length ? `<div class="mchat">
        <select data-pick="${i}"><option value="">💬 добавить сообщение из записанного чата…</option>
          ${m.chat_near.map((c, k) => `<option value="${k}">${esc(c.nick)}: ${esc(c.text.slice(0, 80))}</option>`).join("")}</select>
      </div>` : ""}
      <div class="acts" style="grid-column:2">
        <button class="btn" data-watch="${i}">▶ Смотреть${aiData.upload_id ? "" : " на Twitch"}</button>
        <button class="btn" data-shift="${i}" data-d="-10" title="Начать на 10 секунд раньше">−10с в начале</button>
        <button class="btn" data-shift="${i}" data-d="10" title="Закончить на 10 секунд позже">+10с в конце</button>
      </div>
    </div>`).join("");
  $$("#aiMoments [data-tick]").forEach((t) => (t.onclick = () => {
    const i = +t.dataset.tick;
    aiSel.has(i) ? aiSel.delete(i) : aiSel.add(i);
    renderMoments();
  }));
  $$("#aiMoments [data-mt]").forEach((inp) => (inp.oninput = () => (aiTitles[inp.dataset.mt] = inp.value)));
  $$("#aiMoments [data-cn]").forEach((inp) => (inp.oninput = () =>
    ((aiChats[inp.dataset.cn] ||= {}).nick = inp.value)));
  $$("#aiMoments [data-ct]").forEach((inp) => (inp.oninput = () =>
    ((aiChats[inp.dataset.ct] ||= {}).text = inp.value)));
  $$("#aiMoments [data-pick]").forEach((sel) => (sel.onchange = () => {
    const m = aiData.moments[+sel.dataset.pick], c = m.chat_near[+sel.value];
    if (c) { aiChats[sel.dataset.pick] = { nick: c.nick, text: c.text }; m.chat_exact = true; renderMoments(); }
  }));
  $$("#aiMoments [data-watch]").forEach((b) => (b.onclick = () => {
    const m = aiData.moments[+b.dataset.watch];
    if (aiData.upload_id) return watchFile(m);
    openTwitch(`${aiData.url.split("?")[0]}?t=${twTime(m.start)}`);
  }));
  $$("#aiMoments [data-shift]").forEach((b) => (b.onclick = () => {
    const m = aiData.moments[+b.dataset.shift], d = +b.dataset.d;
    if (d < 0) m.start = Math.max(0, m.start + d); else m.end = Math.min(aiData.duration, m.end + d);
    renderMoments();
  }));
  $("#aiSelAll").checked = aiData.moments.length && aiSel.size === aiData.moments.length;
  drawChart();
  updateMakeBtn();
}
$("#aiSelAll").onchange = (e) => {
  aiSel.clear();
  if (e.target.checked) aiData.moments.forEach((_, i) => aiSel.add(i));
  renderMoments();
};
async function loadHistory() {
  const d = await api("/api/analyses").catch(() => ({ analyses: [] }));
  $("#aiHistoryBox").classList.toggle("hidden", !d.analyses.length);
  $("#aiHistory").innerHTML = d.analyses.map((a) => `<div class="hist" data-id="${esc(a.id)}">
    <span>${esc(a.title)}</span><span class="muted">${esc(a.channel)} · ${a.count} моментов${a.ai ? "" : " · без ИИ"}</span></div>`).join("");
  $$("#aiHistory .hist").forEach((h) => (h.onclick = () => loadAnalysis(h.dataset.id)));
}

// ---------- настройки: кампании ----------
function bindRange(id, fmt = (v) => v) {
  const el = $("#" + id), o = $("#" + id + "O");
  const upd = () => (o.textContent = fmt(el.value));
  el.addEventListener("input", upd);
  upd();
}
function loadCampForm(id) {
  editCamp = id;
  const c = camp(id);
  $("#campSel").value = id;
  $("#cName").value = c.name;
  $("#cChannel").value = c.channel || "";
  $("#cDesc").value = c.description || "";
  $("#cTags").value = (c.hashtags || []).join(" ");
  $("#cLayout").value = c.layout;
  $("#cTitleStyle").value = c.title_style || "yellow";
  $("#cTitleSize").value = c.title_size || 74;
  $("#cTitleOn").checked = !!c.title_on_video;
  $("#cSubs").checked = !!c.subtitles;
  $("#cShare").value = c.webcam_height_share;
  $("#cGameX").value = c.game_center_x;
  ["cTitleSize", "cShare", "cGameX"].forEach((x) => $("#" + x).dispatchEvent(new Event("input")));
  drawRects();
}
function readCampForm() {
  const c = camp(editCamp);
  Object.assign(c, {
    name: $("#cName").value.trim() || c.name,
    channel: $("#cChannel").value.trim().replace(/^.*twitch\.tv\//, "").replace(/\/$/, ""),
    description: $("#cDesc").value,
    hashtags: $("#cTags").value.split(/[\s,]+/).map((t) => t.replace(/^#/, "")).filter(Boolean),
    layout: $("#cLayout").value,
    title_style: $("#cTitleStyle").value,
    title_size: +$("#cTitleSize").value,
    title_on_video: $("#cTitleOn").checked,
    subtitles: $("#cSubs").checked,
    webcam_height_share: +$("#cShare").value,
    game_center_x: +$("#cGameX").value,
  });
}
$("#campSel").onchange = () => { readCampForm(); loadCampForm($("#campSel").value); };
$("#campNew").onclick = () => {
  const name = prompt("Название кампании (например: Mr.Biznes)");
  if (!name) return;
  readCampForm();
  let id = name.toLowerCase().replace(/[^a-z0-9а-яё]+/gi, "_").replace(/^_|_$/g, "") || "camp";
  while (cfg.campaigns[id]) id += "_2";
  cfg.campaigns[id] = JSON.parse(JSON.stringify({ ...camp("default"), name, channel: "", blur_regions: [] }));
  fillSelects();
  loadCampForm(id);
  toast("Кампания создана. Заполни поля и нажми «Сохранить настройки»");
};
$("#campDel").onclick = () => {
  if (Object.keys(cfg.campaigns).length < 2) return toast("Нужна хотя бы одна кампания", true);
  if (!confirm(`Удалить кампанию «${camp(editCamp).name}»?`)) return;
  delete cfg.campaigns[editCamp];
  fillSelects();
  loadCampForm(Object.keys(cfg.campaigns)[0]);
  toast("Удалено. Нажми «Сохранить настройки»");
};

// ---------- разметка вебки и рекламы ----------
const camBox = $("#camBox"), camImg = $("#camImg");
$$("#markMode button").forEach((b) => (b.onclick = () => {
  markMode = b.dataset.mode;
  $$("#markMode button").forEach((x) => x.classList.toggle("active", x === b));
}));
function setCamImage(url) {
  camImg.src = url;
  $("#camEmpty").classList.add("hidden");
  openTab("settings");
  setTimeout(() => camBox.scrollIntoView({ behavior: "smooth", block: "center" }), 50);
  toast("Выдели мышкой вебку, потом переключись на «Замазать рекламу» и выдели баннеры");
}
camImg.onload = drawRects;
window.addEventListener("resize", drawRects);
const pct = (r) => `left:${r.x * 100}%;top:${r.y * 100}%;width:${r.w * 100}%;height:${r.h * 100}%`;
function drawRects() {
  if (!cfg || !editCamp) return;
  const c = camp(editCamp);
  const show = !!camImg.naturalWidth;
  $("#rects").innerHTML = !show ? "" :
    `<div class="rect cam" style="${pct(c.webcam)}"><span>вебка</span></div>` +
    (c.blur_regions || []).map((r, i) => `<div class="rect ad" style="${pct(r)}"><span>реклама ${i + 1}</span></div>`).join("");
  $("#adList").innerHTML = (c.blur_regions || []).map((_, i) =>
    `<span class="chip" data-i="${i}" title="Убрать">реклама ${i + 1} ×</span>`).join("");
  $$("#adList .chip").forEach((ch) => (ch.onclick = () => { c.blur_regions.splice(+ch.dataset.i, 1); drawRects(); }));
}
const round = (w) => Object.fromEntries(Object.entries(w).map(([k, v]) => [k, Math.round(v * 1000) / 1000]));
camBox.addEventListener("mousedown", (e) => {
  if (!camImg.naturalWidth) return;
  e.preventDefault();
  const r = camImg.getBoundingClientRect();
  const sx = (e.clientX - r.left) / r.width, sy = (e.clientY - r.top) / r.height;
  const c = camp(editCamp);
  c.blur_regions = c.blur_regions || [];
  let adIndex = null;
  const move = (ev) => {
    const x = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
    const y = Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height));
    const rect = round({ x: Math.min(sx, x), y: Math.min(sy, y), w: Math.abs(x - sx), h: Math.abs(y - sy) });
    if (rect.w < 0.02 || rect.h < 0.02) return;
    if (markMode === "cam") c.webcam = rect;
    else if (adIndex === null) { c.blur_regions.push(rect); adIndex = c.blur_regions.length - 1; }
    else c.blur_regions[adIndex] = rect;
    drawRects();
  };
  const up = () => {
    window.removeEventListener("mousemove", move);
    window.removeEventListener("mouseup", up);
    toast("Отмечено. Не забудь «Сохранить настройки»");
  };
  window.addEventListener("mousemove", move);
  window.addEventListener("mouseup", up);
});

// ---------- общие настройки ----------
function fillSettings() {
  const b = cfg.banner, s = cfg.subtitles;
  $("#bEnabled").checked = b.enabled !== false;
  $("#bPos").value = b.position;
  $("#bWidth").value = b.width;
  $("#bMargin").value = b.margin;
  $("#sFont").value = s.font;
  $("#sSize").value = s.size;
  $("#sWords").value = s.words_per_line;
  $("#sColor").value = "#" + s.color;
  $("#sHl").value = "#" + s.highlight;
  $("#sPos").value = s.position_y;
  $("#sUpper").checked = s.uppercase;
  fillGame(cfg.game || {});
  const cr = cfg.chat_record || {};
  $("#crEnabled").checked = cr.enabled !== false;
  $("#crChannels").value = (cr.channels || []).join(", ");
  loadChatStatus();
  $("#encoder").value = cfg.encoder;
  $("#maxDur").value = cfg.max_duration;
  $("#minViews").value = cfg.min_views;
  ["bWidth", "bMargin", "sSize", "sPos"].forEach((x) => $("#" + x).dispatchEvent(new Event("input")));
  loadCampForm(editCamp && cfg.campaigns[editCamp] ? editCamp : $("#jCampaign").value);
  loadBanner();
}
function readSettings() {
  readCampForm();
  Object.assign(cfg.banner, {
    enabled: $("#bEnabled").checked, position: $("#bPos").value,
    width: +$("#bWidth").value, margin: +$("#bMargin").value,
  });
  Object.assign(cfg.subtitles, {
    font: $("#sFont").value || "Arial Black", size: +$("#sSize").value,
    words_per_line: +$("#sWords").value || 2, color: $("#sColor").value.slice(1).toUpperCase(),
    highlight: $("#sHl").value.slice(1).toUpperCase(), position_y: +$("#sPos").value, uppercase: $("#sUpper").checked,
  });
  cfg.game = readGame();
  cfg.chat_record = { enabled: $("#crEnabled").checked,
    channels: $("#crChannels").value.split(/[,\s]+/).map((x) => x.trim().replace(/^[@#]/, "").toLowerCase()).filter(Boolean) };
  cfg.encoder = $("#encoder").value;
  cfg.max_duration = +$("#maxDur").value || 90;
  cfg.min_views = +$("#minViews").value || 0;
  cfg.campaign = $("#jCampaign").value;
}
async function loadChatStatus() {
  const s = await api("/api/chat/status").catch(() => null);
  if (!s) return;
  const days = (s.days || []).slice(-5).map((d) => `${d.channel} ${d.day}: ${(d.size / 1024).toFixed(0)} КБ`).join(" · ");
  $("#crStatus").innerHTML = !s.channels.length ? "Выключено." :
    (s.connected ? `✅ Подключено к чату: ${esc(s.channels.join(", "))}. Записано за этот запуск: ${s.count}.`
      : `⚠ Нет связи с чатом${s.error ? ": " + esc(s.error) : ""}. Пробую снова…`) + (days ? `<br>Сохранено: ${esc(days)}` : "");
}

// ---------- залипалка ----------
const GAME_FIELDS = [["gRings", "rings", 8], ["gGap", "gap", 40], ["gSpin", "spin", 1], ["gGrav", "gravity", 1],
  ["gBall", "ball_size", 1], ["gMax", "max_balls", 12]];
function fillGame(g) {
  GAME_FIELDS.forEach(([id, key, def]) => { $("#" + id).value = g[key] ?? def; $("#" + id).dispatchEvent(new Event("input")); });
  $("#gTheme").value = g.theme || "random";
  const on = g.types?.length ? g.types : Object.keys(gameTypes);
  $("#gTypes").innerHTML = Object.entries(gameTypes).map(([k, v]) =>
    `<label class="check"><input type="checkbox" value="${k}" ${on.includes(k) ? "checked" : ""}> ${esc(v)}</label>`).join("");
}
function readGame() {
  const g = {};
  GAME_FIELDS.forEach(([id, key]) => (g[key] = +$("#" + id).value));
  g.theme = $("#gTheme").value;
  g.types = [...document.querySelectorAll("#gTypes input:checked")].map((x) => x.value);
  if (!g.types.length) g.types = Object.keys(gameTypes);
  return g;
}
GAME_FIELDS.forEach(([id]) => ($("#" + id).oninput = () => ($("#" + id + "O").textContent = $("#" + id).value)));
let gameSeed = 1, gameTypes = {};
async function showGame() {
  const btn = $("#gShow");
  btn.disabled = true;
  btn.innerHTML = `<span class="spin"></span>Рисую`;
  try {
    const r = await fetch("/api/game/preview", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ game: readGame(), seed: gameSeed++ }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Ошибка");
    const v = $("#gPrev");
    if (v.src) URL.revokeObjectURL(v.src);
    v.src = URL.createObjectURL(await r.blob());
    $("#gPrevHint").classList.add("hidden");
  } catch (e) { toast(e.message, true); }
  btn.disabled = false;
  btn.textContent = "▶ Показать";
}
$("#gShow").onclick = showGame;
$("#gRandom").onclick = async () => {
  fillGame({ ...readGame(), ...(await api("/api/game/random")) });
  showGame();
};

$("#saveSettings").onclick = async () => {
  readSettings();
  try {
    await api("/api/config", { json: cfg });
    toast("Настройки сохранены");
    const jc = $("#jCampaign").value;
    fillSelects();
    $("#jCampaign").value = jc;
    applyCampaignDefaults();
    loadCampForm(editCamp);  // списки перестроились — вернуть значения формы
  } catch (e) { toast(e.message, true); }
};
$("#saveKey").onclick = async () => {
  const k = $("#groqKey").value.trim();
  if (!k) return toast("Вставь ключ", true);
  await api("/api/key", { json: { groq: k } });
  $("#groqKey").value = "";
  toast("Ключ сохранён, субтитры доступны");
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
  try { await api("/api/banner", { method: "POST", body: fd }); toast("Баннер загружен"); loadBanner(); }
  catch (err) { toast(err.message, true); }
  e.target.value = "";
};
$("#bannerDel").onclick = async () => { await api("/api/banner", { method: "DELETE" }); loadBanner(); };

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
    const campName = cfg?.campaigns?.[j.campaign]?.name;
    rec.el.innerHTML = `${media}
      <div class="body">
        <div class="title">${esc(j.title)}<span class="badge ${j.status}">${LABEL[j.status]}</span></div>
        <div class="stage">${esc(j.status === "done" ? [campName, j.folder + period].filter(Boolean).join(" · ") : j.stage)}</div>
        ${j.status === "done" ? `<textarea readonly rows="3">${esc(j.description)}</textarea>` : ""}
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

// ---------- старт ----------
bindRange("bWidth"); bindRange("bMargin"); bindRange("sSize"); bindRange("sPos");
bindRange("cTitleSize"); bindRange("cShare", (v) => Math.round(v * 100) + "%"); bindRange("cGameX", (v) => Math.round(v * 100) + "%");
(async () => {
  try {
    await loadStatus();
    fillSelects();
    applyCampaignDefaults();
    fillSettings();
    loadMemes();
  } catch (e) { toast("Не удалось подключиться к программе: " + e.message, true); }
  openTab("new");
  loadHistory();
  pollAnalysis();
  refreshJobs();
  setInterval(refreshJobs, 1500);
})();
