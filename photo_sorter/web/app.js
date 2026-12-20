"use strict";
/* Gallery front-end: sidebar filters, free search, cards, lightbox,
   selection, scan jobs with live progress, approved deletion. */
const TOKEN = window.__TOKEN__;
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

const state = {
  view: "all", source: "", category: "", person: "", q: "",
  sort: "new", offset: 0, total: 0, hasMore: false,
  showSoftware: localStorage.getItem("photo-sorter-show-software") === "1",
  photos: [], selected: new Set(), lbIndex: -1, loading: false,
};

const QUICK = ["אני+בחורה", "אישה+ים", "בחורה בלונדינית", "צנוע",
               "לא צנוע", "אפייה", "פסטיבל", "חברים", "מסמכים"];

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g,
    (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;",
             '"': "&quot;", "'": "&#39;"}[c]));
}
function fmtBytes(n) {
  if (!n) return "0";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n >= 100 ? 0 : 1)} ${u[i]}`;
}
function fmtDate(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleDateString("he-IL",
    {day: "numeric", month: "short", year: "numeric"});
}
function toast(msg, kind = "success") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.classList.add("out");
                     setTimeout(() => el.remove(), 320); }, 5200);
}
async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: {"Content-Type": "application/json",
              "X-Photo-Token": TOKEN, ...(options.headers || {})},
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `שגיאה ${res.status}`);
  return data;
}

/* ---------------------------------------------------------- loading */
async function load(reset = true) {
  if (state.loading) return;
  state.loading = true;
  if (reset) { state.offset = 0; state.photos = []; }
  const params = new URLSearchParams({
    q: state.q, source: state.source, category: state.category,
    person: state.person, view: state.view, sort: state.sort,
    show_software: state.showSoftware ? "1" : "0",
    offset: state.offset, limit: 240,
  });
  try {
    const data = await api(`/api/state?${params}`);
    state.total = data.total;
    state.hasMore = data.has_more;
    state.photos = reset ? data.photos
                         : state.photos.concat(data.photos);
    state.offset += data.photos.length;
    renderSidebar(data);
    renderGrid(reset);
    renderResultLine(data);
    $("#hero").hidden = data.total_index !== 0;
    $("#empty").hidden = !(data.total_index > 0 && data.total === 0);
    $("#load-more-wrap").hidden = !data.has_more;
  } catch (e) {
    toast(e.message, "error");
  } finally {
    state.loading = false;
  }
}

function renderSidebar(data) {
  $("#count-all").textContent = data.stats.photos.toLocaleString("he-IL");
  $("#count-dup").textContent = data.stats.dup_groups.toLocaleString("he-IL");
  $("#count-rec").textContent = data.stats.recommend.toLocaleString("he-IL");
  $("#count-software").textContent =
    (data.stats.software || 0).toLocaleString("he-IL");
  $("#show-software").checked = state.showSoftware;
  $("#stats-line").innerHTML =
    `${data.stats.photos.toLocaleString("he-IL")} תמונות אישיות · ` +
    `${(data.stats.software || 0).toLocaleString("he-IL")} תוכנה/פרויקטים (מוסתרות)<br>` +
    `${fmtBytes(data.stats.bytes)} · ${data.stats.sources} מקורות · ` +
    `${data.stats.dup_copies.toLocaleString("he-IL")} עותקים כפולים` +
    (data.missing_count
      ? `<br>👻 ${data.missing_count.toLocaleString("he-IL")} נעלמו מהמקור (הוסתרו, לא נמחקו — יחזרו אם הקובץ יחזור)`
      : "");

  const sources = $("#sources-list");
  sources.innerHTML = "";
  const allBtn = document.createElement("button");
  allBtn.className = "source-item" + (state.source === "" ? " active" : "");
  allBtn.innerHTML = `🌍 כל המקורות <span class="nav-count">${data.stats.photos}</span>`;
  allBtn.onclick = () => { state.source = ""; load(); };
  sources.appendChild(allBtn);
  for (const s of data.sources) {
    const b = document.createElement("button");
    b.className = "source-item" + (state.source === s.id ? " active" : "");
    b.innerHTML = `${esc(s.label)} <span class="nav-count">${s.count}</span>`;
    b.onclick = () => {
      state.source = state.source === s.id ? "" : s.id;
      load();
    };
    sources.appendChild(b);
  }

  const people = $("#people-list");
  people.innerHTML = data.people.length ? "" :
    `<div class="chip-empty">עוד לא תייגת אנשים.<br>בחר תמונות ולחץ "תייג אדם".</div>`;
  const q = data.queue || {};
  $("#queue-line").textContent = q.pending
    ? `⏳ בתור סריקה עמוקה: ${fmtNum(q.pending)} תמונות (ממשיך ברקע)`
    : "";
  $("#people-names").innerHTML =
    data.people.map((p) => `<option value="${esc(p.name)}">`).join("");
  for (const p of data.people) {
    const b = document.createElement("button");
    b.className = "chip" + (state.person === p.name ? " active" : "");
    b.innerHTML = `👤 ${esc(p.name)}<span class="chip-count">${p.photos}</span>`;
    b.onclick = () => {
      state.person = state.person === p.name ? "" : p.name;
      load();
    };
    people.appendChild(b);
  }

  const cats = $("#categories-list");
  cats.innerHTML = "";
  for (const c of data.categories) {
    const b = document.createElement("button");
    b.className = "chip" + (state.category === c.name ? " active" : "");
    b.innerHTML = `${esc(c.name)}<span class="chip-count">${c.count}</span>`;
    b.onclick = () => {
      state.category = state.category === c.name ? "" : c.name;
      load();
    };
    cats.appendChild(b);
  }
}

function renderResultLine(data) {
  const bits = [];
  if (state.view === "duplicates")
    bits.push(`👯 <b>${data.stats.dup_groups}</b> קבוצות כפילויות`);
  else if (state.view === "software")
    bits.push(`🛠️ <b>${state.total.toLocaleString("he-IL")}</b> תמונות תוכנה/פרויקטים — לטיפול בסוף, שום דבר לא נמחק בלי אישור שלך`);
  else if (state.view === "recommend")
    bits.push(`🧹 <b>${data.stats.recommend}</b> המלצות מחיקה — שום דבר לא נמחק בלי אישור שלך`);
  else bits.push(`מציג <b>${state.total.toLocaleString("he-IL")}</b> תמונות`);
  if (state.q) bits.push(`חיפוש: "<b>${esc(state.q)}</b>"`);
  if (state.category) bits.push(`קטגוריה: <b>${esc(state.category)}</b>`);
  if (state.person) bits.push(`אדם: <b>${esc(state.person)}</b>`);
  if (state.source) bits.push(`מקור: <b>${esc(state.source)}</b>`);
  if (data.count_explanation)
    bits.push(`<span class="count-note" title="${esc(data.count_explanation)}">ℹ️ למה הספירה משתנה?</span>`);
  $("#result-line").innerHTML = bits.join(" · ");
}

function cardEl(photo, index) {
  const card = document.createElement("article");
  card.className = "card" + (state.selected.has(photo.path) ? " selected" : "");
  card.style.animationDelay = `${Math.min(index % 24, 18) * 28}ms`;
  const tags = [
    ...photo.people.map((n) => `<span class="mini-tag person">👤 ${esc(n)}</span>`),
    ...photo.tags.slice(0, 3).map((t) =>
      `<span class="mini-tag">${esc(t.tag)}</span>`),
  ].join("");
  const reason = photo.reason
    ? `<div class="card-reason${photo.reason.includes("לשמירה") ? " keep" : ""}">${esc(photo.reason)}</div>`
    : "";
  const preview = photo.cloud_only
    ? `<div class="cloud-card" title="${esc(photo.preview_label || "")}">
         <div class="cloud-icon">☁️</div>
         <div class="cloud-title">בענן בלבד</div>
         <div class="cloud-sub">${esc(photo.source_label || "ענן")}<br>התמונה לא ירדה למחשב</div>
       </div>`
    : `<img class="thumb" loading="lazy" src="${photo.thumb}" alt="${esc(photo.name)}"
         onerror="this.outerHTML='<div class=&quot;cloud-card&quot;><div class=&quot;cloud-icon&quot;>🖼️</div><div class=&quot;cloud-title&quot;>אין תצוגה מקדימה</div><div class=&quot;cloud-sub&quot;>הקובץ לא זמין מקומית כרגע</div></div>'">`;
  card.innerHTML = `
    <div class="thumb-wrap">
      ${preview}
      <span class="check">✓</span>
      <span class="source-badge${photo.synced_source ? " cloud" : ""}" title="${esc(photo.origin_label || photo.source_label)}">${esc(photo.origin_label || photo.source_label)}</span>
      ${photo.is_software ? `<span class="software-badge" title="${esc(photo.software_reason || "")}">🛠️ תוכנה/פרויקט</span>` : ""}
      ${photo.dup_group ? `<span class="dup-badge">קבוצה ${photo.dup_group}</span>` : ""}
    </div>
    <div class="card-body">
      <div class="card-name" title="${esc(photo.path)}">${esc(photo.name)}</div>
      <div class="card-meta">${fmtDate(photo.mtime)} · ${fmtBytes(photo.size)}${
        photo.width ? ` · ${photo.width}×${photo.height}` : ""}</div>
      ${tags ? `<div class="card-tags">${tags}</div>` : ""}
      ${reason}
    </div>`;
  card.querySelector(".check").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleSelect(photo.path, card);
  });
  card.addEventListener("click", () => openLightbox(index));
  card.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    toggleSelect(photo.path, card);
  });
  return card;
}

function renderGrid(reset) {
  const grid = $("#grid");
  if (reset) grid.innerHTML = "";
  const start = reset ? 0 : grid.children.length;
  const frag = document.createDocumentFragment();
  state.photos.slice(start).forEach((photo, i) =>
    frag.appendChild(cardEl(photo, start + i)));
  grid.appendChild(frag);
  updateSelectionBar();
}

/* ---------------------------------------------------------- selection */
function toggleSelect(path, card) {
  if (state.selected.has(path)) state.selected.delete(path);
  else state.selected.add(path);
  if (card) card.classList.toggle("selected", state.selected.has(path));
  updateSelectionBar();
}
function updateSelectionBar() {
  const n = state.selected.size;
  $("#selection-bar").hidden = n === 0;
  $("#selection-count").textContent = `נבחרו ${n} תמונות`;
}
$("#sel-clear").onclick = () => {
  state.selected.clear();
  $$(".card.selected").forEach((c) => c.classList.remove("selected"));
  updateSelectionBar();
};

/* ---------------------------------------------------------- confirm modal */
let confirmResolve = null;
function askConfirm({title, text, input = null, permanent = false,
                     okText = "אישור", danger = false}) {
  if (confirmResolve) closeConfirm(null);   // never stack dialogs
  $("#confirm-title").textContent = title;
  $("#confirm-text").textContent = text;
  $("#confirm-field").hidden = !input;
  $("#confirm-input").value = input ? (input.value || "") : "";
  if (input) $("#confirm-label").textContent = input.label;
  $("#confirm-permanent-wrap").hidden = !permanent;
  $("#confirm-permanent").checked = false;
  const ok = $("#confirm-ok");
  ok.textContent = okText;
  ok.className = "primary-btn" + (danger ? " danger" : "");
  $("#confirm-dialog").hidden = false;
  if (input) setTimeout(() => $("#confirm-input").focus(), 60);
  return new Promise((resolve) => { confirmResolve = resolve; });
}
function closeConfirm(value) {
  $("#confirm-dialog").hidden = true;
  if (confirmResolve) confirmResolve(value);
  confirmResolve = null;
}
$("#confirm-cancel").onclick = () => closeConfirm(null);
$("#confirm-ok").onclick = () => {
  if ($("#confirm-dialog").hidden) return;
  closeConfirm({
    input: $("#confirm-input").value.trim(),
    permanent: $("#confirm-permanent").checked,
  });
};
$("#confirm-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#confirm-ok").click();
});

async function tagSelected(paths) {
  if (!paths.length) return toast("בחר תמונות קודם (לחיצה על ✓)", "error");
  const answer = await askConfirm({
    title: "🏷️ מי בתמונות?",
    text: `תיוג שם ל-${paths.length} תמונות. אחר כך אפשר לחפש לפי השם, למשל "תמונות שלי עם טאטי".`,
    input: {label: "שם האדם"}, okText: "תייג",
  });
  if (!answer || !answer.input) return;
  try {
    const r = await api("/api/tag-person", {
      method: "POST",
      body: JSON.stringify({paths, name: answer.input}),
    });
    toast(`תויגו ${r.tagged} תמונות בשם ${r.name} 🏷️`);
    load();
  } catch (e) { toast(e.message, "error"); }
}

async function deleteSelected(paths, everywhere) {
  if (!paths.length) return toast("בחר תמונות קודם (לחיצה על ✓)", "error");
  let previewText = "";
  try {
    const pv = await api("/api/delete-preview", {
      method: "POST",
      body: JSON.stringify({paths, everywhere}),
    });
    const lines = pv.copies.map((c) =>
      `• ${c.label}: ${c.delete_effect}`);
    if (pv.spreads.length) lines.push("🌍 יתפשט: " + pv.spreads.join(" | "));
    if (pv.survives.length) lines.push("⚠️ יישאר: " + pv.survives.join(" | "));
    previewText = `\n\n🗺️ מפת מקור (${pv.copy_count} עותקים ידועים):\n` +
      lines.join("\n");
  } catch (e) { /* preview is advisory; confirm still required */ }
  const answer = await askConfirm({
    title: everywhere ? "🌍 למחוק מכל המקורות?" : "🗑️ למחוק תמונות?",
    text: (everywhere
      ? `יימחקו כל העותקים הידועים של ${paths.length} התמונות. עותקים מקומיים עוברים לפח מקומי וניתנים לשחזור.`
      : `${paths.length} תמונות יועברו לפח המקומי. אפשר לשחזר בכל רגע מהכפתור "שחזר מהפח".`)
      + previewText,
    permanent: true, okText: "כן, מחק", danger: true,
  });
  if (!answer) return;
  try {
    const r = await api("/api/delete", {
      method: "POST",
      body: JSON.stringify({paths, everywhere, confirm: true,
                            permanent: answer.permanent}),
    });
    state.selected.clear();
    closeLightbox();
    toast(`נמחקו ${r.deleted} קבצים (${r.copies} עותקים) 🗑️`);
    load();
  } catch (e) { toast(e.message, "error"); }
}
$("#sel-tag").onclick = () => tagSelected([...state.selected]);
$("#sel-delete").onclick = () => deleteSelected([...state.selected], false);
$("#sel-delete-everywhere").onclick =
  () => deleteSelected([...state.selected], true);

/* ---------------------------------------------------------- lightbox */
function openLightbox(index) {
  state.lbIndex = index;
  const photo = state.photos[index];
  if (!photo) return;
  const img = $("#lb-img");
  let cloudBox = $("#lb-cloud");
  if (!cloudBox) {
    cloudBox = document.createElement("div");
    cloudBox.id = "lb-cloud"; cloudBox.className = "cloud-card lb-cloud";
    img.parentNode.insertBefore(cloudBox, img);
  }
  if (photo.cloud_only) {
    img.hidden = true; img.removeAttribute("src");
    cloudBox.hidden = false;
    cloudBox.innerHTML = `<div class="cloud-icon">☁️</div>
      <div class="cloud-title">בענן בלבד</div>
      <div class="cloud-sub">${esc(photo.preview_label || "התמונה לא ירדה למחשב")}</div>`;
  } else {
    cloudBox.hidden = true; img.hidden = false;
    img.onerror = () => { img.hidden = true; cloudBox.hidden = false;
      cloudBox.innerHTML = `<div class="cloud-icon">🖼️</div>
        <div class="cloud-title">אין תצוגה מקדימה</div>
        <div class="cloud-sub">הקובץ לא זמין מקומית כרגע</div>`; };
    img.src = photo.thumb;
    const full = new Image();
    full.onload = () => { if (state.lbIndex === index) img.src = photo.image; };
    full.src = photo.image;
  }
  $("#lb-name").textContent = photo.name;
  $("#lb-caption").textContent =
    `${index + 1} מתוך ${state.photos.length} מוצגות`;
  $("#lb-meta").innerHTML =
    `${esc(photo.origin_label || photo.source_label)}<br>` +
    (photo.is_software ? `🛠️ תמונת תוכנה/פרויקט — ${esc(photo.software_reason || "")} · לטיפול בסוף<br>` : "") +
    `📅 ${fmtDate(photo.mtime)}<br>` +
    `📐 ${photo.width || "?"}×${photo.height || "?"} · ${fmtBytes(photo.size)}` +
    (photo.remote_path ? `<br>📱 ${esc(photo.remote_path)}` : "");
  $("#lb-tags").innerHTML = [
    ...photo.people.map((n) => `<span class="chip">👤 ${esc(n)}</span>`),
    ...photo.tags.map((t) => `<span class="chip">${esc(t.tag)}</span>`),
  ].join("") || `<span class="chip-empty">אין תגים עדיין</span>`;
  $("#lb-caption-text").textContent = photo.caption || "";
  $("#lb-path").textContent = photo.path;
  const originBody = $("#lb-origin-body");
  originBody.textContent = "טוען מפת מקור…";
  api(`/api/origin?path=${encodeURIComponent(photo.path)}`)
    .then((map) => {
      if (state.lbIndex !== index) return;
      originBody.innerHTML =
        `<div>${map.copy_count} עותקים ידועים באינדקס</div>` +
        map.copies.map((c) => `<div class="origin-copy">
          <b>${esc(c.label)}</b>
          <div class="origin-path">${esc(c.remote_path || c.path)}</div>
          ${c.spreads_to.length ? `<div>מתפזר ל: ${esc(c.spreads_to.join(" · "))}</div>` : ""}
          <div>מחיקה מכאן: ${esc(c.delete_effect)}</div>
        </div>`).join("") +
        map.warnings.map((w) =>
          `<div class="origin-warn">⚠️ ${esc(w)}</div>`).join("");
    })
    .catch((e) => { originBody.textContent = e.message; });
  $("#lb-select").textContent =
    state.selected.has(photo.path) ? "✓ נבחרה — בטל בחירה" : "בחר תמונה";
  $("#lightbox").hidden = false;
  document.body.style.overflow = "hidden";
}
function closeLightbox() {
  $("#lightbox").hidden = true;
  state.lbIndex = -1;
  document.body.style.overflow = "";
}
function lbStep(delta) {
  const next = state.lbIndex + delta;
  if (next >= 0 && next < state.photos.length) openLightbox(next);
  else if (delta > 0 && state.hasMore) {
    load(false).then(() => openLightbox(state.lbIndex + 1));
  }
}
$("#lb-close").onclick = closeLightbox;
$(".lb-backdrop").onclick = closeLightbox;
$("#lb-prev").onclick = () => lbStep(-1);
$("#lb-next").onclick = () => lbStep(1);
$("#lb-select").onclick = () => {
  const photo = state.photos[state.lbIndex];
  toggleSelect(photo.path, null);
  renderGrid(true);
  openLightbox(state.lbIndex);
};
$("#lb-tag").onclick = () =>
  tagSelected([state.photos[state.lbIndex].path]);
$("#lb-delete").onclick = () =>
  deleteSelected([state.photos[state.lbIndex].path], false);
$("#lb-reveal").onclick = async () => {
  try {
    const r = await api("/api/reveal", {
      method: "POST",
      body: JSON.stringify({path: state.photos[state.lbIndex].path}),
    });
    if (r.error) toast(r.error, "error");
  } catch (e) { toast(e.message, "error"); }
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    // Close only the topmost layer, and always settle the promise.
    if (!$("#confirm-dialog").hidden) closeConfirm(null);
    else if (!$("#approve-dialog").hidden) $("#approve-dialog").hidden = true;
    else if (!$("#engines-dialog").hidden) $("#engines-dialog").hidden = true;
    else if (!$("#faces-dialog").hidden) $("#faces-dialog").hidden = true;
    else if (!$("#scan-dialog").hidden) $("#scan-dialog").hidden = true;
    else if (!$("#lightbox").hidden) closeLightbox();
    return;
  }
  if (!$("#lightbox").hidden) {
    if (e.key === "ArrowLeft") lbStep(1);    // RTL: left = next
    if (e.key === "ArrowRight") lbStep(-1);
  }
  if (e.key === "/" && document.activeElement !== $("#search")) {
    e.preventDefault();
    $("#search").focus();
  }
});

/* ---------------------------------------------------------- filters */
$$(".nav-item").forEach((btn) => {
  btn.onclick = () => {
    $$(".nav-item").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.view = btn.dataset.view;
    $("#sidebar").classList.remove("open");
    load();
  };
});
let searchTimer = null;
$("#search").addEventListener("input", (e) => {
  $("#search-clear").hidden = !e.target.value;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.q = e.target.value.trim();
    load();
  }, 320);
});
$("#search-clear").onclick = () => {
  $("#search").value = "";
  $("#search-clear").hidden = true;
  state.q = "";
  load();
};
$("#sort").onchange = (e) => { state.sort = e.target.value; load(); };
$("#show-software").onchange = (e) => {
  state.showSoftware = e.target.checked;
  localStorage.setItem("photo-sorter-show-software",
                       state.showSoftware ? "1" : "0");
  load();
};
$("#empty-clear").onclick = () => {
  state.q = state.source = state.category = state.person = "";
  $("#search").value = "";
  load();
};
$("#load-more").onclick = () => load(false);
new IntersectionObserver((entries) => {
  if (entries[0].isIntersecting && state.hasMore && !state.loading)
    load(false);
}).observe($("#grid-sentinel"));

const chips = $("#quick-chips");
for (const q of QUICK) {
  const b = document.createElement("button");
  b.className = "chip";
  b.textContent = q;
  b.onclick = () => {
    $("#search").value = q;
    $("#search-clear").hidden = false;
    state.q = q;
    load();
  };
  chips.appendChild(b);
}

/* ---------------------------------------------------------- theme / menu */
function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("photo-sorter-theme", theme);
  $("#theme-btn").textContent =
    theme === "dark" ? "☀️ מצב בהיר" : "🌙 מצב כהה";
}
$("#theme-btn").onclick = () =>
  setTheme(document.documentElement.dataset.theme === "dark"
           ? "light" : "dark");
setTheme(localStorage.getItem("photo-sorter-theme") || "dark");
$("#menu-btn").onclick = () => $("#sidebar").classList.toggle("open");

/* --------------------------------------- cloud accounts 2.1.0 regular */
let cloudState = null;
const CLOUD_SCAN_PROVIDER = {cloud_drive: "google-drive",
  cloud_onedrive: "onedrive", cloud_dropbox: "dropbox"};
async function fetchCloudAccounts() {
  cloudState = await api("/api/cloud/accounts");
  const badge = $("#cloud-badge");
  const n = (cloudState.attention || []).length;
  badge.hidden = !n;
  badge.textContent = n ? String(n) : "";
  return cloudState;
}
function cloudProvider(id) {
  return (cloudState?.providers || []).find((p) => p.id === id);
}
async function openCloudAccounts(focusId = "") {
  $("#scan-dialog").hidden = true;
  $("#approve-dialog").hidden = true;
  $("#cloud-dialog").hidden = false;
  $("#cloud-providers").textContent = "טוען חשבונות…";
  try {
    await fetchCloudAccounts();
    renderCloudAccounts(focusId);
  } catch (e) {
    $("#cloud-providers").textContent = e.message;
    toast(e.message, "error");
  }
}
async function connectCloud(prov, mode = "regular", opts = {}) {
  const regular = mode !== "advanced";
  const rclone = cloudState?.rclone || {};
  const answer = await askConfirm({
    title: opts.add ? `🔐 להוסיף חשבון ${prov.name} נוסף?`
      : `🔐 לחבר את ${prov.name}?`,
    text: regular
      ? "חיבור רגיל בלחיצה: ייפתח דפדפן לאישור מול השירות. " +
        "מסך האישור יגיד rclone — זה הלקוח המובנה שמחבר בלי " +
        "Azure, בלי כרטיס ובלי Client ID שלך. " +
        (rclone.found
          ? `rclone קיים במחשב (${rclone.path}) וישתמשו בקיים. `
          : "אם rclone לא קיים במחשב, הגלריה תוריד אותו רשמית " +
            "פעם אחת באישור הזה. ") +
        "הגלריה לא מקבלת את הסיסמה שלך, והחיבור לא מוריד שום " +
        "תמונה למחשב." +
        (opts.add ? " אם הדפדפן מחובר לחשבון הקיים, החלף חשבון " +
          "במסך האישור — החשבון הקיים לא ינותק ולא ישתנה." : "")
      : "חיבור מתקדם עם ה-Client ID האישי ששמרת. ייפתח דפדפן " +
        "לאישור מול השירות, בלי הורדת תמונות.",
    okText: "כן, פתח דפדפן לחיבור"});
  if (!answer) return;
  try {
    const r = await api("/api/cloud/connect", {method: "POST",
      body: JSON.stringify({service: prov.service, mode,
        account_id: opts.accountId || "", add: !!opts.add,
        confirm: true})});
    if (r.error) return toast(r.error, "error");
    $("#cloud-dialog").hidden = true;
    renderJob(r.job); pollJob(r.job.id);
  } catch (e) { toast(e.message, "error"); }
}
/* 2.2.0 phones card: ADB status, every phone + state, instructions,
   Wi-Fi ADB, install only when ADB truly missing. */
function renderPhonesCard(wrap) {
  const phones = cloudState.phones || {};
  const adb = phones.adb || {};
  const card = document.createElement("section");
  card.className = "cloud-provider phones-card";
  card.id = "cloud-phones";
  const ready = phones.ready_count || 0;
  const status = !adb.found ? ["off", "○ ADB לא נמצא במחשב"]
    : ready ? ["ok", `● ${ready} טלפון/ים מוכנים`]
    : (phones.devices || []).length ? ["off", "○ מחכה לאישור בטלפון"]
    : ["off", "○ לא מחובר טלפון"];
  card.innerHTML =
    `<div class="cloud-head"><span class="cloud-icon">📱</span>` +
    `<h3>טלפונים (ADB) — אפשר כמה במקביל</h3>` +
    `<span class="cloud-pill ${status[0]}">${status[1]}</span></div>` +
    `<p class="cloud-desc">${esc(phones.summary || "")}</p>` +
    (adb.found
      ? `<div class="cloud-evidence">✅ ADB קיים במחשב: ` +
        `<span dir="ltr">${esc(adb.path)}</span> (${esc(adb.source)})` +
        ` — משתמשים בקיים, לא מורידים כלום.</div>`
      : `<div class="cloud-evidence">🔎 לא נמצא ADB בכל המחשב ` +
        `(נבדקו: ${esc((adb.searched || []).join(", "))}). ` +
        `רק אז אפשר להתקין בלחיצה אחת.</div>`) +
    (phones.error ? `<div class="cloud-evidence">⚠️ ${esc(phones.error)}</div>` : "");
  const list = document.createElement("div");
  list.className = "cloud-accounts-list";
  for (const dev of phones.devices || []) {
    const row = document.createElement("div");
    row.className = "cloud-account-row";
    row.innerHTML =
      `<div class="cloud-account-main"><b>📱 ${esc(dev.label)}</b>` +
      ` · <span dir="ltr">${esc(dev.serial)}</span> · ${esc(dev.connection)}` +
      `<br>${esc(dev.state_label)}` +
      (dev.ready ? `<br>${esc(dev.lock_label || "")}` +
        (dev.screen_on === false ? " · מסך כבוי" : "") +
        (dev.charging ? " · 🔌 בטעינה" : "") +
        (dev.battery_level != null ? ` · 🔋 ${dev.battery_level}%` : "") +
        `<br><span class="cloud-account-sub">סריקת רקע עם מסך ` +
        `כבוי/נעול אפשרית אחרי אישור ראשון.</span>` : "") +
      `<br><span class="cloud-account-sub">${esc(dev.action)}</span></div>`;
    const rowActions = document.createElement("div");
    rowActions.className = "cloud-actions";
    if (dev.ready) {
      const scanBtn = document.createElement("button");
      scanBtn.className = "soft-btn";
      scanBtn.textContent = "🔎 אתר תמונות בטלפון הזה";
      scanBtn.onclick = () => startScan("phone", {serial: dev.serial});
      rowActions.appendChild(scanBtn);
    }
    row.appendChild(rowActions);
    list.appendChild(row);
  }
  if (!(phones.devices || []).length && adb.found) {
    list.innerHTML = `<p class="cloud-desc">אין טלפון מחובר כרגע. ` +
      `חבר USB עם USB debugging ואשר RSA בטלפון, או חבר ב-Wi-Fi למטה.</p>`;
  }
  card.appendChild(list);
  const actions = document.createElement("div");
  actions.className = "cloud-actions";
  const checkBtn = document.createElement("button");
  checkBtn.className = "primary-btn";
  checkBtn.textContent = "🔁 בדוק שוב / חבר טלפון";
  checkBtn.onclick = async () => {
    try {
      cloudState.phones = await api("/api/phones");
      cloudState.adb = cloudState.phones.adb;
      renderCloudAccounts("phones");
      toast(cloudState.phones.summary);
    } catch (e) { toast(e.message, "error"); }
  };
  actions.appendChild(checkBtn);
  if (ready) {
    const allBtn = document.createElement("button");
    allBtn.className = "soft-btn";
    allBtn.textContent = "🔎 אתר תמונות בכל הטלפונים";
    allBtn.onclick = () => startScan("phone");
    actions.appendChild(allBtn);
  }
  if (!adb.found) {
    const installBtn = document.createElement("button");
    installBtn.className = "soft-btn";
    installBtn.textContent = "📱 התקן ADB בלחיצה אחת";
    installBtn.onclick = () => installAdb(installBtn);
    actions.appendChild(installBtn);
  }
  card.appendChild(actions);
  // 2.3.0 background sync: screen off/locked is fine after the
  // one-time approval. Toggles need explicit consent to turn on.
  const bg = document.createElement("div");
  bg.className = "cloud-setup";
  const pset = phones.settings || {};
  bg.innerHTML =
    `<p class="cloud-desc"><b>🌙 סנכרון רקע בלי לפתוח מסך</b><br>` +
    `אחרי אישור ראשון (USB debugging + Allow תמיד מהמחשב הזה, ` +
    `ופתיחת נעילה אחת אחרי הפעלה מחדש של הטלפון) הגלריה ` +
    `סורקת ברקע גם כשהמסך כבוי/נעול. כשהטלפון בטעינה ו/או ` +
    `בבית ב-Wi-Fi ADB היא מושכת לבד רק חדשות/שונות.</p>` +
    `<label><input type="checkbox" data-phone-bg ` +
    `${pset.phone_background_sync ? "checked" : ""}> ` +
    `העברה אוטומטית ברקע כשהטלפון בטעינה/בבית</label>` +
    `<label><input type="checkbox" data-phone-night ` +
    `${pset.phone_background_night_only ? "checked" : ""}> ` +
    `רק בלילה (22:00–07:00)</label>` +
    `<label><input type="checkbox" data-phone-awake ` +
    `${pset.phone_keep_awake ? "checked" : ""}> ` +
    `Keep-awake בזמן סריקה (לא חובה; מסך ער כשהטלפון מחובר ` +
    `לחשמל, מוחזר בסוף)</label>` +
    `<p class="cloud-desc">☁️ חלופה בלי טלפון פתוח בכלל: ` +
    `גיבוי תמונות בטלפון ל-OneDrive/Dropbox + חיבור החשבון ` +
    `למטה — הגלריה סורקת את הענן גם כשהטלפון כבוי. ` +
    `Google Photos דרך Takeout.</p>`;
  const savePhoneSetting = async (key, on, title, text) => {
    if (on) {
      const answer = await askConfirm({title, text,
        okText: "כן, הפעל"});
      if (!answer) { renderCloudAccounts("phones"); return; }
    }
    try {
      await api("/api/settings", {method: "POST",
        body: JSON.stringify({[key]: on})});
      cloudState.phones = await api("/api/phones");
      renderCloudAccounts("phones");
      toast(on ? "הופעל" : "כובה");
    } catch (e) { toast(e.message, "error"); }
  };
  bg.querySelector("[data-phone-bg]").onchange = (e) =>
    savePhoneSetting("phone_background_sync", e.target.checked,
      "🌙 להפעיל סנכרון רקע אוטומטי?",
      "הגלריה תבדוק כל דקה: טלפון מוכן ב-ADB שבטעינה ו/או " +
      "בבית ב-Wi-Fi יסונכרן לבד (רק חדשות/שונות), גם עם מסך " +
      "כבוי/נעול וגם בלילה. המחשב והגלריה צריכים לרוץ. " +
      "אפשר לכבות בכל רגע.");
  bg.querySelector("[data-phone-night]").onchange = (e) =>
    savePhoneSetting("phone_background_night_only", e.target.checked,
      "רק בלילה?", "סנכרון הרקע ירוץ רק 22:00–07:00.");
  bg.querySelector("[data-phone-awake]").onchange = (e) =>
    savePhoneSetting("phone_keep_awake", e.target.checked,
      "☀️ להפעיל Keep-awake בזמן סריקה?",
      "בזמן סריקת טלפון בלבד: svc power stayon (מסך ער " +
      "כשהטלפון מחובר לחשמל/USB), הארכת זמן כיבוי מסך " +
      "ו-wakeup תקופתי. בסוף הסריקה הכול מוחזר למצב הקודם. " +
      "זה לא פותח נעילה ולא עוקף PIN/טביעה.");
  const mdnsBtn = document.createElement("button");
  mdnsBtn.className = "soft-btn";
  mdnsBtn.textContent = "📶 חפש טלפון Wi-Fi בבית וחבר לבד";
  mdnsBtn.onclick = async () => {
    try {
      cloudState.phones = await api("/api/phones/mdns-connect", {
        method: "POST", body: JSON.stringify({confirm: true})});
      const found = (cloudState.phones.mdns || {}).connected || [];
      toast(found.length
        ? `חובר ב-Wi-Fi: ${found.join(", ")}`
        : "לא נמצא טלפון Wi-Fi ADB ברשת. ודא Wireless debugging דולק וצימוד ראשון נעשה.");
      renderCloudAccounts("phones");
    } catch (e) { toast(e.message, "error"); }
  };
  bg.appendChild(mdnsBtn);
  card.appendChild(bg);
  const help = document.createElement("details");
  help.className = "cloud-advanced";
  help.innerHTML = "<summary>איך מחברים טלפון? (USB debugging, אישור RSA, Wi-Fi)</summary>" +
    `<ol class="cloud-steps">${(phones.instructions || [])
      .map((step) => `<li>${esc(step)}</li>`).join("")}</ol>`;
  const wifi = document.createElement("div");
  wifi.className = "cloud-setup";
  wifi.innerHTML =
    `<label>כתובת חיבור Wi-Fi (IP:port ממסך Wireless debugging)` +
    `<input dir="ltr" autocomplete="off" data-wifi-address ` +
    `placeholder="192.168.1.20:37123"></label>` +
    `<label>כתובת צימוד (רק בפעם הראשונה, Pair with pairing code)` +
    `<input dir="ltr" autocomplete="off" data-wifi-pair-address ` +
    `placeholder="192.168.1.20:40231"></label>` +
    `<label>קוד צימוד (6 ספרות, לא נשמר)` +
    `<input dir="ltr" autocomplete="off" inputmode="numeric" ` +
    `data-wifi-pair-code placeholder="123456"></label>`;
  const wifiBtn = document.createElement("button");
  wifiBtn.className = "soft-btn";
  wifiBtn.textContent = "📶 חבר ב-Wi-Fi ADB";
  wifiBtn.onclick = async () => {
    const address = wifi.querySelector("[data-wifi-address]").value.trim();
    if (!address) return toast("הזן כתובת חיבור IP:port מהטלפון", "error");
    const answer = await askConfirm({
      title: "📶 לחבר טלפון ב-Wi-Fi ADB?",
      text: "הטלפון והמחשב חייבים להיות על אותה רשת Wi-Fi, " +
        "ו-Wireless debugging דולק בטלפון. קוד הצימוד משמש " +
        "פעם אחת ולא נשמר.",
      okText: "כן, חבר"});
    if (!answer) return;
    try {
      cloudState.phones = await api("/api/phones/connect-wifi", {
        method: "POST", body: JSON.stringify({
          address,
          pair_address: wifi.querySelector("[data-wifi-pair-address]").value.trim(),
          pair_code: wifi.querySelector("[data-wifi-pair-code]").value.trim(),
          confirm: true})});
      toast((cloudState.phones.log || []).join(" · ") ||
        cloudState.phones.summary);
      renderCloudAccounts("phones");
    } catch (e) { toast(e.message, "error"); }
  };
  wifi.appendChild(wifiBtn);
  help.appendChild(wifi);
  card.appendChild(help);
  wrap.appendChild(card);
}
function renderCloudAccounts(focusId = "") {
  const wrap = $("#cloud-providers");
  wrap.innerHTML = "";
  const attention = cloudState.attention || [];
  const box = $("#cloud-attention");
  box.hidden = !attention.length;
  if (attention.length) {
    const names = attention.map((id) =>
      cloudProvider(id)?.name || id).join(", ");
    box.textContent = `⚠️ זוהה ענן שעדיין לא מחובר לגלריה: ${names}. ` +
      "חבר אותו כאן כדי שהגלריה תראה את התמונות שם ותדע לאן מחיקה " +
      "מתפשטת. החיבור עצמו לא מוריד שום תמונה למחשב.";
  }
  renderPhonesCard(wrap);
  for (const prov of cloudState.providers || []) {
    const card = document.createElement("section");
    card.className = "cloud-provider" +
      (prov.needs_attention ? " attention" : "") +
      (prov.id === focusId ? " focus" : "");
    card.id = `cloud-${prov.id}`;
    const status = prov.connected
      ? ["ok", `● מחובר (${prov.accounts_count || 1} חשבון/ות)`] :
      prov.manual ? ["manual", "ידני · אין API חיצוני"] :
      ["off", "○ לא מחובר"];
    const steps = (prov.setup_steps || []).map(
      (step) => `<li>${esc(step)}</li>`).join("");
    card.innerHTML =
      `<div class="cloud-head"><span class="cloud-icon">${esc(prov.icon)}</span>` +
      `<h3>${esc(prov.name)}</h3>` +
      `<span class="cloud-pill ${status[0]}">${status[1]}</span></div>` +
      `<p class="cloud-desc">${esc(prov.desc)}</p>` +
      (prov.detected_evidence
        ? `<div class="cloud-evidence">🔎 ${esc(prov.detected_evidence)}</div>` : "") +
      `<div class="cloud-perms">` +
      `<p class="cloud-perm">${prov.can_read ? "✅" : "🚫"} ${esc(prov.read_label)}</p>` +
      `<p class="cloud-perm">${prov.can_delete ? "🗑️" : "🚫"} ${esc(prov.delete_label)}</p></div>` +
      (steps ? `<ol class="cloud-steps">${steps}</ol>` : "");
    const actions = document.createElement("div");
    actions.className = "cloud-actions";
    const addBtn = (text, cls, fn) => {
      const b = document.createElement("button");
      b.className = cls; b.textContent = text; b.onclick = fn;
      actions.appendChild(b); return b;
    };
    let advancedEl = null;
    if (prov.setup_url) {
      addBtn("↗ פתח את הענן בדפדפן", "soft-btn",
        () => window.open(prov.setup_url, "_blank", "noopener"));
    }
    if (prov.service && !prov.shares_service) {
      const advanced = document.createElement("details");
      advanced.className = "cloud-advanced";
      advanced.innerHTML = "<summary>מתקדם בלבד: Client ID אישי " +
        "(לא צריך לחיבור רגיל)</summary>";
      const setup = document.createElement("div");
      setup.className = "cloud-setup";
      setup.innerHTML =
        `<label>Client ID / App key` +
        `<input dir="ltr" autocomplete="off" data-cloud-client ` +
        `placeholder="Client ID"></label>` +
        (prov.needs_secret
          ? `<label>Client secret / App secret` +
            `<input dir="ltr" type="password" autocomplete="off" ` +
            `data-cloud-secret placeholder="••••••••"></label>` : "");
      advanced.appendChild(setup);
      const advActions = document.createElement("div");
      advActions.className = "cloud-actions";
      advanced.appendChild(advActions);
      advancedEl = advanced;
      const saveBtn = document.createElement("button");
      saveBtn.className = "soft-btn";
      saveBtn.textContent = "💾 שמור Client ID אישי במחשב";
      advActions.appendChild(saveBtn);
      saveBtn.onclick = async () => {
        const client = setup.querySelector("[data-cloud-client]").value.trim();
        const secret = setup.querySelector("[data-cloud-secret]")?.value || "";
        if (!client) return toast("לחיבור רגיל לא צריך Client ID. " +
          "למתקדם הדבק Client ID קודם", "error");
        try {
          cloudState = await api("/api/cloud/config", {method: "POST",
            body: JSON.stringify({service: prov.service,
              client_id: client, client_secret: secret,
              confirm: true})});
          toast("ה-Client ID האישי נשמר במחשב הזה בלבד.");
          renderCloudAccounts(prov.id);
        } catch (e) { toast(e.message, "error"); }
      };
      if (prov.advanced_configured) {
        const advBtn = document.createElement("button");
        advBtn.className = "soft-btn";
        advBtn.textContent = prov.connected
          ? "➕ הוסף חשבון נוסף עם ה-Client ID שלי (מתקדם)"
          : "חבר עם ה-Client ID שלי (מתקדם)";
        advActions.appendChild(advBtn);
        advBtn.onclick = () => connectCloud(prov, "advanced",
          {add: !!prov.connected});
      }
    }
    if (prov.service && !prov.shares_service) {
      addBtn(prov.connected
          ? "➕ הוסף חשבון נוסף רגיל בדפדפן — בלי Client ID"
          : "🔐 חבר חשבון רגיל בדפדפן — בלי Client ID",
        "primary-btn", () => connectCloud(prov, "regular",
          {add: !!prov.connected}));
      if (prov.connected) {
        addBtn("🔎 אתר תמונות בכל החשבונות (בלי להוריד)",
          "soft-btn",
          () => startScan({"google-drive": "cloud_drive",
            onedrive: "cloud_onedrive",
            dropbox: "cloud_dropbox"}[prov.id] || "all"));
      }
    }
    if (prov.id === "google-photos") {
      addBtn("🌈 ייבא Google Photos דרך Takeout", "soft-btn", () => {
        $("#cloud-dialog").hidden = true;
        $("#scan-dialog").hidden = false;
        toast("בחר Takeout והדבק נתיב ל-ZIP/תיקייה");
      });
    }
    if (prov.manual && prov.id !== "google-photos") {
      addBtn("📱 סרוק את הטלפון ב-ADB", "soft-btn",
        () => startScan("phone"));
    }
    /* 2.2.0: every connected account its own row + actions. */
    if (prov.service && (prov.accounts || []).length) {
      const list = document.createElement("div");
      list.className = "cloud-accounts-list";
      for (const acct of prov.accounts) {
        const row = document.createElement("div");
        row.className = "cloud-account-row";
        const method = acct.method === "rclone"
          ? "חיבור רגיל דרך rclone"
          : acct.method === "advanced" ? "חיבור מתקדם (Client ID שלך)"
          : acct.method === "both" ? "רגיל + מתקדם" : "";
        row.innerHTML =
          `<div class="cloud-account-main"><b>👤 ${esc(acct.display_name)}</b>` +
          (acct.email && acct.email !== acct.display_name
            ? ` · <span dir="ltr">${esc(acct.email)}</span>` : "") +
          (acct.name && acct.name !== acct.display_name
            ? `<br><span class="cloud-account-sub">${esc(acct.name)}</span>` : "") +
          `<br><span class="cloud-account-sub">${acct.connected ? "● מחובר" : "○ לא מחובר"}` +
          `${method ? ` · ${esc(method)}` : ""} · מקור נפרד באינדקס</span></div>`;
        if (!prov.shares_service) {
          const rowActions = document.createElement("div");
          rowActions.className = "cloud-actions";
          const mk = (text, cls, fn) => {
            const b = document.createElement("button");
            b.className = cls; b.textContent = text; b.onclick = fn;
            rowActions.appendChild(b);
          };
          if (acct.connected) {
            mk("🔎 אתר תמונות בחשבון הזה", "soft-btn", () =>
              startScan({"google-drive": "cloud_drive",
                onedrive: "cloud_onedrive",
                dropbox: "cloud_dropbox"}[prov.id] || "all",
                {cloud_account_id: acct.id,
                 cloud_service: prov.service}));
          }
          mk("🔁 חבר מחדש", "soft-btn", () =>
            connectCloud(prov,
              acct.method === "advanced" ? "advanced" : "regular",
              {accountId: acct.id}));
          mk("✏️ שם תצוגה", "soft-btn", async () => {
            const label = prompt(
              "שם תצוגה לחשבון הזה (כדי להבדיל בין חשבונות):",
              acct.label || acct.display_name || "");
            if (label === null) return;
            try {
              cloudState = await api("/api/cloud/rename", {
                method: "POST", body: JSON.stringify({
                  service: prov.service, account_id: acct.id,
                  label, confirm: true})});
              renderCloudAccounts(prov.id);
            } catch (e) { toast(e.message, "error"); }
          });
          mk("נתק חשבון זה", "soft-btn danger-text", async () => {
            const answer = await askConfirm({
              title: `לנתק את ${acct.display_name}?`,
              text: "הניתוק מוחק רק את החיבור של החשבון הזה " +
                "מהמחשב. חשבונות אחרים של אותו שירות לא " +
                "משתנים, ושום תמונה בענן לא נמחקת.",
              okText: "כן, נתק חשבון זה"});
            if (!answer) return;
            try {
              cloudState = await api("/api/cloud/disconnect", {
                method: "POST", body: JSON.stringify({
                  service: prov.service, account_id: acct.id,
                  confirm: true})});
              toast(`נותק: ${acct.display_name}. שאר החשבונות לא נגעו.`);
              renderCloudAccounts(prov.id);
            } catch (e) { toast(e.message, "error"); }
          });
          row.appendChild(rowActions);
        }
        list.appendChild(row);
      }
      if (prov.shares_service) {
        const note = document.createElement("p");
        note.className = "cloud-desc";
        note.textContent = "אלה אותם חשבונות Google מהכרטיס " +
          "Google Drive למעלה — הוסף/נתק שם.";
        list.appendChild(note);
      }
      card.appendChild(list);
    }
    card.appendChild(actions);
    if (advancedEl) card.appendChild(advancedEl);
    wrap.appendChild(card);
  }
  const adb = cloudState.adb || {};
  $("#cloud-adb").textContent = adb.found
    ? `📱 ADB קיים במחשב: ${adb.path} (${adb.source}) — ` +
      "הגלריה משתמשת בקיים ולא מורידה platform-tools."
    : "📱 לא נמצא ADB בכל המחשב (נבדקו PATH, רישום Windows, " +
      "תיקיות SDK ותיקיות המשתמש). הורדה תוצע רק באישורך.";
  const rc = cloudState.rclone || {};
  $("#cloud-adb").textContent += rc.found
    ? ` ☁️ rclone קיים במחשב: ${rc.path} (${rc.source}) — ` +
      "חיבור ענן רגיל ישתמש בקיים ולא יוריד כלום."
    : " ☁️ rclone עדיין לא במחשב; הוא ירד רשמית פעם אחת רק " +
      "אם תאשר חיבור ענן רגיל.";
  if (focusId) {
    document.getElementById(`cloud-${focusId}`)?.scrollIntoView(
      {block: "center", behavior: "smooth"});
  }
}
$("#cloud-accounts-btn").onclick = () => openCloudAccounts();
$("#scan-cloud-accounts-btn").onclick = () => openCloudAccounts();
$("#cloud-snooze").onclick = async () => {
  try {
    await api("/api/cloud/dismiss", {method: "POST",
      body: JSON.stringify({days: 7})});
    $("#cloud-dialog").hidden = true;
    toast("בסדר, חיים המלך — לא אקפיץ את מסך החשבונות שבוע. " +
          "הכפתור ☁️ בצד תמיד שם.");
  } catch (e) { toast(e.message, "error"); }
};
/* Haim's explicit rule: when a cloud source is detected but not
   connected, the real accounts interface pops up by itself. */
async function checkCloudAccounts(autoPopup = false) {
  try {
    await fetchCloudAccounts();
    if (autoPopup && cloudState.prompt) {
      renderCloudAccounts((cloudState.attention || [])[0] || "");
      $("#cloud-dialog").hidden = false;
    }
  } catch (e) { /* badge only; never block the gallery */ }
}

/* ---------------------------------------------------------- scan jobs */
$("#scan-btn").onclick = () => { $("#scan-dialog").hidden = false; };
$("#discover-all-btn").onclick = () => startScan("all");
$$("[data-close]").forEach((el) => {
  el.addEventListener("click", () => {
    const modal = el.closest(".modal");
    if (!modal) return;
    if (modal.id === "confirm-dialog") closeConfirm(null);
    else modal.hidden = true;
  });
});

let jobTimer = null;
async function startScan(kind, extra = {}) {
  const providerId = CLOUD_SCAN_PROVIDER[kind];
  if (providerId) {
    try { await fetchCloudAccounts(); } catch (e) { /* try scan anyway */ }
    const prov = cloudProvider(providerId);
    if (prov && !prov.connected && !extra.cloud_account_id) {
      toast(`${prov.name} עדיין לא מחובר — פותח חיבור חשבונות`, "error");
      openCloudAccounts(providerId);
      return;
    }
  }
  const path = $("#scan-path").value.trim();
  if ((kind === "scan_folder" || kind === "takeout") && !path) {
    toast("כתוב נתיב לתיקייה / Takeout קודם", "error");
    $("#scan-path").focus();
    return;
  }
  const options = {
    clip: $("#opt-clip").checked,
    faces: $("#opt-faces").checked,
    allow_download: $("#opt-download").checked,
    user_only: $("#opt-user-only").checked,
    videos: $("#opt-videos").checked,
    folder: path, source: path, ...extra,
  };
  // Auth jobs stay direct; every scan starts as discovery
  // (metadata only), then the user approves sources for deep scan.
  const isAuth = kind.startsWith("cloud_auth");
  try {
    const r = await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify(isAuth ? {kind, options}
        : {kind: "discover", options: {...options, scope: kind}}),
    });
    if (r.error) return toast(r.error, "error");
    $("#scan-dialog").hidden = true;
    $("#approve-dialog").hidden = true;
    $("#faces-dialog").hidden = true;
    $("#cloud-dialog").hidden = true;
    renderJob(r.job);
    pollJob(r.job.id);
  } catch (e) { toast(e.message, "error"); }
}
function fmtDuration(sec) {
  if (sec == null) return "";
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60),
        ss = sec % 60;
  if (h) return `${h}:${String(m).padStart(2, "0")}:${String(ss).padStart(2, "0")} שעות`;
  if (m) return `${m}:${String(ss).padStart(2, "0")} דקות`;
  return `${ss} שניות`;
}
function fmtNum(n) { return (n ?? 0).toLocaleString("he-IL"); }

async function renderJobQueue(currentId) {
  try {
    const {jobs} = await api("/api/jobs/active");
    const el = $("#job-queue");
    const live = (jobs || []).filter(j =>
      j.status === "running" || j.status === "queued");
    if (live.length <= 1) { el.innerHTML = ""; return; }
    el.innerHTML = live.map(j =>
      `<button class="soft-btn job-chip" data-job="${j.id}">` +
      `${j.status === "queued" ? "🕐 בתור" : "▶️ רץ"} · ` +
      `${esc(j.title)}` +
      (j.percent != null ? ` · ${j.percent.toFixed(0)}%` : "") +
      `</button>`).join(" ");
    el.querySelectorAll("[data-job]").forEach(b => {
      b.onclick = async () => {
        const {job} = await api(`/api/job?id=${b.dataset.job}`);
        renderJob(job); pollJob(job.id);
      };
    });
  } catch (e) { /* queue strip is best-effort */ }
}
function renderJob(job) {
  const panel = $("#job-panel");
  panel.hidden = false;
  panel.className = job.status === "running"
    ? (job.percent == null ? "indeterminate" : "")
    : job.status;
  $("#job-title").textContent =
    `${job.title}${job.phase ? " · " + job.phase : ""}`;
  $("#job-spin").textContent =
    job.status === "done" ? "✅" : job.status === "error" ? "⚠️" : "⏳";
  $("#job-percent").textContent =
    job.percent != null ? `${job.percent.toFixed(1)}%` : "";
  $("#job-bar-fill").style.width =
    job.percent != null ? `${job.percent}%` : "";
  const counts = [];
  if (job.total) counts.push(`נבדקו ${fmtNum(job.done)} מתוך ${fmtNum(job.total)} תמונות`);
  else if (job.done) counts.push(`נבדקו ${fmtNum(job.done)} תמונות עד כה`);
  const ch = job.changes || {};
  if (Object.keys(ch).length) {
    counts.push(`🆕 ${fmtNum(ch.new)} חדשות`);
    counts.push(`✏️ ${fmtNum(ch.changed)} שונו`);
    counts.push(`✓ ${fmtNum(ch.unchanged)} ללא שינוי`);
    if (ch.returned) counts.push(`↩️ ${fmtNum(ch.returned)} חזרו`);
    if (ch.missing) counts.push(`👻 ${fmtNum(ch.missing)} נעלמו (הוסתרו, לא נמחקו)`);
    if (ch.errors) counts.push(`⚠️ ${fmtNum(ch.errors)} שגיאות`);
  }
  if (job.found && job.found !== job.done)
    counts.push(`נמצאו ${fmtNum(job.found)}`);
  if (job.status === "done" && job.result) counts.push(job.result);
  if (job.status === "error") counts.push(job.result || job.progress);
  $("#job-counts").textContent = counts.join(" · ");
  $("#job-chunk").textContent = job.chunk || "";
  const running = job.status === "running";
  $("#job-pause").hidden = !(running && !job.paused);
  $("#job-resume").hidden = !(running && job.paused);
  $("#job-cancel").hidden = !running;
  state.currentJob = job.id;
  const meta = [];
  if (job.background) meta.push("🌙 רקע אמיתי — אפשר לסגור חלון");
  if (job.workers) meta.push(`${fmtNum(job.workers)} workers`);
  if (job.device) meta.push(job.device);
  if (job.source) meta.push(`מקור: ${job.source}`);
  meta.push(`זמן שעבר: ${fmtDuration(job.elapsed_sec)}`);
  if (job.status === "running" && job.eta_sec != null)
    meta.push(`נותר משוער: ${fmtDuration(job.eta_sec)}`);
  if (job.status === "running" && job.rate_per_sec) {
    // Slow phone pull is <1 photo/sec: show per-minute, not "0/sec".
    meta.push(job.rate_per_sec >= 1
      ? `${fmtNum(Math.round(job.rate_per_sec))} תמונות/שנייה`
      : `${fmtNum(Math.max(1, Math.round(job.rate_per_sec * 60)))} תמונות/דקה`);
  }
  if (job.status === "running" && job.updated_ago_sec != null)
    meta.push(job.updated_ago_sec <= 1
      ? "עודכן עכשיו"
      : `עודכן לפני ${fmtNum(job.updated_ago_sec)} שניות`);
  $("#job-meta").textContent = meta.join(" · ");
  $("#job-current").textContent = job.current || "";
  $("#job-current").title = job.current || "";
  const log = $("#job-log");
  log.textContent = (job.log || []).join("\n");
  log.scrollTop = log.scrollHeight;
  $("#job-hide").hidden = job.status === "running" ||
    job.status === "queued";
  renderJobQueue(job.id);
}

let lastLiveLoad = 0;
function pollJob(id) {
  clearInterval(jobTimer);
  const tick = async () => {
    try {
      const {job} = await api(`/api/job?id=${id}`);
      renderJob(job);
      if (job.status === "running" &&
          Date.now() - lastLiveLoad > 5000) {
        lastLiveLoad = Date.now();
        load();  // photos appear gradually during the scan
      }
      if (job.status !== "running" && job.status !== "queued") {
        clearInterval(jobTimer);
        // Another queued/running job? Follow it automatically.
        try {
          const {jobs} = await api("/api/jobs/active");
          const nxt = (jobs || []).find(j =>
            j.status === "running" || j.status === "queued");
          if (nxt && nxt.id !== job.id) {
            renderJob(nxt); pollJob(nxt.id); load(); return;
          }
        } catch (e) {}
        toast(job.result || job.progress,
              job.status === "done" ? "success" : "error");
        load();
        if (job.kind?.startsWith("cloud_auth_") ||
            job.kind === "adb-install")
          checkCloudAccounts(false);
        if (job.kind === "discover" && job.status === "done")
          showApproval();
      }
    } catch (e) {
      clearInterval(jobTimer);
      toast(e.message, "error");
    }
  };
  tick();
  jobTimer = setInterval(tick, 1500);  // 2.2.2 backoff, no 600ms hammering
}
$("#job-hide").onclick = () => { $("#job-panel").hidden = true; };

/* Refresh mid-scan: re-attach to the running job's progress. */
async function resumeActiveJob() {
  try {
    const {job} = await api("/api/job/active");
    if (job) { renderJob(job); if (job.status === "running") pollJob(job.id); }
  } catch (e) { /* no active job */ }
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-scan]");
  if (btn) startScan(btn.dataset.scan);
});

$("#sources-btn").onclick = async () => {
  try {
    const r = await api("/api/sources");
    const lines = [
      r.adb_path
        ? `📱 ADB קיים במחשב: ${r.adb_path} (${r.adb_source}) — לא הורד כלום`
        : "📱 לא נמצא ADB בכל המחשב (PATH, רישום, SDK, תיקיות משתמש)",
      "",
      ...((r.phones?.devices || []).length
        ? ["טלפונים מחוברים:",
           ...r.phones.devices.map((d) =>
             `• 📱 ${d.label} (${d.serial}) — ${d.state_label}`),
           ""]
        : ["לא מחובר טלפון ב-ADB — חבר ממסך ☁️ חיבור חשבונות.", ""]),
      ...r.report.local_folders.map((f) => `• ${f.label}: ${f.path}`),
      ...(r.report.phone_apps.length
        ? ["", "אפליקציות גיבוי בטלפון:",
           ...r.report.phone_apps.map((a) => `• ${a.name}`)]
        : ["", r.devices.length ? "לא נמצאו אפליקציות גיבוי בטלפון"
                                 : "לא מחובר טלפון ב-ADB"]),
      "",
      "Google Photos: הספרייה המלאה נכנסת דרך Takeout.",
    ];
    await askConfirm({title: "🔎 איפה עוד יש עותקים?",
                      text: lines.join("\n"), okText: "סגור"});
  } catch (e) { toast(e.message, "error"); }
};
$("#restore-btn").onclick = async () => {
  try {
    const r = await api("/api/restore", {method: "POST", body: "{}"});
    toast(r.log.join(" · ") || "אין מה לשחזר");
    load();
  } catch (e) { toast(e.message, "error"); }
};

/* Clean initial state on every page load: no dialog, lightbox or
   selection bar may be open at startup, whatever happened before. */
function resetUiState() {
  closeConfirm(null);
  $("#scan-dialog").hidden = true;
  $("#approve-dialog").hidden = true;
  $("#faces-dialog").hidden = true;
  $("#engines-dialog").hidden = true;
  $("#cloud-dialog").hidden = true;
  $("#job-panel").hidden = true;
  $("#lightbox").hidden = true;
  state.lbIndex = -1;
  state.selected.clear();
  updateSelectionBar();
  $("#confirm-title").textContent = "";
  $("#confirm-text").textContent = "";
  $("#confirm-input").value = "";
  $("#confirm-permanent").checked = false;
  $("#confirm-field").hidden = true;
  $("#confirm-permanent-wrap").hidden = true;
  document.body.style.overflow = "";
}


/* ---------------------------------- approval + faces + job control */
async function showApproval() {
  try {
    const {plan, queue, indexed_total, indexed_sources} =
      await api("/api/plan");
    if (!plan) return;
    const sum = plan.summary || {};
    const indexedTotal = indexed_total ?? plan.indexed_total ?? 0;
    const emptyNote = plan.last_empty_discovery
      ? " האיתור האחרון החזיר 0 תמונות (סיבות למטה), אז המקורות " +
        "מהאיתור הקודם נשארו כאן לאישור."
      : "";
    $("#approve-summary").textContent =
      `אותרו ${fmtNum(sum.total)} תמונות · ${fmtNum(sum.new)} חדשות · ` +
      `${fmtNum(sum.changed)} שונו · ${fmtNum(sum.unchanged)} ללא שינוי ` +
      `(לא ייסרקו מחדש).` +
      (indexedTotal
        ? ` בגלריה כבר יש ${fmtNum(indexedTotal)} תמונות — הן לא ` +
          `נמחקות ולא מוסתרות בגלל איתור ריק.`
        : "") + emptyNote + " סמן מקורות לאישור:";
    const wrap = $("#approve-sources");
    wrap.innerHTML = "";
    const unavailableAll = [
      ...(plan.unavailable || []),
      ...((plan.last_empty_discovery || {}).unavailable || []),
    ];
    if (!(plan.sources || []).length) {
      /* 2.2.1: never an empty list with no explanation. */
      const div = document.createElement("div");
      div.className = "modal-sub unavailable-source";
      const indexedLines = (indexed_sources ||
        plan.indexed_sources || [])
        .map((s) => `${s.label}: ${fmtNum(s.count)}`).join(" · ");
      div.textContent =
        "האיתור הזה לא מצא מקורות לאישור (0 תמונות)." +
        (indexedTotal
          ? ` בגלריה כבר יש ${fmtNum(indexedTotal)} תמונות` +
            (indexedLines ? ` (${indexedLines})` : "") +
            " — הן נשארות כמו שהן."
          : "") +
        " הסיבות לכל מקור למטה. אפשר לאתר בכל המקורות שוב:";
      const btn = document.createElement("button");
      btn.className = "primary-btn adb-install-btn";
      btn.textContent = "🔎 אתר את כל התמונות בכל המקורות";
      btn.onclick = () => startScan("all");
      div.appendChild(document.createElement("br"));
      div.appendChild(btn);
      wrap.appendChild(div);
    }
    for (const src of plan.sources || []) {
      const label = document.createElement("label");
      label.className = "check-line approve-source";
      label.innerHTML =
        `<input type="checkbox" ${src.cloud ? "" : "checked"} ` +
        `value="${esc(src.id)}" data-cloud="${src.cloud ? 1 : 0}"> ` +
        `<b>${esc(src.label)}</b> — ${fmtNum(src.count)} תמונות · ` +
        `${fmtNum(src.new)} חדשות · ${fmtNum(src.changed)} שונו · ` +
        `${fmtNum(src.unchanged)} ללא שינוי · ${fmtBytes(src.bytes)}` +
        (src.warning ? `<br><span class="cloud-warning">${esc(src.warning)}</span>` : "");
      wrap.appendChild(label);
    }
    for (const u of unavailableAll) {
      const div = document.createElement("div");
      div.className = "modal-sub unavailable-source";
      div.textContent = `${u.label}: ${u.reason}`;
      if (u.action === "install_adb") {
        const btn = document.createElement("button");
        btn.className = "primary-btn adb-install-btn";
        btn.textContent = "📱 לא נמצא ADB במחשב — התקן בלחיצה אחת";
        btn.onclick = () => installAdb(btn);
        div.appendChild(document.createElement("br"));
        div.appendChild(btn);
      }
      if (u.action === "connect_phone") {
        const btn = document.createElement("button");
        btn.className = "primary-btn adb-install-btn";
        btn.textContent = "📱 חיבור טלפונים / בדוק שוב";
        btn.onclick = () => openCloudAccounts("phones");
        div.appendChild(document.createElement("br"));
        div.appendChild(btn);
      }
      if (u.action === "rescan") {
        const btn = document.createElement("button");
        btn.className = "primary-btn adb-install-btn";
        btn.textContent = "🔎 אתר בכל המקורות שוב";
        btn.onclick = () => startScan("all");
        div.appendChild(document.createElement("br"));
        div.appendChild(btn);
      }
      if (u.action === "connect_cloud") {
        const btn = document.createElement("button");
        btn.className = "primary-btn adb-install-btn";
        btn.textContent = "☁️ חבר חשבון ענן";
        btn.onclick = () => openCloudAccounts(u.provider || "");
        div.appendChild(document.createElement("br"));
        div.appendChild(btn);
      }
      wrap.appendChild(div);
    }
    const tiers = sum.by_tier || {}, labels = sum.tier_labels || {};
    $("#approve-tiers").textContent = "סדר עדיפויות: " +
      Object.keys(tiers).sort().map(
        (t) => `${labels[t] || t}: ${fmtNum(tiers[t])}`).join(" · ");
    const syncApproveBtn = () => {
      $("#approve-ok").disabled =
        !$$("#approve-sources input:checked").length;
    };
    $$("#approve-sources input").forEach((el) =>
      el.addEventListener("change", syncApproveBtn));
    syncApproveBtn();
    $("#approve-dialog").hidden = false;
  } catch (e) { toast(e.message, "error"); }
}
async function installAdb(btn) {
  const answer = await askConfirm({
    title: "📱 להתקין ADB?",
    text: "חיפשתי ADB בכל המחשב (PATH, רישום Windows, תיקיות SDK ותיקיות המשתמש) ולא נמצא. רק אז, ובאישורך, יורד platform-tools רשמי של Google לתיקיית הגלריה. שום תמונה לא נשלחת לשום מקום. אחר כך חבר טלפון ב-USB והפעל USB debugging.",
    okText: "כן, התקן ADB",
  });
  if (!answer) return;
  try {
    if (btn) btn.disabled = true;
    const r = await api("/api/adb/install", {
      method: "POST", body: JSON.stringify({confirm: true})});
    if (r.error) return toast(r.error, "error");
    $("#approve-dialog").hidden = true;
    renderJob(r.job); pollJob(r.job.id);
  } catch (e) { toast(e.message, "error"); }
  finally { if (btn) btn.disabled = false; }
}
$("#approve-ok").onclick = async () => {
  const checked = $$("#approve-sources input:checked");
  const sources = checked.map((el) => el.value);
  const cloudConfirm = checked
    .filter((el) => el.dataset.cloud === "1")
    .map((el) => el.value);
  if (!sources.length) return toast("בחר לפחות מקור אחד", "error");
  try {
    const r = await api("/api/approve", {method: "POST",
      body: JSON.stringify({sources, cloud_confirm: cloudConfirm,
        confirm: true, options: {
        clip: $("#opt-clip").checked,
        faces: $("#opt-faces").checked,
        allow_download: $("#opt-download").checked,
      }})});
    $("#approve-dialog").hidden = true;
    toast(`אושר: ${fmtNum(r.queued)} תמונות נכנסו לצ'אנקים ברקע ` +
          `(${fmtNum(r.unchanged)} ללא שינוי דולגו)` +
          (r.missing ? ` · ${r.missing_explanation}` : ""));
    if (r.job) { renderJob(r.job); pollJob(r.job.id); }
    load();
  } catch (e) { toast(e.message, "error"); }
};

async function jobControl(action) {
  if (!state.currentJob) return;
  try {
    const {job} = await api("/api/job/control", {method: "POST",
      body: JSON.stringify({id: state.currentJob, action})});
    renderJob(job);
  } catch (e) { toast(e.message, "error"); }
}
$("#job-pause").onclick = () => jobControl("pause");
$("#job-resume").onclick = () => jobControl("resume");
$("#job-cancel").onclick = () => jobControl("cancel");

async function showFaces() {
  $("#faces-dialog").hidden = false;
  const list = $("#faces-list");
  list.innerHTML = "טוען אשכולות…";
  try {
    const {clusters} = await api("/api/face-clusters");
    if (!clusters.length) {
      list.innerHTML = `<p class="modal-sub">עוד אין אשכולות פנים. ` +
        `לחץ "תייג פנים עכשיו" — המודל רץ מקומית בלבד.</p>`;
      return;
    }
    list.innerHTML = "";
    for (const cl of clusters) {
      const row = document.createElement("div");
      row.className = "face-cluster";
      row.innerHTML =
        (cl.thumb ? `<img class="face-thumb" src="${cl.thumb}" alt="">` : "") +
        `<div class="face-info"><b>${cl.name ? "👤 " + esc(cl.name)
          : "אשכול בלי שם"}</b><br>` +
        `${fmtNum(cl.photos)} תמונות · ${fmtNum(cl.faces)} פנים · ` +
        `${esc(cl.backend)}</div>` +
        `<input type="text" placeholder="שם האדם" value="${esc(cl.name)}">` +
        `<button class="soft-btn">שמור שם</button>`;
      const input = row.querySelector("input");
      row.querySelector("button").onclick = async () => {
        const name = input.value.trim();
        if (!name) return toast("כתוב שם קודם", "error");
        try {
          const r = await api("/api/name-cluster", {method: "POST",
            body: JSON.stringify({cluster_id: cl.cluster_id, name})});
          toast(`תויגו ${fmtNum(r.tagged)} תמונות בשם ${r.name} 👤`);
          showFaces(); load();
        } catch (e) { toast(e.message, "error"); }
      };
      list.appendChild(row);
    }
  } catch (e) { list.textContent = e.message; }
}
$("#faces-btn").onclick = showFaces;
$("#faces-run").onclick = async () => {
  try {
    const r = await api("/api/jobs", {method: "POST",
      body: JSON.stringify({kind: "faces", options: {
        allow_download: $("#opt-download").checked}})});
    if (r.error) return toast(r.error, "error");
    $("#faces-dialog").hidden = true;
    renderJob(r.job); pollJob(r.job.id);
  } catch (e) { toast(e.message, "error"); }
};


/* ------------------------------------------------- engines 1.9.0 */
async function showEngines() {
  $("#engines-dialog").hidden = false;
  const list = $("#engines-list");
  list.innerHTML = "טוען מנועים…";
  try {
    const {engines, background} = await api("/api/engines");
    if (background) {
      const b = background.job;
      $("#background-line").textContent =
        `רקע אמיתי: ${background.workers} workers מקבילים` +
        (background.gpu ? " + GPU" : " (CPU)") +
        ` · משימה מתוזמנת: ${background.scheduled_task.installed ? "מותקנת ✅" : "לא מותקנת"}` +
        (b && (b.status === "running" || b.status === "pending")
          ? ` · עכשיו: ${fmtNum(b.pair_done)}/${fmtNum(b.pair_total)}` +
            (b.rate ? ` · קצב מדוד ${b.rate.toFixed(1)} תמונות/שנייה` : "")
          : " · שלב מהיר קודם, כבד אחר כך, סגירת חלון לא עוצרת.");
      $("#background-task-btn").textContent =
        background.scheduled_task.installed
          ? "🕐 הסר משימת רקע מתוזמנת"
          : "🕐 עבודת רקע גם אחרי סגירה/הפעלה מחדש";
      $("#background-task-btn").dataset.installed =
        background.scheduled_task.installed ? "1" : "";
    }
    list.innerHTML = "";
    for (const e of engines) {
      const card = document.createElement("div");
      card.className = "engine-card";
      const status = e.builtin ? "✅ מובנה, רץ תמיד"
        : e.external_app ? "אפליקציה נפרדת"
        : e.installed && e.model_cached ? "✅ מותקן, מודל במטמון"
        : e.installed ? "מותקן, מודל יורד בהרצה ראשונה באישור"
        : "לא מותקן";
      card.innerHTML =
        `<div class="engine-head"><span class="engine-icon">${e.icon}</span>` +
        `<b>${esc(e.name)}</b><span class="engine-status">${status}</span></div>` +
        `<p class="modal-sub">${esc(e.desc)}</p>` +
        `<p class="modal-sub">${esc(e.model_size)} · דיוק: ${esc(e.accuracy)}` +
        (e.external_app ? `<br>${esc(e.external_app)}` : "") + `</p>` +
        `<label class="check-line"><input type="checkbox" class="engine-on" ` +
        `${e.enabled ? "checked" : ""}> מופעל בתיוג</label>` +
        (e.builtin || e.external_app ? "" :
          `<button class="soft-btn engine-install">${e.installed ? "🔄 התקן / עדכן" : "⬇️ התקן בלחיצה"}</button>`);
      card.querySelector(".engine-on").onchange = async (ev) => {
        try {
          await api("/api/engines/toggle", {method: "POST",
            body: JSON.stringify({engine: e.id,
              enabled: ev.target.checked})});
          toast(`${e.name}: ${ev.target.checked ? "מופעל" : "כבוי"}`);
        } catch (err) { toast(err.message, "error"); }
      };
      const btn = card.querySelector(".engine-install");
      if (btn) btn.onclick = () => installEngines([e]);
      list.appendChild(card);
    }
  } catch (e) { list.textContent = e.message; }
}
async function installEngines(list) {
  const names = list.map(e => `${e.name} (${e.model_size})`).join("\n");
  if (!confirm("להתקין מקומית ולהוריד מודלים פעם אחת?\n\n" + names +
      "\n\nהכול נשאר על המחשב שלך, שום תמונה לא יוצאת החוצה.")) return;
  try {
    const r = await api("/api/engines/install", {method: "POST",
      body: JSON.stringify({engines: list.map(e => e.id),
        confirm: true, allow_download: true})});
    if (r.error) return toast(r.error, "error");
    $("#engines-dialog").hidden = true;
    renderJob(r.job); pollJob(r.job.id);
  } catch (e) { toast(e.message, "error"); }
}
$("#engines-btn").onclick = showEngines;
$("#engines-install-all").onclick = async () => {
  try {
    const {engines} = await api("/api/engines");
    const todo = engines.filter(e => e.enabled && !e.builtin &&
      !e.external_app && !(e.installed && e.model_cached));
    if (!todo.length) return toast("כל המנועים המופעלים כבר מותקנים 👑");
    installEngines(todo);
  } catch (e) { toast(e.message, "error"); }
};
$("#engines-run").onclick = async () => {
  try {
    const r = await api("/api/jobs", {method: "POST",
      body: JSON.stringify({kind: "engines", options: {
        allow_download: $("#opt-download").checked}})});
    if (r.error) return toast(r.error, "error");
    $("#engines-dialog").hidden = true;
    renderJob(r.job); pollJob(r.job.id);
  } catch (e) { toast(e.message, "error"); }
};

/* ---------------------------------------------------------- updates */
/* 1.8.0: one click — check, download, replace, restart by itself.
   The window stays open, shows progress, polls until the new
   server answers, then reloads in place and restores the exact
   gallery place (filters/search/scroll/lightbox/selection).
   A running scan is saved server-side and resumes after restart. */
async function showVersion() {
  try {
    const v = await api("/api/version");
    $("#version-line").textContent = `גרסה ${v.version}`;
  } catch (e) { /* version line is best-effort */ }
}
function captureUiState() {
  return {
    view: state.view, source: state.source, category: state.category,
    person: state.person, q: state.q, sort: state.sort,
    showSoftware: state.showSoftware,
    selected: [...state.selected],
    scrollY: window.scrollY,
    lightboxPath: state.lbIndex >= 0 && state.photos[state.lbIndex]
      ? state.photos[state.lbIndex].path : "",
  };
}
function updateOverlay(text) {
  let el = $("#update-overlay");
  if (!el) {
    el = document.createElement("div");
    el.id = "update-overlay";
    el.style.cssText = "position:fixed;inset:0;z-index:9999;display:grid;" +
      "place-items:center;background:rgba(10,8,20,.88);color:#fff;" +
      "text-align:center;padding:24px;font-family:inherit";
    el.innerHTML = '<div><div style="font-size:64px">🔄</div>' +
      '<h1 id="update-overlay-title">מעדכן…</h1>' +
      '<p id="update-overlay-text"></p></div>';
    document.body.appendChild(el);
  }
  $("#update-overlay-text").textContent = text;
  return el;
}
async function waitForRestart(latest) {
  updateOverlay(`עודכן לגרסה ${latest} 🎉 מפעיל את הגלריה מחדש לבד, ` +
                "וחוזר בדיוק לאותו מקום…");
  let sawDown = false;
  for (let i = 0; i < 90; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    try {
      const res = await fetch("/", {cache: "no-store"});
      if (!res.ok) throw new Error("down");
      if (sawDown) { location.reload(); return; }
    } catch (e) { sawDown = true; }
  }
  updateOverlay("ההפעלה מחדש לוקחת זמן. אם הגלריה לא חזרה, " +
                "פתח אותה מהאייקון בשולחן העבודה.");
}
$("#update-btn").onclick = async () => {
  const btn = $("#update-btn");
  btn.disabled = true;
  try {
    updateOverlay("בודק אם יש גרסה חדשה…");
    let info;
    try {
      info = await api("/api/update/check");
    } catch (e) {
      $("#update-overlay")?.remove();
      toast("בדיקת העדכונים נכשלה — לא הצלחתי להגיע לערוץ " +
            "העדכונים ב-GitHub. בדוק חיבור לאינטרנט ונסה שוב. " +
            "(" + e.message + ")", "error");
      return;
    }
    if (!info.update_available) {
      $("#update-overlay")?.remove();
      toast(`אתה על הגרסה האחרונה (${info.current}) 👑`);
      return;
    }
    updateOverlay(`מוריד ומחליף לגרסה ${info.latest}… ` +
                  "האינדקס והתמונות לא נוגעים, סריקה שרצה תמשיך.");
    const ui = captureUiState();
    localStorage.setItem("photo-sorter-restart-ui", JSON.stringify(ui));
    const r = await api("/api/update/apply", {method: "POST",
      body: JSON.stringify({confirm: true, ui_state: ui})});
    if (!r.restarting) {
      $("#update-overlay")?.remove();
      toast(`עודכן לגרסה ${r.version} 🎉`);
      showVersion();
      return;
    }
    await waitForRestart(r.version || info.latest);
  } catch (e) {
    $("#update-overlay")?.remove();
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
  }
};
async function restoreAfterRestart() {
  let ui = null;
  try {
    const r = await api("/api/restart-state");
    ui = r.restart && r.restart.ui_state;
    if (r.restart) {
      toast(`הגלריה הופעלה מחדש בגרסה חדשה 🎉 חזרת לאותו מקום` +
            (r.restart.job ? ", והסריקה ממשיכה ברקע" : ""));
    }
  } catch (e) { /* not a restart */ }
  if (!ui) {
    try {
      ui = JSON.parse(localStorage.getItem(
        "photo-sorter-restart-ui") || "null");
    } catch (e) { ui = null; }
  }
  localStorage.removeItem("photo-sorter-restart-ui");
  if (!ui) return false;
  state.view = ui.view || "all";
  state.source = ui.source || "";
  state.category = ui.category || "";
  state.person = ui.person || "";
  state.q = ui.q || "";
  state.sort = ui.sort || "new";
  state.showSoftware = !!ui.showSoftware;
  state.selected = new Set(ui.selected || []);
  $("#search").value = state.q;
  $("#search-clear").hidden = !state.q;
  $("#sort").value = state.sort;
  $$(".nav-item").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === state.view));
  await load();
  if (ui.scrollY) window.scrollTo(0, ui.scrollY);
  if (ui.lightboxPath) {
    const i = state.photos.findIndex((p) => p.path === ui.lightboxPath);
    if (i >= 0) openLightbox(i);
  }
  return true;
}
showVersion();
$("#shutdown-btn").onclick = async () => {
  const answer = await askConfirm({
    title: "⏻ לסגור את הגלריה?",
    text: "השרת המקומי ייסגר. לפתיחה מחדש: לחיצה על האייקון " +
          "\"גלריית התמונות שלי\" בשולחן העבודה.",
    okText: "כן, סגור",
  });
  if (!answer) return;
  try {
    await api("/api/shutdown", {method: "POST",
      body: JSON.stringify({confirm: true})});
  } catch (e) { /* server may already be down */ }
  document.body.innerHTML =
    '<div style="display:grid;place-items:center;height:100vh;' +
    'font-family:inherit;text-align:center;padding:24px">' +
    '<div><div style="font-size:64px">👑</div>' +
    '<h1>הגלריה נסגרה, חיים המלך</h1>' +
    '<p>לפתיחה מחדש לחץ על האייקון בשולחן העבודה.</p></div></div>';
};
showVersion();

resetUiState();
restoreAfterRestart().then((done) => { if (!done) load(); });
resumeActiveJob();
checkCloudAccounts(true);

/* ---------------------------------- extension control setting */
async function initExtensionSetting() {
  try {
    const s = await api("/api/settings");
    $("#allow-extension").checked = !!s.allow_extension_control;
    $("#open-chrome-btn").hidden = !s.allow_extension_control;
  } catch (e) { /* older server: leave off */ }
}
$("#allow-extension").onchange = async (e) => {
  const on = e.target.checked;
  try {
    await api("/api/settings", {method: "POST",
      body: JSON.stringify({allow_extension_control: on})});
    $("#open-chrome-btn").hidden = !on;
    toast(on ? "שליטת תוסף דלוקה: אפשר לפתוח בכרום רגיל כדי ש-Muse או כלים אחרים ישלטו בדף"
             : "שליטת תוסף כבויה: הגלריה בחלון נפרד, תוספים לא רואים אותה");
  } catch (err) { e.target.checked = !on; toast(err.message, "error"); }
};
$("#open-chrome-btn").onclick = async () => {
  try { await api("/api/open-in-chrome", {method: "POST", body: "{}"});
        toast("נפתח בכרום רגיל, עם התוספים שלך"); }
  catch (err) { toast(err.message, "error"); }
};
initExtensionSetting();

$("#background-task-btn").onclick = async (ev) => {
  const installed = ev.target.dataset.installed === "1";
  if (!confirm(installed
      ? "להסיר את משימת הרקע המתוזמנת של Windows?"
      : "להתקין משימת רקע של Windows? היא תבדוק תור כל 10 דקות " +
        "ובהתחברות, בלי חלון, ותמשיך תיוג גם כשהגלריה סגורה.")) return;
  try {
    const r = await api("/api/background/task", {method: "POST",
      body: JSON.stringify({confirm: true,
        action: installed ? "remove" : "install"})});
    toast(r.message || "בוצע"); showEngines();
  } catch (e) { toast(e.message, "error"); }
};
