import {bibliographyButton} from "./bibliography.js";
import {localFetch} from "./local-api.js";
import {api, element, safeLink, workspaceRoute} from "./library.js";
import {mountOverview} from "./overview.js";
import {attachMaterialCollector, collectButton, screenshotLink} from "./reader.js";
import {mountFullReader} from "./full-reader.js";
import {mountReadingHome} from "./reading-home.js";
import {researchBar, researchPanel, researchTitle} from "/reading/research.js";
import {mountComponents} from "./components.js";
import {mountPaperGraph} from "./paper-graph.js";
import {addButton,paperLink} from "./discovery.js";
import {mountFrontier} from "./frontier.js";
import {mountModelSettings} from "./model-settings.js";
import {pdfImportButton, taskProgress, waitForTask} from "./paper-import.js";
import {mountIntake} from "./paper-intake.js";

const $ = selector => document.querySelector(selector);
mountModelSettings();
const home = $("#reading-home");
const readerRoot = $("#paper-reader");
const deepReader = $("#deep-reader");
const modeBar = $("#reading-modes");
const readingTools = $("#reading-tools");
const readingConnected = api("/api/reading/health").then(data => data.connected === true).catch(() => false);
let sourceVersion = 0;
const readingHome = mountReadingHome(home, () => sourceVersion, statusControl);
const registered = $("#registered-block");
registered.classList.add("paper-reader");
const states = {to_read:"待读", skimmed:"已略读", deep_read:"已精读", reread:"值得再读"};
const overview = mountOverview($("#overview"), states);
const refreshComponents = mountComponents($("#components"));
const stateFilter = $("#paper-status-filter");
const catalogFields = {
  q:$("#paper-query"), status:stateFilter, publication_type:$("#paper-type"), source:$("#paper-source"),
  venue:$("#paper-venue"), year_from:$("#paper-from"), year_to:$("#paper-to")
};
let filterTimer;
const classicFilter = $("#paper-classic");
const hasFilters = () => classicFilter.checked || Object.values(catalogFields).some(input => input.value.trim());
function clearFilters() {
  clearTimeout(filterTimer);
  for (const field of Object.values(catalogFields)) field.value = "";
  classicFilter.checked = false;
}
stateFilter.append(new Option("全部状态",""), ...stateOptions());
let listVersion = 0;
let catalogPapers = [];
let catalogError = "";
const frontier = mountFrontier($("#frontier"));
const graph = mountPaperGraph($("#paper-graph"), renderPaperList, "all");
$("#papers .catalog-count").append(researchBar());
$("#paper-group").onclick = graph.reset;
let detachRegisteredCollector;
let readerEntry;

function sourceLink(params) {
  const query = new URLSearchParams(params).toString();
  return query ? "#source?" + query : "#source";
}

function setReadingMode(params, pid) {
  const originalKeys = ["page", "block", "section", "view", "figures", "figure", "component", "collect", "tool"];
  const mode = params.get("mode") || (originalKeys.some(key => params.has(key)) ? "original" : "reading");
  const paper = pid ? {paper: pid} : {};
  for (const link of modeBar.querySelectorAll("[data-mode]")) {
    const target = link.dataset.mode;
    link.href = sourceLink({...paper, mode: target});
    if (target === mode) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  readingTools.hidden = mode !== "reading" || !pid;
  for (const link of readingTools.querySelectorAll("[data-tool]")) {
    const tool = link.dataset.tool;
    const destination = tool === "figures" ? {figures: "1"} : {tool};
    link.href = sourceLink({...paper, mode: "original", ...destination});
  }
  return mode;
}

function showDeepReader(pid, params) {
  const url = new URL("/reading/", location.origin);
  url.searchParams.set("embed", "1");
  // 旧版内嵌文档没有显式缓存策略，外层刷新仍可能复用它。
  url.searchParams.set("v", "yanxi1");
  if (pid) url.searchParams.set("paper", pid);
  if (params.get("reviews") === "1") url.searchParams.set("reviews", "1");
  if (params.get("ask") === "1") url.searchParams.set("ask", "1");
  const anchor = params.get("block") || params.get("reading_section");
  if (anchor) url.hash = anchor;
  const active = deepReader.querySelector("iframe");
  if (!active || active.dataset.location !== url.href) {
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
  if (!data || !["reading-open", "reading-position"].includes(data.type)) return;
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
    frame.dataset.location = url.href;
    history.replaceState(history.state, "", sourceLink(params));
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
    }
    return reader;
  })};
  readerEntry = entry;
  return entry.ready;
}
function statusControl(paper, changed) {
  const label = element("label","阅读状态","paper-status");
  const select = element("select");
  select.setAttribute("aria-label", (paper.short_name || paper.id) + " 阅读状态");
  select.dataset.forPaper = paper.id;
  select.append(...stateOptions());
  select.value = paper.status;
  const message = element("span");
  message.setAttribute("role","status");
  select.onchange = async () => {
    const previous = paper.status;
    select.disabled = true;
    try {
      const response = await localFetch(paperURL(paper.id)+"/status", {method:"PATCH",
        headers:{"Content-Type":"application/json"},body:JSON.stringify({status:select.value})});
      const data = await response.json();
      if (!response.ok) throw Error(data.error?.message || "无法更新阅读状态。");
      paper.status = data.status;
      message.textContent = "已保存";
      if (changed) changed();
    } catch (error) {select.value = previous; message.textContent = error.message;}
    finally {select.disabled = false;}
  };
  label.append(select,message);
  return label;
}

async function refreshPapers() {
  const version = ++listVersion;
  const params = new URLSearchParams({scope:"all"});
  for (const [key, input] of Object.entries(catalogFields)) {
    if (input.value.trim()) params.set(key, input.value.trim());
  }
  if (classicFilter.checked) params.set("is_classic","true");
  $("#paper-clear").hidden = !hasFilters();
  try {
    const {papers} = await api("/api/library/papers?"+params);
    if (listVersion !== version) return;
    catalogError = "";
    catalogPapers = papers;
    graph.setMatches(papers);
    renderPaperList();
  } catch (error) {
    if (listVersion !== version) return;
    catalogError = error.message;
    catalogPapers = [];
    graph.setMatches([]);
    $("#paper-results").replaceChildren();
    $("#paper-count").textContent = catalogError;
  }
}
function renderPaperList() {
  if (catalogError) return;
  const selected = graph.selected();
  // Choosing a dimmed paper explicitly in the map may take us outside the search.
  if (selected && !catalogPapers.some(p=>p.id===selected) && hasFilters()) {
    clearFilters();
    refreshPapers();
    return;
  }
  const papers = catalogPapers.filter(p=>graph.includes(p.id));
  const group = graph.filterName();
  $("#paper-group").hidden = !group;
  $("#paper-group").textContent = group ? group + " ×" : "";
  $("#paper-count").textContent = papers.length + " 篇论文";
  const list = $("#paper-results");
  list.replaceChildren();
  if (!papers.length) {
    const hint = hasFilters() || group ? "没有匹配的论文，请调整检索或筛选条件。" :
      "论文库为空。可以检索 arXiv，或批量导入本地 PDF。";
    list.append(element("p", hint, "empty"));
  }
  papers.sort((a,b)=>(b.publication_year || 0)-(a.publication_year || 0));
  if (selected) papers.sort((a,b)=>Number(b.id===selected)-Number(a.id===selected));
  for (const paper of papers) {
    const row = element("article",undefined,"catalog-row");
    row.classList.toggle("graph-choice", paper.id===selected);
    row.onpointerenter = e=>{if(e.pointerType!=="touch")graph.highlight(paper.id);};
    row.onpointerleave = ()=>graph.highlight(null);
    const summary = element("div");
    const heading = researchTitle(paper);
    const type = catalogFields.publication_type.querySelector('option[value="' + paper.publication_type + '"]')?.textContent;
    const venue = paper.publication_venue?.replace(/\s+\d{4}$/, "");
    const outlet = [venue, paper.publication_year].filter(Boolean).join(" ");
    const metadata = [type, outlet, paper.is_classic ? "经典" : "", paper.topic];
    if (heading === paper.title && paper.short_name !== paper.title) metadata.unshift(paper.short_name);
    summary.append(element("p", metadata.filter(Boolean).join(" · ")), paperLink(paper, heading));
    if (heading !== paper.title) summary.append(element("p", paper.title, "research-original-title"));
    summary.append(bibliographyButton(paper.id), researchPanel(paper, {kind:"catalog"}));
    if (paper.is_public) {
      row.classList.add("public-paper");
      row.append(summary,addButton(paper));
    } else row.append(summary,statusControl(paper,()=>{
      graph.updateStatus(paper);
      if (stateFilter.value) refreshPapers();
    }));
    list.append(row);
  }
}
for (const field of Object.values(catalogFields)) {
  if (field.tagName === "SELECT") field.onchange = refreshPapers;
  else field.oninput = () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(refreshPapers, 180);
  };
}
classicFilter.onchange = refreshPapers;
$("#paper-clear").onclick = () => {
  clearFilters();
  graph.reset();
  refreshPapers();
};
function loadCatalog(focus,options) {
  if (focus) clearFilters();
  refreshPapers();
  graph.load(focus,options);
}
function refreshLibraryViews() {
  overview.refresh();
  if (!$("#papers").hidden) loadCatalog();
  if (!home.closest("[hidden]")) readingHome.refresh();
  // Refresh just the list. Leave open papers, questions and active reading jobs alone.
  const frame = deepReader.querySelector("iframe");
  if (frame && !new URL(frame.dataset.location).searchParams.has("paper")) {
    frame.contentWindow.postMessage({type:"reading-library-changed"}, location.origin);
  }
}
window.addEventListener("paper-added", refreshLibraryViews);
window.addEventListener("bibliography-saved", () => {
  if (!$("#papers").hidden) refreshPapers();
});
mountIntake(refreshLibraryViews);

async function showSource(params) {
  const version = ++sourceVersion;
  const isCurrent = () => sourceVersion === version;
  const bid = params.get("block");
  const evidenceId = params.get("section") || bid;
  const pid = params.get("paper");
  detachRegisteredCollector?.();
  detachRegisteredCollector = undefined;
  const connected = await readingConnected;
  if (!isCurrent()) return;
  modeBar.hidden = !connected;
  if (connected && setReadingMode(params, pid) === "reading") {
    dropReader();
    home.hidden = registered.hidden = true;
    document.title = "精读与问答 · 研析";
    showDeepReader(pid, params);
    return;
  }
  deepReader.hidden = true;
  home.hidden = Boolean(pid);
  registered.hidden = true;
  if (readerEntry?.paper.id !== pid) dropReader();
  else readerEntry?.reader?.suspend();
  if (!pid) {
    document.title = "我的论文 · 研析";
    window.scrollTo(0, 0);
    await readingHome.refresh(params);
    return;
  }
  if (!readerEntry) {
    registered.hidden = false;
    registered.replaceChildren(returnHomeLink(), element("p", "正在读取论文…", "hint"));
  }
  try {
    const paper = readerEntry?.paper || await api(paperURL(pid));
    if (!isCurrent()) return;
    document.title = (paper.short_name || paper.title) + " · 研析";
    const record = params.get("view") === "record";
    if (!record && paper.has_fulltext && !bid?.startsWith("reading-")) {
      const ready = openReader(paper, connected);
      registered.hidden = true;
      readerRoot.hidden = false;
      const reader = await ready;
      if (!isCurrent()) return;
      if (!bid || reader.hasBlock(bid)) {
        await reader.show(params);
        return;
      }
    }
    readerRoot.hidden = true;
    registered.hidden = false;
    showRecord(paper);
    if (!evidenceId) {
      showAcquisition(paper, params, isCurrent, !record);
      if (record) void showRegisteredBlocks(paper, isCurrent);
      window.scrollTo(0, 0);
      return;
    }
    const blocks = await api(paperURL(pid) + "/blocks/" + encodeURIComponent(evidenceId));
    if (!isCurrent()) return;
    showEvidence(paper, blocks, evidenceId);
  } catch (error) {
    if (!isCurrent()) return;
    dropReader();
    registered.hidden = false;
    showSourceError(error);
  }
}

function showRecord(paper) {
  const name = paper.short_name || paper.title;
  registered.replaceChildren(returnHomeLink(), element("h1", name));
  if (paper.title !== name) registered.append(element("p", paper.title, "paper-record-title"));
  registered.append(statusControl(paper));
  const links = element("div", undefined, "paper-record-links");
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

function showAcquisition(paper, params, isCurrent, autoFetch) {
  const actions = element("div", undefined, "paper-acquisition-actions");
  const progress = taskProgress();
  const retrieve = element("button", paper.has_fulltext ? "阅读全文" : "从论文来源获取全文", "reader-action");
  retrieve.type = "button";
  const canFetch = paper.can_fetch ?? Boolean(paper.arxiv_id || paper.openreview_forum);
  let requestVersion = 0;

  function open(result) {
    const next = new URLSearchParams(params);
    next.set("paper", result.paper_id);
    next.delete("view");
    const hash = "#source?" + next;
    if (location.hash === hash) void showSource(next);
    else location.hash = hash;
  }

  const upload = pdfImportButton({
    label: "选择本地 PDF",
    paperId: paper.id,
    isCurrent,
    start() {
      ++requestVersion;
      retrieve.disabled = true;
      return progress.update;
    },
    done: open,
    failed(error) { progress.error(error); retrieve.disabled = false; },
  });
  async function fetchFulltext() {
    if (retrieve.disabled) return;
    const version = ++requestVersion;
    const isLatest = () => isCurrent() && requestVersion === version;
    retrieve.disabled = true;
    progress.update("正在从论文来源获取 PDF…");
    try {
      const task = await api(paperURL(paper.id) + "/fetch", {});
      if (!isLatest()) return;
      const result = task.paper_id ? task : await waitForTask(task, progress.update, isLatest);
      if (!isLatest()) return;
      if (!result?.paper_id) throw new Error("未收到可阅读的论文编号，请重试。");
      open(result);
    } catch (error) {
      if (!isLatest()) return;
      progress.error(error);
      retrieve.textContent = "重试获取全文";
      retrieve.disabled = false;
    }
  }

  retrieve.onclick = paper.has_fulltext ? () => open({paper_id: paper.id}) : fetchFulltext;
  if (paper.has_fulltext || canFetch) actions.append(retrieve);
  if (!paper.has_fulltext) actions.append(upload);
  registered.append(actions, progress.root);
  if (!paper.has_fulltext && !canFetch) {
    registered.append(element("p", "未登记可直接获取的全文来源，可上传本地 PDF。", "hint"));
  }
  if (paper.openalex?.abstract) registered.append(element("h2", "摘要"), element("p", paper.openalex.abstract));
  if (autoFetch && !paper.has_fulltext && canFetch) void fetchFulltext();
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
  const link = element("a","← 我的论文");
  link.href = "#source?mode=original";
  return link;
}

function showSourceError(error) {
  const retry = element("button","重新加载");
  retry.onclick = navigateWorkspace;
  registered.replaceChildren(returnHomeLink(),element("p",error.message),retry);
}

function navigateWorkspace() {
  const [view,query] = workspaceRoute();
  if (view !== "overview") overview.close();
  readingHome.close();
  if (view !== "papers") graph.close();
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
    if (view === "overview") overview.refresh();
    if (view === "components") refreshComponents();
    if (view === "frontier") frontier.open(new URLSearchParams(query).get("paper"));
    if (view === "papers") {
      const params=new URLSearchParams(query);
      if (params.get("scope")==="mine" || (params.has("focus") && !params.has("scope"))) {
        const target = new URLSearchParams({mode:"original"});
        if (params.has("focus")) target.set("focus",params.get("focus"));
        if (params.has("mode")) target.set("groupBy",params.get("mode"));
        if (params.has("expand")) target.set("expand",params.get("expand"));
        location.replace(sourceLink(target));
        return;
      }
      if (params.has("q") || params.has("status")) {
        clearFilters();
        catalogFields.q.value = params.get("q") || "";
        if (Object.hasOwn(states, params.get("status"))) stateFilter.value = params.get("status");
        window.scrollTo(0, 0);
      }
      loadCatalog(params.get("focus"),
        {mode:params.get("mode"),expanded:params.get("expand")==="1"});
    }
  } else {
    showSource(new URLSearchParams(query));
  }
}
window.addEventListener("hashchange",navigateWorkspace);
navigateWorkspace();
