import {localFetch} from "./local-api.js";
import {addMaterialActions} from "./material-tools.js";

const $ = selector => document.querySelector(selector);
export async function api(path, payload, signal) {
  const options = payload === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)};
  const res = await localFetch(path, {...options, signal});
  const data = await res.json();
  if (!res.ok) throw new Error(data.error?.message || "请求失败，请重试。");
  return data;
}
export function element(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

export const kindNames = {outline:"引言结构", paper_outline:"全文结构", figure_layout:"论文图版式", source_clip:"原文摘录"};
export const isOutline = type => type === "outline" || type === "paper_outline";

export function makeTypeFilter(queryInput, id, onChange) {
  const label = element("label", "素材类型", "field material-filter");
  const select = element("select");
  select.id = id;
  for (const [value, name] of [["","全部类型"], ...Object.entries(kindNames)]) {
    const option = element("option", name);
    option.value = value;
    select.append(option);
  }
  label.append(select);
  queryInput.closest("label").after(label);
  select.addEventListener("change", onChange);
  return select;
}

export function safeLink(label, path, reader=false) {
  if (typeof path !== "string" || !path) return null;
  let url;
  try { url = new URL(path, location.href); } catch { return null; }
  if (!["http:", "https:"].includes(url.protocol)) return null;
  if (reader && (url.origin !== location.origin || !url.hash.startsWith("#source"))) return null;
  const link = element("a", label);
  link.href = url.href;
  if (!reader) { link.target = "_blank"; link.rel = "noopener"; }
  return link;
}

export function clipImage(card) {
  if (!card.image_url) return null;
  const link = safeLink("", card.image_url);
  if (!link || link.origin !== location.origin) return null;
  const image = element("img", undefined, "clip-image");
  image.alt = (card.paper_name || "论文") + " · 第 " + card.page + " 页原文截图";
  image.loading = "lazy";
  image.src = link.href;
  return image;
}

export function sourceRefs(card) {
  const refs = Array.isArray(card.sources) && card.sources.length ? card.sources : [card];
  const wrap = element("div",undefined,"source-refs");
  const first = refs[0];
  const pdf = safeLink("原文第 " + first.page + " 页 ↗",first.source_url);
  if (pdf) wrap.append(pdf);
  const sourceLabels = {section_heading:"在阅读工作台查看章节", intro_paragraph:"查看引言原页",
    paper_page:"回到原文第 " + first.page + " 页", paper_figure:"回到论文图集"};
  const reader = safeLink(sourceLabels[first.kind] || "定位阅读块",first.reader_url,true);
  if (reader) wrap.append(reader);
  if (refs.length > 1) {
    const details = element("details");
    const summary = element("summary","查看全部 " + refs.length + " 处来源");
    const list = element("ul");
    for (const ref of refs) {
      const row = element("li");
      const title = ["第 " + ref.page + " 页",ref.title || ref.block_id].filter(Boolean).join(" · ");
      row.append(safeLink(title,ref.reader_url,true) || element("span",title));
      const link = safeLink("原文 PDF ↗",ref.source_url);
      if (link) row.append(link);
      list.append(row);
    }
    details.append(summary,list); wrap.append(details);
  }
  return wrap;
}

function hasUsableTemplate(card) {
  const t = card.template;
  if (isOutline(card.type)) {
    return Array.isArray(t?.steps) && t.steps.length > 0 &&
      t.steps.every(s => typeof s?.heading === "string" && typeof s.prompt === "string");
  }
  if (card.type === "figure_layout") return Boolean(t?.svg_url);
  return card.type === "source_clip" || (card.type === "chart_style" && t?.family === "radial_grouped_bar");
}

function editLabels(card) {
  const form = element("details",undefined,"card-labels");
  const tag = element("input"), note = element("input");
  tag.value = card.tags.join("，"); note.value = card.note;
  const tagLabel = element("label","标签（逗号分隔）","field");
  const noteLabel = element("label","收藏备注","field");
  tagLabel.append(tag); noteLabel.append(note);
  const save = element("button","保存"), feedback = element("span");
  feedback.setAttribute("role","status");
  save.onclick = async () => {
    save.disabled = true;
    try {
      const response = await localFetch("/api/library/materials/"+encodeURIComponent(card.id),{method:"PATCH",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({tags:tag.value.split(/[,，]/).map(t=>t.trim()).filter(Boolean),note:note.value})});
      const data = await response.json();
      if (!response.ok) throw Error(data.error?.message || "保存失败。");
      window.dispatchEvent(new CustomEvent("material-collected",{detail:data}));
      refreshTags();
    } catch (error) {feedback.textContent=error.message;}
    finally {save.disabled=false;}
  };
  form.append(element("summary","编辑标签和备注"),tagLabel,noteLabel,save,feedback);
  return form;
}

export async function listCards(query, target, onApply, type="", savedId="", tag="") {
  const requestId = String(Number(target.dataset.request || 0) + 1);
  target.dataset.request = requestId;
  try {
    const params = new URLSearchParams({q:query, type, tag});
    const results = await api("/api/library/materials?" + params);
    if (target.dataset.request !== requestId) return;
    const cards = results.filter(card => Object.hasOwn(kindNames, card.type));
    target.replaceChildren();
    if (!cards.length) {
      const empty = element("p", query || type || tag ? "当前条件下没有匹配的素材。" : "还没有收藏。", "empty");
      if (!query && !type && !tag) {
        const link = element("a", "去阅读工作台收藏");
        link.href = "#source"; empty.append(" ", link);
      }
      target.append(empty);
    }
    for (const card of cards) {
      const row = element("article", undefined, "result");
      row.dataset.type = card.type;
      row.dataset.materialId = card.id;
      const isSaved = card.id === savedId;
      if (isSaved) {
        row.classList.add("saved-material");
        row.tabIndex = -1;
      }
      const info = element("div", undefined, "result-info");
      const scope = card.type === "paper_outline" ? "正文各章" : (card.figure || "第 " + card.page + " 页");
      const meta = [kindNames[card.type], card.paper_name, scope];
      if (isSaved) meta.unshift("已收藏");
      info.append(element("p", meta.filter(Boolean).join(" · ")), element("h3", card.title));
      const usable = hasUsableTemplate(card);
      if (usable && isOutline(card.type)) {
        const list = element("ol", undefined, "outline-summary");
        for (const step of card.template.steps) {
          if (card.type === "outline" || step.level === 1) list.append(element("li", step.heading));
        }
        info.append(list);
      } else if (usable && card.type === "chart_style") {
        const image = element("img");
        image.src = "/api/library/chart-example.svg";
        image.alt = "可编辑花瓣图";
        image.loading = "lazy";
        row.append(image);
      }
      if (card.type === "figure_layout") {
        const image = clipImage(card);
        if (image) info.append(image);
        if (card.template.caption) info.append(element("p", card.template.caption));
      } else if (card.type === "source_clip") {
        const image = clipImage(card);
        if (image) info.append(image);
        const {original,excerpt} = card.template;
        if (original) info.append(element("p", "原文 · " + original, "material-excerpt"));
        if (excerpt && excerpt !== original) info.append(element("p","译文 · " + excerpt,"material-excerpt"));
        if (!original && !excerpt) info.append(element("p","此页仅有原图，复制时附上出处，请对照原图核对。"));
      }
      if (card.tags?.length) info.append(element("p",card.tags.join(" · "),"material-tags"));
      if (card.note) info.append(element("p","个人备注 · " + card.note,"material-note"));
      info.append(sourceRefs(card));
      if (target.id === "library-results") {
        info.append(editLabels(card));
        addMaterialActions(info,card,usable);
      } else if (usable && onApply) {
        const btn = element("button", "插入当前位置", "primary");
        btn.onclick = () => onApply(structuredClone(card));
        info.append(btn);
      }
      if (!usable) {
        info.append(element("p","这张旧收藏保留了出处。请回到阅读页收藏对应模板。","hint"));
      }
      row.append(info); target.append(row);
    }
    const saved = target.querySelector(".saved-material");
    if (saved && !target.closest("[hidden]")) {
      saved.focus({preventScroll:true});
      saved.scrollIntoView({block:"nearest"});
    }
  } catch (error) { if (target.dataset.request === requestId) target.textContent = error.message; }
}
// The writing workspace owns navigation. Wait for the actual insertion so that
// cancelling its draft picker never discards the current independent edit.
export function requestMaterialInsert(card) {
  return new Promise((resolve,reject) => {
    const event = new CustomEvent("apply-writing-material", {
      cancelable:true, detail:{...structuredClone(card),onApplied:resolve}
    });
    if (window.dispatchEvent(event)) reject(Error("写作台尚未就绪，请稍后再试。"));
  });
}

// A pending search can finish while a modal is open and replace the original
// card node. Restore the corresponding action on its replacement in that case.
export function rememberMaterialFocus() {
  const opener = document.activeElement;
  const id = opener.closest("#library-results [data-material-id]")?.dataset.materialId;
  const hash = location.hash, y = scrollY;
  return () => {
    if (location.hash !== hash) return;
    const target = opener.isConnected ? opener : id &&
      document.querySelector('#library-results [data-material-id="'+CSS.escape(id)+'"] .material-actions button.primary');
    if (target && !target.closest("[hidden]")) target.focus({preventScroll:true});
    if (id) window.scrollTo({top:y,behavior:"instant"});
  };
}

const libraryQuery = $("#library-query");
function showLibrary(savedId) {
  return listCards(libraryQuery.value, $("#library-results"), requestMaterialInsert, libraryFilter.value, savedId, tagFilter.value);
}
const refreshLibrary = () => showLibrary("");
const libraryFilter = makeTypeFilter($("#library-query"),"library-type",refreshLibrary);
const tagLabel = element("label","标签","field");
const tagFilter = element("select");
tagFilter.id = "library-tag";
tagFilter.append(new Option("全部标签",""));
tagFilter.onchange = refreshLibrary;
tagLabel.append(tagFilter);
$("#library .toolbar").append(tagLabel);
let tagVersion = 0;
async function refreshTags() {
  const token = ++tagVersion;
  try {
    const names = await api("/api/library/material-tags");
    if (token !== tagVersion) return;
    const value = tagFilter.value;
    tagFilter.replaceChildren(new Option("全部标签",""),...names.map(name=>new Option(name,name)));
    tagFilter.value = names.includes(value) ? value : "";
  } catch { /* Search remains available when tags cannot be loaded. */ }
}
libraryQuery.addEventListener("input", refreshLibrary);
let recentSave = "";
function resetLibraryFilters() {
  libraryQuery.value = "";
  libraryFilter.value = "";
  tagFilter.value = "";
}
export function workspaceRoute() {
  const [requested, search] = location.hash.slice(1).split("?");
  const known = ["overview","source","frontier","papers","components","library","write","experiments","settings","profile"];
  if (!requested && !search) return ["overview", ""];
  return known.includes(requested) ? [requested, search] : ["source", requested ? "" : search];
}

const options = document.querySelector(".nav-options");
function closeOptions() {
  for (const menu of options.querySelectorAll("details[open]")) menu.open = false;
}
document.addEventListener("click", event => {
  if (!options.contains(event.target) || event.target.closest("a")) closeOptions();
});
options.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  const trigger = options.querySelector("details[open] summary");
  closeOptions();
  trigger?.focus();
});
options.addEventListener("focusout", event => {
  if (event.relatedTarget && !options.contains(event.relatedTarget)) closeOptions();
});

function navigate() {
  const [view, search] = workspaceRoute();
  closeOptions();
  document.querySelectorAll("main>section").forEach(el => { el.hidden = el.id !== view; });
  document.querySelectorAll("header nav a").forEach(link => {
    if (link.hash === "#" + view) link.setAttribute("aria-current","page"); else link.removeAttribute("aria-current");
  });
  if (!search) window.scrollTo(0, 0);
  if (view === "library") {
    refreshTags();
    const savedId = new URLSearchParams(search).get("saved") || recentSave;
    if (savedId) resetLibraryFilters();
    showLibrary(savedId);
    recentSave = "";
  }
}
window.addEventListener("hashchange", navigate);
window.addEventListener("material-collected", event => {
  recentSave = event.detail?.id || "";
  resetLibraryFilters();
  if (!$("#library").hidden) showLibrary(recentSave);
});
navigate();
