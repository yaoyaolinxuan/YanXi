import {mountMembership, setMark, updatePapers} from "./paper-membership.js";
import {openReferences} from "./reference-manager.js";
import {bibliographyButton} from "./bibliography.js";
import {api, element, safeLink, workspaceRoute} from "./library.js";
import {mountOverview} from "./overview.js?v=timeline1";
import {attachMaterialCollector, collectButton, screenshotLink} from "./reader.js";
import {mountFullReader} from "./full-reader.js";
import {mountReadingHome} from "./reading-home.js?v=choices1";
import {aiProgress, aiProgressLabels, paperSorter, publicationLabel, readingChanges, readingStates as states, recordPaperActivity, researchPanel, researchTitle} from "/reading/research.js";
import {mountComponents} from "./components.js";
import {mountPaperGraph} from "./paper-graph.js?v=timeline1";
import {addButton,paperLink,paperUrl} from "./discovery.js";
import {mountFrontier} from "./frontier.js?v=refresh1";
import {mountModelSettings} from "./model-settings.js";
import {paperAccess} from "./paper-access.js";
import {mountIntake} from "./paper-intake.js";
import {readingChoicesUrl} from "./paper-import.js";

const $ = selector => document.querySelector(selector);
mountModelSettings();
const home = $("#reading-home");
const readerRoot = $("#paper-reader");
const deepReader = $("#deep-reader");
const deskHead = $("#desk-head");
const deskSelect = $("#desk-bulk");
const readingConnected = api("/api/reading/health").then(data => data.connected === true).catch(() => false);
let sourceVersion = 0;
const readingHome = mountReadingHome(home, statusControl, fulltextSaved, readingConnected);
const registered = $("#registered-block");
registered.classList.add("paper-reader");
const overview = mountOverview($("#overview"), states);
const refreshComponents = mountComponents($("#components"));
const stateFilter = $("#paper-status-filter");
const catalogFields = {
  q:$("#paper-query"), status:stateFilter, publication_type:$("#paper-type"), source:$("#paper-source"),
  venue:$("#paper-venue"), year_from:$("#paper-from"), year_to:$("#paper-to")
};
const availability = $("#paper-availability");
const aiFilter = $("#paper-ai-filter");
aiFilter.append(new Option("全部进度", ""), ...Object.entries(aiProgressLabels).map(([value,label]) => new Option(label,value)));
const classicFilter = $("#paper-classic");
const filterFields = {...catalogFields, availability, ai:aiFilter};

// Keep the visible filters in this history entry, including changes made after
// following a preset from the overview. Typing must not add a history entry.
function filtersChanged() {
  clearTimeout(filterTimer);
  const params = new URLSearchParams();
  for (const [key, field] of Object.entries(filterFields)) {
    if (field.value.trim()) params.set(key, field.value.trim());
  }
  if (classicFilter.checked) params.set("is_classic", "true");
  if ($("#papers").hidden || !registered.hidden || !$("#paper-trash").hidden) return;
  history.replaceState(history.state, "", params.size ? "#papers?" + params : "#papers");
  refreshPapers();
}

function restoreFilters(params) {
  clearFilters();
  for (const [key, field] of Object.entries(filterFields)) {
    const value = params.get(key);
    if (!value) continue;
    if (field.tagName === "SELECT" && !Array.from(field.options).some(option => option.value === value)) continue;
    field.value = value;
  }
  if (availability.value === "record") aiFilter.value = "";
  classicFilter.checked = params.get("is_classic") === "true";
}
const hasFilters = () => availability.value || aiFilter.value || classicFilter.checked || Object.values(catalogFields).some(input => input.value.trim());
function clearFilters() {
  clearTimeout(filterTimer);
  for (const field of Object.values(catalogFields)) field.value = "";
  availability.value = aiFilter.value = "";
  classicFilter.checked = false;
}
stateFilter.append(new Option("全部标记",""), ...stateOptions());
let listVersion = 0;
let progressTimer;
let catalogPapers = [];
let catalogError = "";
const frontier = mountFrontier($("#frontier"));
const graph = mountPaperGraph($("#paper-graph"), renderPaperList, "mine");
const catalogOrder = paperSorter($("#paper-results"));
$("#papers .catalog-count").append(catalogOrder.controls);
$("#paper-group").onclick = graph.reset;
let detachRegisteredCollector;
let readerEntry;

function sourceLink(params) {
  const query = new URLSearchParams(params).toString();
  return query ? "#source?" + query : "#source";
}

function readingMode(params, pid) {
  // Keep graph bookmarks, page references and material tools addressable.
  // Bare links to the retired second list now use the same workspace.
  if (!pid) return ["focus","groupBy","expand"].some(key=>params.has(key)) ? "original" : "reading";
  const originalKeys = ["page", "block", "section", "view", "figures", "figure", "component", "collect", "tool"];
  return params.get("mode") || (originalKeys.some(key => params.has(key)) ? "original" : "reading");
}

function showDeepReader(pid, params) {
  const url = new URL("/reading/", location.origin);
  url.searchParams.set("embed", "1");
  // 旧版内嵌文档没有显式缓存策略，外层刷新仍可能复用它。
  url.searchParams.set("v", "reader10");
  if (pid) url.searchParams.set("paper", pid);
  if (params.get("reviews") === "1") url.searchParams.set("reviews", "1");
  if (params.get("ask") === "1") url.searchParams.set("ask", "1");
  const anchor = params.get("block") || params.get("reading_section");
  const showChoices = anchor === "sec-summary";
  if (showChoices) window.scrollTo(0, 0);
  if (anchor) url.hash = anchor;
  else if (/^[1-9]\d*$/.test(params.get("page"))) url.searchParams.set("page", params.get("page"));
  if (history.state?.reader?.route === location.hash && history.state.reader.scope) {
    url.searchParams.set("from_scope", history.state.reader.scope);
  }
  const active = deepReader.querySelector("iframe");
  const previous = active && new URL(active.dataset.location);
  const returning = pid && previous?.searchParams.get("paper") === pid &&
    !params.has("page") && !params.has("ask") && !params.has("reviews") &&
    ((deepReader.hidden && !anchor) || (showChoices && !previous.searchParams.has("reviews")));
  if (active && (returning || active.dataset.location === url.href)) {
    if (deepReader.hidden) window.scrollTo(0, 0);
    deepReader.hidden = false;
    active.contentWindow.postMessage({type:"reading-visible", showChoices}, location.origin);
  } else {
    const frame = document.createElement("iframe");
    frame.title = "论文精读、问答与审稿";
    frame.className = "reading-frame";
    frame.dataset.location = url.href;
    frame.src = url.href;
    deepReader.replaceChildren(frame);
  }
  deepReader.hidden = false;
}

window.addEventListener("message", event => {
  const frame = deepReader.querySelector("iframe");
  if (!frame || event.origin !== location.origin || event.source !== frame.contentWindow || deepReader.hidden) return;
  const data = event.data;
  if (data?.type === "reading-select" && !deskHead.hidden) {
    showDeskSelection(data.active === true);
    return;
  }
  if (data?.type === "reading-batch" && !deskHead.hidden) {
    void applyDeskSelection(frame, data);
    return;
  }
  if (data?.type === "reading-supplement" && typeof data.paper === "string") {
    openSupplement(data.paper);
    return;
  }
  if (data?.type === "paper-trash-changed" && typeof data.paper === "string") {
    trashChannel?.postMessage({paper:data.paper, is_trashed:true});
    return;
  }
  if (!data || !["reading-open", "reading-position"].includes(data.type)) return;
  // A queued message from the previous frame must never undo a navigation.
  const [view, query] = workspaceRoute();
  const current = new URLSearchParams(query);
  if (view !== "source" || current.get("mode") === "original" ||
      (data.type === "reading-position" && current.get("paper") !== data.paper)) return;
  const params = new URLSearchParams({mode: "reading"});
  if (typeof data.paper === "string" && data.paper) params.set("paper", data.paper);
  if (data.reviews === true) params.set("reviews", "1");
  if (typeof data.anchor === "string" && data.anchor.length < 160 && data.anchor) {
    params.set(/^p\d+-b\d+$/.test(data.anchor) ? "block" : "reading_section", data.anchor);
  }
  if (data.type === "reading-open") {
    location.hash = sourceLink(params);
  } else {
    const url = new URL(frame.dataset.location);
    url.hash = data.anchor || "";
    url.searchParams.delete("page");
    url.searchParams.delete("ask");
    if (data.scope) url.searchParams.set("from_scope", data.scope);
    else url.searchParams.delete("from_scope");
    frame.dataset.location = url.href;
    const route = sourceLink(params);
    history.replaceState({...history.state, reader:{route, scope:data.scope}}, "", route);
  }
});

function stateOptions() {
  return Object.entries(states).map(([value,label]) => new Option(label,value));
}
function paperURL(id) { return "/api/library/papers/" + encodeURIComponent(id); }

function dropReader() {
  readerEntry?.reader?.destroy();
  readerEntry = undefined;
  readerRoot.replaceChildren();
  readerRoot.hidden = true;
}

function mountQuestions(slot, paper) {
  const ask = element("a", "去精读页提问 →", "reader-action");
  ask.href = sourceLink({mode:"reading", paper:paper.paper_id, ask:"1"});
  slot.append(element("p", "精读生成后，可以提问并回看回答引用的原文。", "reader-qa-info"), ask);
}

function openReader(paper, connected) {
  if (readerEntry?.paper.id === paper.id) return readerEntry.ready;
  dropReader();
  const container = element("div");
  readerRoot.append(container);
  const entry = {paper, ready: mountFullReader(container, paper, connected ? {mountQuestions} : {}).then(reader => {
    if (readerEntry !== entry) reader.destroy();
    else {
      entry.reader = reader;
      container.querySelector("[data-paper-status]")?.replaceChildren(statusControl(paper));
      container.querySelector(".reader-breadcrumb")?.append(paperAccess(paper, readingConnected));
    }
    return reader;
  })};
  readerEntry = entry;
  return entry.ready;
}
function statusControl(paper, changed) {
  const label = element("label","个人阅读标记","paper-status");
  const select = element("select");
  select.setAttribute("aria-label", (paper.short_name || paper.id) + " 个人阅读标记");
  select.dataset.forPaper = paper.id;
  select.append(...stateOptions());
  select.value = paper.status;
  select.disabled = Boolean(paper.is_trashed);
  const message = element("span");
  message.setAttribute("role","status");
  select.onchange = async () => {
    const previous = paper.status;
    select.disabled = true;
    try {
      const data = await setMark(paper.id, select.value);
      paper.status = data.status;
      message.textContent = "已保存";
      readingChanges?.postMessage({paper:paper.id, mark:data.status});
      if (registered.contains(select)) {
        // Keep the focused select, its acknowledgement and any open evidence in place.
        registered.querySelector(".paper-access")?.replaceWith(
          paperAccess(paper, readingConnected, {record:true, onSaved:fulltextSaved}));
      } else if (changed) changed();
      else refreshMark({paper:paper.id,mark:data.status});
    } catch (error) {select.value = previous; message.textContent = error.message;}
    finally {select.disabled = false;}
  };
  label.append(select,message);
  const controls = element("div", undefined, "paper-controls");
  controls.append(label, paperAction(paper));
  return controls;
}

const trashChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("yanxi-paper-trash") : null;
const deleteDialog = $("#paper-delete-dialog");
const confirmDelete = $("#paper-delete-confirm");
const moveBack = $("#paper-move-back");
const cancelDelete = $("#paper-delete-cancel");
cancelDelete.onclick = () => deleteDialog.close();
deleteDialog.oncancel = event => { if (confirmDelete.disabled) event.preventDefault(); };

function paperAction(paper) {
  const button = element("button", paper.is_trashed ? "恢复" : "删除", paper.is_trashed ? "paper-restore" : "paper-delete");
  button.type = "button";
  button.dataset.paper = paper.id;
  button.dataset.paperTitle = paper.title;
  button.title = button.textContent + "《" + paper.title + "》";
  button.setAttribute("aria-label", button.title);
  if (!paper.is_trashed) button.setAttribute("aria-haspopup", "dialog");
  button.onclick = () => {
    if (paper.is_trashed) {
      restorePaper(paper, button);
      return;
    }
    const alert = deleteDialog.querySelector("[role=alert]");
    alert.textContent = "";
    $("#paper-delete-name").textContent = paper.title;
    const fromDesk = Boolean(button.closest("#source")) && paper.status !== "unread";
    moveBack.hidden = !fromDesk;
    $("#paper-delete-title").textContent = fromDesk ? "如何移除这篇论文？" : "将这篇论文移入回收站？";
    $("#paper-delete-hint").textContent = fromDesk
      ? "移回论文库会标为未读，保留全文、AI 结果和阅读位置。直接删除会同时从两处移除，可在回收站恢复。"
      : "论文将从论文库和工作台同时移除。已保存的素材与引用不受影响，可在回收站恢复。";
    confirmDelete.textContent = fromDesk ? "直接删除" : "移入回收站";
    moveBack.onclick = async () => {
      if (moveBack.disabled) return;
      moveBack.disabled = confirmDelete.disabled = cancelDelete.disabled = true;
      try {
        await setMark(paper.id,"unread");
        deleteDialog.close();
        batchChanged([{paper:paper.id, mark:"unread"}], "desk");
      } catch (error) { alert.textContent = error.message; }
      finally { moveBack.disabled = confirmDelete.disabled = cancelDelete.disabled = false; }
    };
    confirmDelete.onclick = async () => {
      if (confirmDelete.disabled) return;
      moveBack.disabled = confirmDelete.disabled = cancelDelete.disabled = true;
      try {
        await api(paperURL(paper.id) + "/trash", {}, AbortSignal.timeout(15000));
        deleteDialog.close();
        if (button.isConnected && (readerRoot.contains(button) || registered.contains(button))) {
          location.hash = registered.contains(button) ? "#papers" : "#source";
        }
        trashChanged({paper:paper.id, is_trashed:true});
      } catch (error) { alert.textContent = error.message; }
      finally { moveBack.disabled = confirmDelete.disabled = cancelDelete.disabled = false; }
    };
    deleteDialog.showModal();
  };
  return button;
}

async function restorePaper(paper, button) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    await api(paperURL(paper.id) + "/restore", {}, AbortSignal.timeout(15000));
    trashChanged({paper:paper.id, is_trashed:false});
  } catch (error) {
    const notice = button.parentNode?.querySelector("[role=alert], [role=status]");
    if (notice) notice.textContent = error.message;
    button.disabled = false;
  }
}

let trashVersion = 0;
async function loadTrash() {
  const version = ++trashVersion;
  const list = $("#trash-list"), status = $("#trash-status");
  status.textContent = "正在读取回收站…";
  try {
    const {papers} = await api("/api/library/papers?scope=trash");
    if (version !== trashVersion) return;
    status.textContent = papers.length ? papers.length + " 篇已删除的论文" : "回收站为空";
    list.replaceChildren(...papers.map(paper => {
      const row = element("li");
      const info = element("div");
      const date = new Date(paper.trashed_at).toLocaleDateString("zh-CN");
      info.append(element("p", paper.title), element("p", date + " 删除 · 恢复到" + (paper.status === "unread" ? "论文库" : "论文库和阅读工作台"), "hint"));
      const error = element("p");
      error.setAttribute("role", "alert");
      row.append(info, paperAction(paper), error);
      return row;
    }));
  } catch (error) {
    if (version !== trashVersion) return;
    status.textContent = error.message;
    const retry = element("button", "重试");
    retry.onclick = loadTrash;
    list.replaceChildren(retry);
  }
}

function trashChanged(change, broadcast = true) {
  if (typeof change?.paper !== "string" || typeof change.is_trashed !== "boolean") return;
  if (broadcast) trashChannel?.postMessage(change);
  overview.refresh();
  if (readerEntry?.paper.id === change.paper) readerEntry.paper.is_trashed = change.is_trashed;
  for (const button of document.querySelectorAll(".paper-controls button[data-paper]")) {
    if (button.dataset.paper !== change.paper) continue;
    const select = button.closest(".paper-controls").querySelector("select");
    if (select) select.disabled = change.is_trashed;
    const data = {id:change.paper, title:button.dataset.paperTitle, status:select?.value, is_trashed:change.is_trashed};
    button.replaceWith(paperAction(data));
  }
  if (!$("#papers").hidden) {
    if (!registered.hidden) {
      if (new URLSearchParams(workspaceRoute()[1]).get("paper") === change.paper) navigateWorkspace();
    } else if ($("#paper-trash").hidden) {
      if (change.is_trashed && graph.selected() === change.paper) graph.reset();
      loadCatalog();
    }
    else loadTrash();
  }
  if (!home.closest("[hidden]")) readingHome.refresh();
}
if (trashChannel) trashChannel.onmessage = ({data}) => trashChanged(data, false);

async function refreshPapers() {
  clearTimeout(progressTimer);
  const version = ++listVersion;
  const type = availability.value;
  const params = new URLSearchParams({scope:"mine"});
  for (const [key, input] of Object.entries(catalogFields)) {
    if (input.value.trim()) params.set(key, input.value.trim());
  }
  if (classicFilter.checked) params.set("is_classic","true");
  $("#paper-clear").hidden = !hasFilters();
  try {
    const {papers} = await api("/api/library/papers?"+params);
    if (listVersion !== version) return;
    // A hidden running paper can enter a result filter when it finishes.
    if (aiFilter.value && papers.some(p => p.reading_running)) {
      progressTimer = setTimeout(() => { if (listVersion === version) refreshPapers(); }, 2500);
    }
    catalogError = "";
    catalogPapers = papers.filter(paper => {
      if (aiFilter.value && (paper.is_public || !paper.has_fulltext ||
          aiProgress(paper.reading_stages, paper.reading_running, paper.reading_failed) !== aiFilter.value)) return false;
      if (type === "record") return !paper.has_fulltext;
      if (type === "fulltext") return paper.has_fulltext;
      return true;
    });
    graph.setMatches(catalogPapers);
    renderPaperList();
  } catch (error) {
    if (listVersion !== version) return;
    catalogError = error.message;
    catalogPapers = [];
    graph.setMatches([]);
    $("#paper-results").replaceChildren();
    catalogOrder.refresh();
    $("#paper-count").textContent = error.message;
  }
}
function renderPaperList() {
  if (catalogError) return;
  const selected = graph.selected();
  // Choosing a dimmed paper explicitly in the map may take us outside the search.
  if (selected && !catalogPapers.some(p=>p.id===selected) && hasFilters()) {
    clearFilters();
    filtersChanged();
    return;
  }
  const papers = catalogPapers.filter(p=>graph.includes(p.id));
  const group = graph.filterName();
  $("#paper-group").hidden = !group;
  $("#paper-group").textContent = group ? group + " ×" : "";
  $("#paper-count").textContent = papers.length + " 篇论文";
  const list = $("#paper-results");
  list.replaceChildren();
  if (!papers.length) list.append(element("p","没有匹配的论文，请调整检索或筛选条件。","empty"));
  for (const paper of papers) {
    const row = element("article",undefined,"catalog-row");
    row.classList.toggle("graph-choice", paper.id===selected);
    row.onpointerenter = e=>{if(e.pointerType!=="touch")graph.highlight(paper.id);};
    row.onpointerleave = ()=>graph.highlight(null);
    const summary = element("div");
    const heading = researchTitle(paper);
    const type = catalogFields.publication_type.querySelector('option[value="' + paper.publication_type + '"]')?.textContent;
    const metadata = [type, publicationLabel(paper), paper.is_classic ? "经典" : "", paper.topic];
    if (heading === paper.title && paper.short_name !== paper.title) metadata.unshift(paper.short_name);
    const title = paperLink(paper, heading);
    summary.append(element("p", metadata.filter(Boolean).join(" · "), "paper-meta"), title);
    if (heading !== paper.title) summary.append(element("p", paper.title, "research-original-title"));
    summary.append(bibliographyButton(paper.id), researchPanel(paper, {kind:"catalog"}));
    if (paper.is_public) {
      row.classList.add("public-paper");
      row.append(summary,addButton(paper));
    } else {
      const controls = element("div", undefined, "catalog-controls");
      controls.append(paperAccess(paper, readingConnected, {title, onSaved:fulltextSaved, track:!aiFilter.value}),
        statusControl(paper, () => {
          graph.updateStatus(paper);
          if (stateFilter.value) refreshPapers();
          else {
            controls.querySelector(".paper-access")?.replaceWith(paperAccess(paper, readingConnected,
              {title, onSaved:fulltextSaved, track:!aiFilter.value}));
            catalogOrder.statusChanged();
          }
        }));
      row.append(summary, controls);
    }
    list.append(row);
  }
  catalogOrder.refresh();
}
let filterTimer;
for (const field of Object.values(catalogFields)) {
  if (field.tagName === "SELECT") field.onchange = filtersChanged;
  else field.oninput = () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(filtersChanged, 180);
  };
}
aiFilter.onchange = () => {
  if (aiFilter.value && availability.value === "record") availability.value = "fulltext";
  filtersChanged();
};
availability.onchange = () => {
  if (availability.value === "record") aiFilter.value = "";
  $("#catalog-saved").hidden = true;
  filtersChanged();
};
classicFilter.onchange = filtersChanged;
$("#paper-clear").onclick = () => {
  clearFilters();
  graph.reset();
  filtersChanged();
};
function loadCatalog(focus,options) {
  if (focus) clearFilters();
  refreshPapers();
  graph.load(focus,options);
}
window.addEventListener("paper-added",({detail})=>{
  recordPaperActivity(detail.paper.id, "保存题录");
  trashChanged({paper:detail.paper.id, is_trashed:false});
});
window.addEventListener("bibliography-saved", ({detail}) => {
  recordPaperActivity(detail.id, "修改题录");
  updateReader([]);
  if (!home.closest("[hidden]")) readingHome.refresh();
  if (!$("#papers").hidden && $("#paper-trash").hidden) {
    if (!registered.hidden) void showCatalogRecord(new URLSearchParams(workspaceRoute()[1]));
    else refreshPapers();
  }
});
// Update only the affected paper. Other tabs may have an active Q&A or translation.
const fulltextChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("yanxi-fulltext") : null;
function fulltextSaved(id, showChoices = false) {
  fulltextChannel?.postMessage([id]);
  if (showChoices) {
    const target = readingChoicesUrl(id);
    if (location.hash === target) void showSource(new URLSearchParams(workspaceRoute()[1]));
    else location.hash = target;
    return;
  }
  if (!home.closest("[hidden]")) readingHome.refresh();
  if (!$("#paper-results").closest("[hidden]")) {
    if (availability.value === "record" || aiFilter.value) {
      const name = catalogPapers.find(p => p.id === id)?.short_name;
      const notice = $("#catalog-saved");
      const read = element("a", "阅读原文");
      read.href = paperUrl(id, true);
      notice.replaceChildren((name ? "《" + name + "》" : "全文") + "已保存到本机。", read);
      notice.hidden = false;
      refreshPapers();
    }
    else refreshPapers();
    graph.load();
  }
  overview.refresh();
  updateReader([id]);
}
// This dialog also serves the embedded reader, without making it load the catalog shell.
async function openSupplement(id) {
  const dialog = document.createElement("dialog");
  dialog.id = "paper-supplement";
  dialog.setAttribute("aria-label", "补充全文");
  const close = element("button", "关闭");
  close.onclick = () => dialog.close();
  dialog.onclose = () => dialog.remove();
  const body = element("div","正在核对论文…");
  dialog.append(close, body);
  document.body.append(dialog);
  dialog.showModal();
  try {
    const paper = await api(paperURL(id));
    if (!dialog.open) return;
    body.replaceChildren(element("h2", paper.title), paperAccess(paper,readingConnected,{
      onSaved(saved) {
        dialog.close();
        fulltextSaved(saved, false);
      }
    }));
    dialog.addEventListener("click", event => {
      if (event.target.closest("a[href^='#']")) dialog.close();
    });
  } catch (error) { body.textContent = error.message; }
}

async function refreshOriginal(entry) {
  const version = sourceVersion;
  try {
    const manifest = await api(paperURL(entry.paper.id) + "/fulltext");
    if (readerEntry !== entry || sourceVersion !== version || readerRoot.hidden) return;
    // A duplicate import must not interrupt an open PDF or a selection.
    if (entry.reader?.documentId === manifest.document_id) return;
    dropReader();
    await showSource(new URLSearchParams(workspaceRoute()[1]));
  } catch {
    // Keep the loaded original available if the new file cannot be checked.
  }
}
function updateReader(ids, revealImports = false) {
  if (readerEntry && !readerRoot.hidden && ids.includes(readerEntry.paper.id)) void refreshOriginal(readerEntry);
  const frame = deepReader.querySelector("iframe");
  if (frame) {
    const paper = new URL(frame.dataset.location).searchParams.get("paper");
    if (!paper) frame.contentWindow.postMessage({type:"reading-library-changed", revealImports}, location.origin);
    else if (ids.includes(paper)) {
      frame.contentWindow.postMessage({type:"reading-fulltext-ready", paper}, location.origin);
    }
  }
  const [view, query] = workspaceRoute();
  const params = new URLSearchParams(query);
  if (view === "papers" && !registered.hidden && ids.includes(params.get("paper"))) {
    void showCatalogRecord(params);
  }
}
function intakeChanged(ids = [], revealImports = false) {
  overview.refresh();
  if (!$("#papers").hidden) {
    if ($("#paper-trash").hidden && registered.hidden) loadCatalog();
    else if (!$("#paper-trash").hidden) loadTrash();
  }
  if (!home.closest("[hidden]")) readingHome.refresh();
  updateReader(ids, revealImports);
}
function refreshMark(data) {
  if (!data?.paper || !(Object.hasOwn(states, data.mark) || data.ai)) return;
  if (!$("#overview").hidden) {
    if (data.mark) overview.updateStatus({id:data.paper, status:data.mark});
    overview.refresh({reloadGraph:false});
  }
  if (!home.closest("[hidden]")) readingHome.refresh();
  if (!$("#papers").hidden && $("#paper-trash").hidden) {
    if (registered.hidden) {
      if (data.mark) graph.updateStatus({id:data.paper, status:data.mark});
      refreshPapers();
    } else if (new URLSearchParams(workspaceRoute()[1]).get("paper") === data.paper) {
      void showCatalogRecord(new URLSearchParams(workspaceRoute()[1]));
    }
  }
  // Keep the original PDF mounted at the current page.
  const entry = readerEntry;
  if (entry?.paper.id !== data.paper || readerRoot.hidden) return;
  if (data.mark) {
    entry.paper.status = data.mark;
    readerRoot.querySelector(".paper-access")?.replaceWith(paperAccess(entry.paper, readingConnected));
    const select = readerRoot.querySelector("[data-paper-status] select");
    if (select && !select.disabled) {
      select.value = entry.paper.status = data.mark;
      select.nextElementSibling.textContent = "";
    }
  } else {
    api(paperURL(data.paper)).then(fresh => {
      if (entry !== readerEntry) return;
      readerRoot.querySelector(".paper-access")?.replaceWith(paperAccess(fresh, readingConnected));
    }).catch(() => {});
  }
}
function batchChanged(updates, mode, notify = true) {
  if (notify) readingChanges?.postMessage({updates});
  const [view, query] = workspaceRoute();
  const id = new URLSearchParams(query).get("paper");
  const selected = id && updates.find(u => u.paper === id);
  if (notify && view === "source" && selected && (selected.is_trashed || selected.mark === "unread")) {
    location.hash = sourceLink({mode:new URLSearchParams(query).get("mode") || "original"});
  } else if (selected?.is_trashed) trashChanged(selected, false);
  else if (selected?.mark) refreshMark(selected);
  else intakeChanged([], notify && mode === "import");
  if (notify && mode && view === "source") {
    const message = $("#desk-notice");
    message.textContent = mode === "import" ? "已加入工作台 "+updates.length+" 篇。" :
      "已更新 "+updates.length+" 篇论文。";
    message.hidden = false;
  }
}
const openMembership = mountMembership(batchChanged);
function showDeskSelection(active) {
  if (active) $("#desk-notice").hidden = true;
  deskSelect.textContent = active ? "取消选择" : "选择";
  deskSelect.setAttribute("aria-pressed", String(active));
  $("#from-library").hidden = active;
}
deskSelect.onclick = () => {
  if (!home.hidden) return openMembership("desk");
  deepReader.querySelector("iframe")?.contentWindow.postMessage({type:"reading-select"},location.origin);
};
async function applyDeskSelection(frame, {selected, action}) {
  const post = payload => frame.contentWindow?.postMessage({type:"reading-batch", ...payload},location.origin);
  if (deskSelect.disabled || !Array.isArray(selected) || !selected.length ||
      !(action === "trash" || Object.hasOwn(states, action)) ||
      selected.some(p=>typeof p?.id!=="string" || p.status==="unread" || !Object.hasOwn(states,p.status))) {
    post({updates:[],failures:["工作台状态已变，请重新选择。"]});
    return;
  }
  deskSelect.disabled = true;
  try {
    const {updates, failures} = await updatePapers(selected,action,progress=>post({progress}));
    post({updates,failures});
    if (updates.length) batchChanged(updates, "desk");
  } finally { deskSelect.disabled = false; }
}
window.addEventListener("paper-membership-changed", ({detail}) => {
  readingChanges?.postMessage(detail);
  refreshMark(detail);
  updateReader([]);
});
readingChanges?.addEventListener("message", ({data}) => {
  if (Array.isArray(data?.updates)) batchChanged(data.updates, null, false);
  else refreshMark(data);
});
if (fulltextChannel) fulltextChannel.onmessage = ({data}) => {
  if (Array.isArray(data) && data.every(id => typeof id === "string")) intakeChanged(data);
};
mountIntake((ids = [], showChoices = false) => {
  if (showChoices && ids.length === 1) return fulltextSaved(ids[0], true);
  fulltextChannel?.postMessage(ids);
  intakeChanged(ids);
});

async function showSource(params) {
  const version = ++sourceVersion;
  const isCurrent = () => sourceVersion === version;
  const bid = params.get("block");
  const evidenceId = params.get("section") || bid;
  const pid = params.get("paper");
  detachRegisteredCollector?.();
  detachRegisteredCollector = undefined;
  // Titles, old bookmarks and external references must never initiate a fetch.
  // Resolve the paper before rendering either reader or its tools.
  deskHead.hidden = true;
  registered.hidden = true;
  if (readerEntry?.paper.id !== pid) dropReader();
  else readerEntry?.reader?.suspend();
  const activeFrame = deepReader.querySelector("iframe");
  if (!pid || !activeFrame || new URL(activeFrame.dataset.location).searchParams.get("paper") !== pid) deepReader.hidden = true;
  home.hidden = true;
  try {
    const [connected, paper] = await Promise.all([readingConnected, pid ? api(paperURL(pid)) : null]);
    if (!isCurrent()) return;
    const mode = readingMode(params, pid);
    const pending = connected && mode === "reading" && paper && !paper.has_fulltext &&
      (paper.status !== "unread" || params.get("reading_section") === "sec-review");
    if (paper && ((!paper.has_fulltext && !pending) || paper.is_trashed || params.get("view") === "record")) {
      const destination = new URLSearchParams({paper:pid});
      for (const key of ["block", "section"]) if (params.has(key)) destination.set(key, params.get(key));
      location.replace("#papers?" + destination);
      return;
    }
    deskHead.hidden = Boolean(pid);
    if (!pid) {
      showDeskSelection(false);
      if (connected && mode === "reading" && params.get("mode") === "original") {
        params.delete("mode");
        history.replaceState(history.state, "", sourceLink(params));
      }
    }
    if (connected && mode === "reading") {
      dropReader();
      document.title = pid ? "论文详情 · 研析" : "阅读工作台 · 研析";
      showDeepReader(pid, params);
      return;
    }
    deepReader.hidden = true;
    if (!pid) {
      document.title = "阅读工作台 · 研析";
      home.hidden = false;
      window.scrollTo(0, 0);
      await readingHome.refresh(params);
      return;
    }
    document.title = (paper.short_name || paper.title) + " · 研析";
    if (!bid?.startsWith("reading-")) {
      const reader = await openReader(paper, connected);
      if (!isCurrent()) return;
      readerRoot.hidden = false;
      if (!bid || reader.hasBlock(bid)) {
        await reader.show(params);
        return;
      }
    }
    readerRoot.hidden = true;
    registered.hidden = false;
    showRecord(paper);
    await loadEvidence(paper, evidenceId, isCurrent);
    if (isCurrent()) recordPaperActivity(pid, "阅读原文");
  } catch (error) {
    if (!isCurrent()) return;
    dropReader();
    deepReader.hidden = home.hidden = true;
    registered.hidden = false;
    showSourceError(error);
  }
}

async function loadEvidence(paper, id, isCurrent) {
  const blocks = await api(paperURL(paper.id) + "/blocks/" + encodeURIComponent(id));
  if (isCurrent()) showEvidence(paper, blocks, id);
}

async function showCatalogRecord(params, {opened = false} = {}) {
  const version = ++sourceVersion;
  const isCurrent = () => version === sourceVersion;
  const id = params.get("paper");
  registered.hidden = false;
  registered.replaceChildren(returnHomeLink(), element("p", "正在读取题录…"));
  window.scrollTo(0, 0);
  try {
    const paper = await api(paperURL(id));
    if (!isCurrent()) return;
    document.title = (paper.short_name || paper.title) + " · 论文库 · 研析";
    showRecord(paper);
    const actions = element("div", undefined, "catalog-controls paper-acquisition-actions");
    actions.append(paperAccess(paper, readingConnected, {record:true, onSaved:fulltextSaved}));
    registered.append(actions);
    if (paper.is_trashed) return;
    if (opened) recordPaperActivity(id, "查看题录");
    if (!paper.has_fulltext && !paper.can_fetch) {
      registered.append(element("p", "可上传本地 PDF 补齐全文，现有阅读标记会保留。", "hint"));
    }
    const abstract = paper.pubmed?.abstract || paper.discovery?.abstract || paper.openalex?.abstract;
    if (abstract) registered.append(element("h2", "摘要"), element("p", abstract, "paper-record-abstract"));
    const evidence = params.get("section") || params.get("block");
    if (evidence) await loadEvidence(paper, evidence, isCurrent);
    else void showRegisteredBlocks(paper, isCurrent);
  } catch (error) {
    if (isCurrent()) showSourceError(error);
  }
}

function showRecord(paper) {
  const name = paper.short_name || paper.title;
  registered.replaceChildren(returnHomeLink(), element("h1", name));
  if (paper.title !== name) registered.append(element("p", paper.title, "paper-record-title"));
  const authors = paper.pubmed?.authors || paper.discovery?.authors || paper.openalex?.authors || [];
  const byline = authors.slice(0, 6).join(", ") + (authors.length > 6 ? " 等" : "");
  const identifier = paper.pubmed ? "PMID " + paper.id.slice(7) : paper.arxiv_id ? "arXiv:" + paper.arxiv_id : "";
  const fields = [byline, paper.venue, paper.year, identifier].filter(Boolean);
  if (fields.length) registered.append(element("p", fields.join(" · "), "paper-record-title"));
  registered.append(statusControl(paper));
  if (!paper.is_trashed) {
    const card = element("button","导出到 Obsidian");
    card.type = "button";
    card.onclick = () => openReferences(paper);
    registered.querySelector(".paper-controls").append(bibliographyButton(paper.id), card);
  }
  const links = element("div", undefined, "paper-record-links");
  const origin = {crossref:"Crossref",ieee:"IEEE Xplore",wos:"Web of Science",zotero:"Zotero"}[paper.id.split(":")[0]];
  if (origin && paper.discovery) {
    const source = safeLink("来源 · " + origin + " ↗", paper.discovery.source_url);
    links.append(source || element("span", "来源 · " + origin));
    if (/^zotero:[A-Z0-9]{8}$/.test(paper.id)) {
      const local = element("a", "在 Zotero 中打开");
      local.href = "zotero://select/library/items/" + paper.id.slice(7);
      links.append(local);
    }
  }
  if (paper.pubmed?.source_url) {
    links.append(safeLink("在 PubMed 查看题录 ↗", paper.pubmed.source_url));
  }
  if (paper.openalex_id && /^W\d+$/.test(paper.openalex_id)) {
    const label = paper.openalex_matches_catalog === false ? "查看 OpenAlex 扩展版记录 ↗" : "查看 OpenAlex 记录 ↗";
    links.append(safeLink(label, "https://openalex.org/" + paper.openalex_id));
  }
  if (paper.arxiv_id) {
    links.append(safeLink("在 arXiv 查看论文 ↗", "https://arxiv.org/abs/" + paper.arxiv_id));
  }
  if (paper.openreview_forum) {
    links.append(safeLink("在 OpenReview 查看论文 ↗", "https://openreview.net/forum?" + new URLSearchParams({id: paper.openreview_forum})));
  }
  if (paper.doi && !paper.arxiv_id) {
    const doi=paper.doi.replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,"");
    links.append(safeLink("查看出版页 ↗","https://doi.org/"+doi));
  }
  if (links.childElementCount) registered.append(links);
}

async function showRegisteredBlocks(paper, isCurrent) {
  try {
    const blocks = await api(paperURL(paper.id) + "/blocks");
    if (!isCurrent() || !blocks.length) return;
    const list = element("ul");
    for (const block of blocks) {
      const row = element("li");
      const link = element("a", "第 " + block.page + " 页 · " + block.id);
      link.href = "#source?" + new URLSearchParams({paper: paper.id, block: block.id});
      row.append(link);
      list.append(row);
    }
    registered.append(list);
  } catch { /* The source actions remain available if older excerpt records fail to load. */ }
}

function showEvidence(p, blocks, evidenceId) {
    if (blocks.kind === "section_heading") {
      const section = element("article", undefined, "catalog-block");
      section.dataset.sourceSection = blocks.block_id;
      section.append(element("h2", blocks.title));
      const link = safeLink("打开原文 PDF 第 " + blocks.page + " 页 ↗", blocks.source_url);
      if (link) {
        const pdf = element("iframe");
        pdf.title = blocks.title + " · PDF 第 " + blocks.page + " 页";
        pdf.src = link.href;
        pdf.width = "100%";
        pdf.height = "620";
        section.append(link, pdf);
      }
      registered.append(section);
      section.scrollIntoView({block:"start"});
      return;
    }
    const block = {...blocks, block_id: evidenceId, title: "第 " + blocks.page + " 页 · " + evidenceId};
    const article = element("article", undefined, "reader-block catalog-block reader-located");
    article.dataset.sourceBlock = evidenceId;
    article.tabIndex = -1;
    const header = element("div", undefined, "reader-block-head");
    header.append(element("h3", block.title), collectButton("收藏原文摘录", evidenceId));
    const slot = element("div", undefined, "reader-collection-slot");
    slot.dataset.collectionSlot = "";
    const columns = element("div", undefined, "reader-parallel");
    if (block.image_url) {
      const figure = element("figure", undefined, "reader-original");
      figure.dataset.sourceImage = "";
      figure.append(screenshotLink(block, "右键收藏原文摘录"));
      columns.append(figure);
    }
    const text = element("div", undefined, "reader-translation");
    for (const value of [block.en, block.zh]) if (value) text.append(element("p", value));
    if (text.childElementCount) columns.append(text);
    article.append(header, slot, columns);
    registered.append(article);
    detachRegisteredCollector = attachMaterialCollector(registered, {
      paper_id: p.id, paper_name: p.short_name,
      sections:[{id:"registered", blocks:[block]}],
    });
    article.focus({preventScroll:true});
    article.scrollIntoView({block:"start"});
}

function returnHomeLink() {
  const catalog = registered.parentElement.id === "papers";
  const link = element("a", catalog ? "← 返回论文库" : "← 返回工作台");
  link.href = catalog ? "#papers" : "#source";
  return link;
}

function showSourceError(error) {
  const retry = element("button","重新加载");
  retry.onclick = navigateWorkspace;
  registered.replaceChildren(returnHomeLink(),element("p",error.message),retry);
}

function navigateWorkspace() {
  $("#desk-notice").hidden = true;
  const [view,query] = workspaceRoute();
  ++listVersion;
  $("#catalog-saved").hidden = true;
  clearTimeout(filterTimer);
  registered.hidden = true;
  const detail = view === "papers" && new URLSearchParams(query).get("paper");
  $(detail ? "#papers" : "#source").append(registered);
  if (view !== "overview") overview.close();
  readingHome.close();
  if (view !== "papers" || detail) graph.close();
  if (view !== "frontier") frontier.close();
  const names = {overview:"工作总览",frontier:"科研前沿",components:"组件库", papers:"论文库", library:"素材库", write:"写作台", experiments:"实验台", profile:"研究设置", settings:"模型设置"};
  if (Object.hasOwn(names, view)) {
    ++sourceVersion;
    deepReader.hidden = true;
    deepReader.replaceChildren();
    detachRegisteredCollector?.();
    detachRegisteredCollector = undefined;
    dropReader();
    document.title = names[view] + " · 研析";
    if (view === "components") refreshComponents();
    if (view === "overview") overview.refresh();
    if (view === "frontier") frontier.open(new URLSearchParams(query).get("paper"));
    if (view === "papers") {
      const params=new URLSearchParams(query);
      const trash = params.get("scope") === "trash";
      $("#papers .catalog-head").hidden = $("#paper-results").hidden = trash || Boolean(detail);
      $("#paper-trash").hidden = !trash || Boolean(detail);
      if (detail) {
        void showCatalogRecord(params, {opened:true});
        return;
      }
      if (trash) {
        document.title = "论文回收站 · 研析";
        graph.close();
        window.scrollTo(0, 0);
        loadTrash();
        return;
      }
      restoreFilters(params);
      if (query) window.scrollTo(0, 0);
      loadCatalog(params.get("focus"),
        {mode:params.get("mode"),expanded:params.get("expand")==="1",lineage:params.get("view")==="lineage"});
    }
  } else {
    showSource(new URLSearchParams(query));
  }
}
window.addEventListener("hashchange",navigateWorkspace);
navigateWorkspace();
