"use strict";

const $ = (selector) => document.querySelector(selector);
const params = new URLSearchParams(location.search);
const paperId = params.get("paper");
const reviewView = params.get("reviews") === "1";
const openedReview = location.hash === "#sec-review";
const embedded = window.parent !== window && params.get("embed") === "1";
document.documentElement.classList.toggle("embedded", embedded);
const researchTools = import("./research.js").catch(() => null);
let visitPending = true;

function recordActivity(action) {
  researchTools.then(tools => {
    if (embedded && (!window.frameElement || window.frameElement.closest("[hidden]"))) return;
    tools?.recordPaperActivity(paperId, action);
  });
}

let pdfEdition, pdfScope, headerLinkVisible = true;
function updateFulltextShortcut() {
  $("#reading-open-page").hidden = headerLinkVisible || !hasPDF || !$("#paper-trashed").hidden;
}
function originalUrl(page, id) {
  const query = new URLSearchParams({paper:paperId, mode:"original", from:"detail"});
  if (pdfEdition) query.set("edition", pdfEdition);
  if (pdfScope && !id) query.set("resume", pdfScope);
  if (page) query.set("page", page);
  if (id) {
    query.set("at", id);
    // Same normalized coordinates as the thumbnail, independent of screen size or zoom.
    const box = minimap.boxFor(id);
    if (box) query.set("rect", [box.x, box.y, box.right, box.bottom].map(n => n.toFixed(6)).join(","));
  }
  return "/#source?" + query;
}

function syncFulltextLink() {
  if (!paperId) return;
  updateFulltextShortcut();
  const item = readingPosition.current;
  const href = originalUrl(item?.page, item?.id);
  for (const link of [$("#read-original"), $("#reading-open-page")]) {
    if (link.getAttribute("href") !== href) link.setAttribute("href", href);
    link.title = item ? "从第 " + item.page + " 页当前段落阅读全文" : "阅读全文";
  }
}

function canRead(paper) {
  // 独立调试服务没有 has_fulltext 字段，仍使用它自己的正文块和审稿记录。
  return paper.has_fulltext === true || (!embedded && paper.has_fulltext === undefined);
}

function showCatalogLink(paper) {
  const url = paper.is_trashed ? "/#papers?scope=trash" : "/#papers?" + new URLSearchParams({paper:paper.id});
  if (!embedded) {
    location.replace(url);
    return;
  }
  // 父窗口在切换页面时可能保留旧 iframe，避免旧请求强行跳走。
  $("#reader").hidden = $("#saved-fulltext").hidden = $("#ai-progress").hidden = true;
  watchComponentProgress(null);
  const link = element("a", paper.is_trashed ? "查看回收站" : "去论文库获取全文");
  link.href = url;
  link.target = "_top";
  $("#loading").replaceChildren(paper.is_trashed ? "这篇论文已移入回收站。" : "本机暂无这篇论文的全文。", link);
  $("#loading").hidden = false;
}

function tellWorkspace(type, paper, reviews, anchor = "") {
  if (embedded) parent.postMessage({type, paper, reviews, anchor, scope:readingPosition.scope}, location.origin);
}

function openReading(href) {
  if (!embedded) {
    location.assign(href);
    return;
  }
  const url = new URL(href, location.href);
  if (!paperId && url.searchParams.has("paper")) {
    try {
      sessionStorage.setItem("yanxi.desk.return", JSON.stringify({
        query:deskQuery.value, filter:deskStatus.value, top:window.scrollY
      }));
    } catch { /* The active list is still usable without browser storage. */ }
  }
  tellWorkspace("reading-open", url.searchParams.get("paper"), url.searchParams.get("reviews") === "1", url.hash.slice(1));
}

if (embedded) document.addEventListener("click", event => {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest("a[href]");
  if (!link || link.target || link.getAttribute("href").startsWith("#")) return;
  const url = new URL(link.href);
  if (url.origin === location.origin && url.pathname === "/reading/") {
    event.preventDefault();
    openReading(url.href);
  }
});
const paperPath = "/papers/" + encodeURIComponent(paperId);
const fallbackMarks = { unread:"未读", to_read:"待读", skimmed:"略读", deep_read:"精读" };
const fieldLabels = { problem: "问题", method: "方法", novelty: "主要贡献", result: "研究发现", cost: "研究投入与约束" };
const kindLabels = { title: "标题", text: "正文", figure: "图", table: "表", equation: "公式" };
const noteLabels = { key: "关键信息", insight: "思考与引申", doubt: "疑点" };
const cardsById = new Map();
const blockSections = new Map();
const deferredByBlock = new Map();
const translationView = createTranslationView();
let readingJob;
let detailTools;
let hasPDF;
let markVersion = 0;
let requestingSection;
let requestingMode;
let stages;
const taskLabels = {summary:"仅摘要", translate:"仅翻译", full:"精读"};
let blocks = [];
let sections = [];
let activeSection;
let summary;
let summaryStatus = "";
let stopWatching = () => {};
let mainTitle;
let pendingHash;
let showChoices = location.hash === "#sec-summary";
const menu = $("#material-menu");
let menuBlock = null;
let highlightTimer;
let highlightedBlock;
let toastTimer;
if (paperId) history.scrollRestoration = "manual";
function goToBlock(id) {
  pendingHash = null;
  jump(id);
}
function reportPosition(id) {
  syncFulltextLink();
  if (!embedded) {
    history.replaceState({readingScope:readingPosition.scope}, "", "#" + id);
  } else tellWorkspace("reading-position", paperId, reviewView, id);
}
const readingPosition = createReadingPosition(goToBlock, reportPosition);
const minimap = createReadingMinimap(paperId, goToBlock, readingPosition.track,
  (page, id) => { window.top.location.href = originalUrl(page, id); });
if (paperId) {
  // Keep a single visible entry when the header has scrolled out of view.
  new IntersectionObserver(entries => {
    headerLinkVisible = entries.at(-1).isIntersecting;
    updateFulltextShortcut();
  }).observe($("#read-original"));
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, body, signal) {
  const options = body === undefined ? { signal } : { method: "POST", signal };
  if (body instanceof FormData) options.body = body;
  else if (body != null) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch("/api/reading" + path, options);
  } catch {
    throw new Error("连接失败，请重试");
  }
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const message = typeof error.detail === "string" ? error.detail : "请求失败，请重试";
    throw Object.assign(new Error(message), { status: response.status });
  }
  return response.status === 204 ? null : response.json();
}

function toast(message) {
  clearTimeout(toastTimer);
  $("#toast").textContent = message;
  toastTimer = setTimeout(() => { $("#toast").textContent = ""; }, 3000);
}

const deleteDialog = $("#delete-paper-dialog");
const deleteConfirm = $("#delete-paper-confirm");
const moveBack = $("#move-paper-back");
const deleteCancel = $("#delete-paper-cancel");
const deleteError = $("#delete-paper-error");
const trashChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("yanxi-paper-trash") : null;
let pendingDelete;

function canTrash(paper) {
  return embedded || typeof paper.is_trashed === "boolean";
}

function configureDelete(button, paper, onDeleted) {
  const title = paper.title || paper.short_name || paper.id;
  button.dataset.paper = paper.id;
  button.setAttribute("aria-haspopup", "dialog");
  button.setAttribute("aria-label", "删除论文《" + title + "》");
  button.onclick = () => {
    if (deleteDialog.open || deleteConfirm.disabled) return;
    pendingDelete = { id: paper.id, onDeleted };
    moveBack.hidden = (paperId ? $("#statuses [aria-pressed=true]")?.value : paper.status) === "unread";
    $("#delete-paper-help").textContent = (moveBack.hidden ? "" : "移回论文库会标为未读，保留全文、AI 结果和阅读位置。") +
      "直接删除会同时从两处移除，可在回收站恢复。";
    $("#delete-paper-name").textContent = title;
    deleteError.hidden = true;
    deleteDialog.showModal();
  };
}

deleteCancel.onclick = () => deleteDialog.close();
deleteDialog.onclose = () => { pendingDelete = null; };
deleteDialog.oncancel = event => { if (deleteConfirm.disabled) event.preventDefault(); };
moveBack.onclick = async () => {
  if (!pendingDelete || deleteConfirm.disabled) return;
  const {id,onDeleted} = pendingDelete;
  moveBack.disabled = deleteConfirm.disabled = deleteCancel.disabled = true;
  deleteError.hidden = true;
  try {
    const result = await api("/papers/" + encodeURIComponent(id) + "/status", {status:"unread"}, AbortSignal.timeout(15000));
    if (result.status !== "unread") throw Error("未能确认移回结果，请刷新后重试。");
    const tools = await researchTools;
    tools?.recordPaperActivity(id, "移回论文库");
    tools?.readingChanges?.postMessage({paper:id, mark:"unread"});
    deleteDialog.close();
    onDeleted(true);
  } catch(error) {
    deleteError.textContent = error.message;
    deleteError.hidden = false;
  } finally {
    moveBack.disabled = deleteConfirm.disabled = deleteCancel.disabled = false;
  }
};
deleteConfirm.onclick = async () => {
  if (!deleteDialog.open || deleteConfirm.disabled) return;
  const {id, onDeleted} = pendingDelete;
  moveBack.disabled = deleteConfirm.disabled = deleteCancel.disabled = true;
  deleteConfirm.textContent = "正在移入…";
  deleteError.hidden = true;
  try {
    const response = await fetch("/api/library/papers/" + encodeURIComponent(id) + "/trash", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: "{}",
      signal: AbortSignal.timeout(15000),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || result?.id !== id || !result.is_trashed) {
      deleteError.textContent = result?.error?.message || "未能确认删除结果，请刷新后重试。";
      deleteError.hidden = false;
      return;
    }
  } catch {
    deleteError.textContent = "无法连接研析，请刷新后确认论文状态。";
    deleteError.hidden = false;
    return;
  } finally {
    moveBack.disabled = deleteConfirm.disabled = deleteCancel.disabled = false;
    deleteConfirm.textContent = "直接删除";
  }
  deleteDialog.close();
  if (embedded) tellWorkspace("paper-trash-changed", id);
  else trashChannel?.postMessage({paper:id, is_trashed:true});
  onDeleted();
};

function showTrashStatus(trashed) {
  $("#paper-trashed").hidden = !trashed;
  updateFulltextShortcut();
  $("#delete-paper").hidden = trashed;
  if (trashed) watchComponentProgress(null);
}

if (trashChannel) trashChannel.onmessage = ({data}) => {
  if (typeof data?.paper !== "string" || typeof data.is_trashed !== "boolean") return;
  if (data.is_trashed && pendingDelete?.id === data.paper && deleteDialog.open && !deleteConfirm.disabled) {
    deleteDialog.close();
  }
  if (!paperId) loadLibrary().catch(error => toast(error.message));
  else if (data.paper === paperId && $("#delete-paper").dataset.paper === paperId) {
    showTrashStatus(data.is_trashed);
    if (!data.is_trashed) void watchJob();
  }
};

const upload = $("#upload");
const picker = $("#pdf-file");
const uploadLabel = "导入 PDF";
upload.textContent = uploadLabel;
// Only the standalone development server has no catalog. Direct bookmarks in
// the integrated app return to the canonical list or detail, just like links.
async function standalone() {
  if (embedded) return false;
  try {
    await api("/health");
    const route = new URLSearchParams(params);
    route.delete("embed");
    route.delete("v");
    route.set("mode","reading");
    const anchor = location.hash.slice(1);
    if (anchor) route.set(/^p\d+-b\d+$/.test(anchor) ? "block" : "reading_section", anchor);
    location.replace("/#source?" + route);
    return true;
  } catch (error) {
    if (error.status !== 404) throw error;
    upload.hidden = false;
    return false;
  }
}
upload.addEventListener("click", () => picker.click());
picker.addEventListener("change", async () => {
  const file = picker.files[0];
  if (!file || upload.disabled || upload.hidden) return;
  upload.disabled = true;
  upload.textContent = "正在导入…";
  try {
    const body = new FormData();
    body.append("file", file);
    const result = await api("/papers", body);
    openReading("?paper=" + encodeURIComponent(result.paper_id));
  } catch (error) {
    toast(error.message);
  } finally {
    picker.value = "";
    upload.disabled = false;
    upload.textContent = uploadLabel;
  }
});

function jump(id) {
  const owner = blockSections.get(id);
  if (!owner) return;
  if (!cardsById.has(id)) selectSection(owner, "push");
  const block = document.getElementById(id);
  if (!block) return;
  clearTimeout(highlightTimer);
  highlightedBlock?.classList.remove("highlight");
  highlightedBlock = block;
  block.classList.add("highlight");
  const prompt = block.previousElementSibling;
  const target = prompt?.classList.contains("section-translation") && prompt.offsetHeight ? prompt : block;
  target.scrollIntoView({ block: "start" });
  block.focus({ preventScroll: true });
  minimap.pin(id);
  reportPosition(id);
  highlightTimer = setTimeout(() => block.classList.remove("highlight"), 2000);
}

function cite(id) {
  const link = element("a", "[" + id + "]", "source");
  link.href = "#" + id;
  return link;
}

// 正文中的方括号出处和结构化 sources 都校验，避免重复或跨论文跳转。
function citedText(container, text, sources = []) {
  const seen = new Set();
  let offset = 0;
  for (const match of text.matchAll(/\[(p\d+-b\d+)\]/g)) {
    container.append(text.slice(offset, match.index));
    if (blockSections.has(match[1])) {
      container.append(cite(match[1]));
      seen.add(match[1]);
    }
    offset = match.index + match[0].length;
  }
  container.append(text.slice(offset));
  for (const id of new Set(sources)) {
    if (blockSections.has(id) && !seen.has(id)) container.append(" ", cite(id));
  }
}

function progressText({ stage, done, total, message }) {
  if (stage === "translate_section") {
    return total ? `正在补译，已处理 ${done}/${total} 页` : message || "正在准备补译";
  }
  if (stage === "segment" || stage === "translate") {
    const action = stage === "segment" ? "解析原文" : "翻译正文";
    return total ? `正在${action}，已处理 ${done}/${total} 页` + translationView.progressSuffix() : message || "正在准备精读";
  }
  if (stage === "error") return "处理出现错误，正在等待后续进度";
  if (stage === "summary" && !done) return "正在生成摘要";
  return message || "正在处理论文";
}

function updateTaskButtons() {
  for (const button of document.querySelectorAll("[data-prepare]")) {
    const mode = button.dataset.prepare;
    const completed = mode !== "full" && stages?.[mode];
    button.disabled = Boolean(hasPDF === false || requestingSection || requestingMode || !readingJob?.finished || completed);
  }
}

function progressLabel(tools, results, running, failed) {
  if (!tools?.aiProgressLabel || (!results && !running)) return "AI 进度暂不可用";
  return tools.aiProgressLabel(results, Boolean(running), failed);
}

function renderAIProgress(job, hasPDF) {
  const node = $("#ai-progress");
  node.hidden = hasPDF !== true;
  if (node.hidden) return;
  // 审稿单独展示进度。处理失败时保留已经生成的部分结果和下方的错误详情。
  const failed = job?.finished && job.mode !== "review" && job.errors?.length;
  if (!job) node.textContent = "AI 进度暂不可用";
  else node.textContent = progressLabel(detailTools, stages, !job.finished && job.mode !== "review", failed);
}

function updateJob(job, hasPDF, notice = "") {
  readingJob = job;
  updateSectionActions();
  const errors = job?.errors || [];
  const running = job && !job.finished;
  const button = $("#prepare-reading");
  const missing = !summary?.items?.length;
  // 摘要可能已保存，但之前仍有正文页处理失败。
  const partial = job?.mode === "full" && errors.some(message => /^(切块|术语表|翻译|以下块缺少译文|处理论文|摘要失败)/.test(message));
  const available = Boolean(hasPDF && job?.finished);
  button.hidden = !available || (!missing && !partial && stages?.full);
  button.textContent = partial ? "重试精读" : taskLabels.full;
  for (const mode of ["summary", "translate"]) {
    const only = $("#prepare-" + mode);
    only.hidden = !available || !stages || stages[mode] || (mode === "summary" && !missing);
    const retry = job?.mode === mode && errors.length;
    const done = mode === "summary" ? "已有摘要" : "正文已翻译";
    const again = mode === "summary" ? "重试摘要" : "重试翻译";
    only.textContent = stages?.[mode] ? done : retry ? again : taskLabels[mode];
  }
  $("#prepare-actions").hidden = !$("#prepare-actions button:not([hidden])");
  updateTaskButtons();
  $("#saved-fulltext").hidden = hasPDF !== true;
  renderAIProgress(job, hasPDF);
  const progress = job?.progress;
  const single = ["summary","translate"].includes(job?.mode);
  const label = notice || (running ? (single ? taskLabels[job.mode] + " · " : "") + progressText(progress) : "");
  $("#job-progress").hidden = !label;
  $("#progress-label").textContent = label;
  const bar = $("#progress-bar");
  bar.hidden = !running;
  if (running && progress.total && progress.stage !== "error") {
    bar.max = progress.total;
    bar.value = progress.done;
  } else bar.removeAttribute("value");
  if (running && progress.stage === "review") showReviewProgress(progress.message);
  if (job) {
    const details = $("#job-errors");
    details.hidden = !errors.length;
    details.querySelector("summary").textContent = `查看 ${errors.length} 条处理错误`;
    details.querySelector("ul").replaceChildren(...errors.map(message => element("li", message)));
  }

  if (!missing) return;
  const reason = !job?.section_start && (errors.find(message => message.startsWith("摘要失败")) || errors.at(-1));
  if (notice) summaryStatus = notice;
  else if (job?.section_start) summaryStatus = "暂无摘要，补译只处理选中的部分。";
  else if (running) {
    summaryStatus = label;
    if (!single && ["segment", "glossary", "translate"].includes(progress.stage)) summaryStatus += "。翻译完成后生成摘要。";
    if (["components", "review"].includes(progress.stage)) summaryStatus += "。暂无摘要。";
  } else if (stages?.translate && !reason) summaryStatus = "正文已翻译，可单独生成摘要。";
  else if (job?.mode === "review") summaryStatus = "审稿整理不生成摘要。可点「仅摘要」单独处理。";
  else if (job?.mode === "translate") summaryStatus = "仅翻译不会生成摘要。可点「仅摘要」单独处理。";
  else if (job?.started_at || reason) summaryStatus = "任务已结束，未生成摘要。";
  else if (available && stages) summaryStatus = "全文已导入，尚未启动处理。选择精读会生成摘要、翻译正文并匹配审稿意见。";
  else summaryStatus = blocks.length ? "暂无摘要，当前没有运行中的精读任务。" : "尚未开始精读。";
  if (reason && (!running || reason.startsWith("摘要失败"))) summaryStatus += " " + reason;
  if (activeSection?.id === "sec-summary") renderSummary(summary);
}

function renderSummary(summary) {
  const target = $("#summary");
  target.replaceChildren();
  if (!summary?.items?.length) {
    const status = element("p", summaryStatus, "empty");
    status.setAttribute("role", "status");
    target.append(status);
    return;
  }
  const list = element("dl");
  for (const [field, label] of Object.entries(fieldLabels)) {
    const row = element("div", undefined, "item");
    const detail = element("dd");
    for (const item of summary.items.filter((entry) => entry.field === field)) {
      const line = element("p");
      citedText(line, item.text, item.sources);
      detail.append(line);
    }
    if (!detail.childElementCount) detail.textContent = "暂无摘要条目";
    row.append(element("dt", label), detail);
    list.append(row);
  }
  target.append(list);
}

function renderStatuses(current) {
  const group = $("#statuses");
  if (group.querySelector("button:disabled") || (current && group.querySelector('[aria-pressed="true"]')?.value === current)) return;
  group.replaceChildren();
  for (const [value, label] of Object.entries(detailTools?.readingStates ?? fallbackMarks)) {
    const button = element("button", label);
    button.type = "button";
    button.value = value;
    button.setAttribute("aria-pressed", String(value === current));
    button.addEventListener("click", async () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      for (const item of group.children) item.disabled = true;
      try {
        const saved = await api(paperPath + "/status", { status: value });
        ++markVersion;
        detailTools?.readingChanges?.postMessage({paper:paperId, mark:saved.status});
        recordActivity("修改阅读标记");
        for (const item of group.children) {
          item.setAttribute("aria-pressed", String(item.value === saved.status));
        }
      } catch (error) {
        toast(error.message);
      } finally {
        for (const item of group.children) item.disabled = false;
      }
    });
    group.append(button);
  }
}

function renderBlock(block) {
  const isTitle = block.kind === "title";
  let card = cardsById.get(block.id);
  if (card && card.classList.contains("section-heading") !== isTitle) {
    if (menuBlock === block.id) closeMenu();
    card.remove();
    card = null;
  }
  const isNew = !card;
  if (isNew) {
    const template = $(isTitle ? "#title-template" : "#block-template");
    card = template.content.firstElementChild.cloneNode(true);
  }
  card.id = block.id;
  cardsById.set(block.id, card);
  const id = card.querySelector(".block-id");
  id.textContent = block.id;
  id.href = "#" + block.id;
  const translated = block.zh?.trim();
  if (isTitle) {
    card.querySelector(".heading-text").textContent = translated || block.en;
    card.querySelector(".heading-original").textContent = translated && block.en ? "· " + block.en : "";
    return card;
  }
  card.querySelector(".kind").textContent = kindLabels[block.kind];
  const image = card.querySelector("img");
  // 预留截图空间，避免尚未载入的上方图片挤走出处跳转的位置。
  const [x0, y0, x1, y1] = block.bbox;
  image.width = Math.max(1, Math.round(x1 - x0));
  image.height = Math.max(1, Math.round(y1 - y0));
  image.alt = block.id + " 原文截图";
  if (image.getAttribute("src") !== "/" + block.img) {
    // 截图按 PDF 尺寸的 1.9 倍显示（9–10pt 正文约 17–19px，和译文字号相近）。截图是 200dpi，缩小显示不损清晰度。
    // 拼接截图的宽度和外接框不同，载入后按真实宽度再算一次。
    const original = image.parentElement;
    original.style.setProperty("--image-limit", Math.max(1, (x1 - x0) * 1.9) + "px");
    image.onload = () => {
      original.style.setProperty("--image-limit", image.naturalWidth * 72 / 200 * 1.9 + "px");
      arrangeBlock(card);
    };
    image.src = "/" + block.img;
  }
  card.querySelector(".translation h3").textContent = translated ? "中文翻译" : deferredByBlock.has(block.id) ? "原文" : "未翻译";
  card.querySelector(".translation p").textContent = translated || block.en;
  translationView.attach(card.querySelector(".translation"), block);
  card.querySelector(".notes")?.remove();
  if (block.notes.length) {
    const notes = element("div", undefined, "notes");
    for (const note of block.notes) {
      const box = element("div", undefined, "note " + note.type);
      box.append(element("small", noteLabels[note.type]), element("h3", note.title), element("p", note.body));
      notes.append(box);
    }
    card.querySelector(".side").append(notes);
  }
  if (image.complete) arrangeBlock(card);
  if (!isNew) return card;
  readerLayout.bindImage(card.querySelector(".image-resize"));
  card.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    openMenu(block.id, event.clientX, event.clientY);
  });
  card.querySelector(".more").addEventListener("click", (event) => {
    const rect = event.currentTarget.getBoundingClientRect();
    openMenu(block.id, rect.left, rect.bottom);
  });
  return card;
}

const blockVersions = new Map();

// 切分点可能落在一页中间。按原始块顺序索引闭区间，目录切到子节时仍能找到所属的补译任务。
function indexDeferredSections(ranges = []) {
  deferredByBlock.clear();
  const starts = new Map(ranges.map(range => [range.start_id, { ...range, pendingPages: new Set() }]));
  let current;
  for (const block of blocks) {
    if (starts.has(block.id)) current = starts.get(block.id);
    if (!current) continue;
    deferredByBlock.set(block.id, current);
    if (block.en?.trim() && !block.zh?.trim()) current.pendingPages.add(block.page);
    if (block.id === current.end_id) current = null;
  }
}

function sectionPrompt(range) {
  const panel = element("div", undefined, "section-translation");
  const status = element("p");
  status.setAttribute("role", "status");
  const button = element("button", undefined, "primary translate-section");
  button.type = "button";
  button.dataset.startId = range.start_id;
  button.addEventListener("click", () => translateSection(range.start_id));
  panel.append(status, button);
  return panel;
}

function updateSectionActions() {
  for (const button of document.querySelectorAll("#pages .translate-section")) {
    const id = button.dataset.startId;
    const range = deferredByBlock.get(id);
    if (!range) continue;
    const name = range.kind === "references" ? "参考文献" :
      range.kind === "after_conclusion" ? "本节" : "附录与补充实验";
    const ownJob = readingJob?.section_start === id;
    const failed = ownJob && readingJob.finished && readingJob.errors?.length;
    const status = button.previousElementSibling;
    button.disabled = Boolean(requestingSection || requestingMode) || !readingJob?.finished;
    button.textContent = (failed ? "重试翻译" : "翻译") + name;
    if (requestingSection === id) status.textContent = "正在提交补译请求…";
    else if (!readingJob) status.textContent = "暂时无法确认任务状态。";
    else if (ownJob && !readingJob.finished) status.textContent = progressText(readingJob.progress);
    else if (button.disabled) status.textContent = "当前任务完成后可翻译这部分。";
    else if (failed) status.textContent = "补译未完成，重试只处理剩余内容。";
    else {
      const scope = range.kind === "after_conclusion" ? "结论后的章节" : "这部分";
      status.textContent = `${scope}默认保留原文，可按需翻译（涉及 ${range.pendingPages.size} 页）。`;
    }
    status.append(element("small", `原文范围 ${range.start_id} 至 ${range.end_id}`));
  }
}

async function translateSection(id) {
  if (requestingSection || requestingMode || !readingJob?.finished || !$("#paper-trashed").hidden) return;
  requestingSection = id;
  updateSectionActions();
  updateTaskButtons();
  $("#review-retry").disabled = true;
  try {
    await api(paperPath + "/translate-section", { start_id: id }, AbortSignal.timeout(30000));
    detailTools?.readingChanges?.postMessage({paper:paperId, ai:true});
  } catch (error) {
    toast(error.message);
  } finally {
    // 请求断开时也先核实后端状态，避免重复启动。
    await watchJob();
    requestingSection = null;
    updateTaskButtons();
    updateSectionActions();
  }
}

function renderPages(blocks) {
  const pages = $("#pages");
  for (const panel of pages.querySelectorAll(".section-translation")) panel.remove();
  const pendingRanges = new Set();
  for (const block of blocks) {
    const range = deferredByBlock.get(block.id);
    // 已译完起始页、后续页失败时，原来的入口仍能重试。
    if (range && (range.start_id === block.id || (block.en?.trim() && !block.zh?.trim()))) pendingRanges.add(range);
  }
  const keep = new Set(blocks.map((b) => b.id));
  for (const [id, card] of cardsById) {
    if (!keep.has(id)) {
      card.remove();
      cardsById.delete(id);
      blockVersions.delete(id);
      if (menuBlock === id) closeMenu();
    }
  }
  pages.querySelector(".empty")?.remove();
  let section;
  let previous;
  for (const block of blocks) {
    if (section?.dataset.page !== String(block.page)) {
      section = pages.querySelector(`[data-page="${block.page}"]`);
      if (!section) {
        section = element("section");
        section.dataset.page = block.page;
        section.append(element("h2", "第 " + block.page + " 页", "page-title"));
        const next = Array.from(pages.children).find((item) => Number(item.dataset.page) > block.page);
        pages.insertBefore(section, next || null);
      }
      previous = section.firstElementChild;
    }
    const range = deferredByBlock.get(block.id);
    const version = JSON.stringify([block, Boolean(range), translationView.neighbors.get(block.id)]);
    let card = cardsById.get(block.id);
    if (blockVersions.get(block.id) !== version) {
      card = renderBlock(block);
      blockVersions.set(block.id, version);
    }
    if (previous.nextElementSibling !== card) previous.after(card);
    previous = card;
    if (pendingRanges.delete(range)) {
      const prompt = sectionPrompt(range);
      if (block.kind === "title") {
        card.after(prompt);
        previous = prompt;
      } else card.before(prompt);
    }
  }
  updateSectionActions();
  for (const group of Array.from(pages.children)) {
    if (group.childElementCount === 1) group.remove();
  }
}

function headingLevel(block) {
  // 译文有时省略编号，以原文为准，也识别附录的 A.1 等编号。
  const number = /^\s*((?:\d+|[A-Z])(?:\.\d+)+|\d+)/;
  const match = number.exec(block.en) || number.exec(block.zh);
  return match ? Math.min(3, match[1].split(".").length) : 1;
}

function buildSections() {
  const titles = blocks.filter((block) => block.kind === "title");
  const byPage = titles.length < 2;
  mainTitle = byPage ? null : titles.find((block) => block.page === 1 && !deferredByBlock.has(block.id));
  sections = [
    { id: "sec-summary", label: "整体摘要", level: 1 },
    { id: "sec-review", label: "审稿意见", level: 1 },
  ];
  blockSections.clear();
  const parents = [];
  function begin(id, label, level, start) {
    while (parents.length && (parents.at(-1).level >= level || parents.at(-1).id === "sec-authors")) {
      parents.pop().end = start;
    }
    const section = { id, label, level, start, end: blocks.length };
    sections.push(section);
    parents.push(section);
  }
  for (const [i, block] of blocks.entries()) {
    if (byPage) {
      if (blocks[i - 1]?.page !== block.page) begin("sec-page-" + block.page, "第 " + block.page + " 页", 1, i);
    } else if (block.kind === "title" && block !== mainTitle) {
      begin("sec-" + block.id, block.zh?.trim() || block.en, headingLevel(block), i);
    } else if (!parents.length) {
      begin("sec-authors", "标题与作者", 1, i);
    }
    blockSections.set(block.id, parents.at(-1).id);
  }
}

const tocList = $("#toc-list");
const tocToggle = $("#toc-toggle");
function revealTocEntry(link) {
  if (!link || !tocList.clientHeight) return;
  const row = link.getBoundingClientRect();
  const list = tocList.getBoundingClientRect();
  if (row.top < list.top) tocList.scrollTop += row.top - list.top;
  else if (row.bottom > list.bottom) tocList.scrollTop += row.bottom - list.bottom;
}

tocToggle.addEventListener("click", () => {
  tocToggle.setAttribute("aria-expanded", String(tocToggle.getAttribute("aria-expanded") !== "true"));
  revealTocEntry(tocList.querySelector("[aria-current]"));
});

function renderToc() {
  const existing = new Map(Array.from(tocList.children, (li) => [li.firstChild.hash.slice(1), li]));
  sections.forEach(({ id, label, level }, i) => {
    const li = existing.get(id) || element("li");
    let link = li.firstChild;
    if (!link) {
      link = element("a");
      link.href = "#" + id;
      li.append(link);
    }
    existing.delete(id);
    if (link.textContent !== label) link.textContent = label;
    li.style.setProperty("--level", level);
    if (tocList.children[i] !== li) tocList.insertBefore(li, tocList.children[i] || null);
  });
  for (const li of existing.values()) li.remove();
}

function selectSection(id, historyMode = "replace") {
  const index = sections.findIndex((entry) => entry.id === id);
  if (index < 0) return;
  const section = sections[index];
  const changed = activeSection?.id !== id;
  activeSection = section;
  const hash = "#" + id;
  if (location.hash !== hash) {
    if (historyMode === "push" && !embedded) history.pushState(null, "", hash);
    else if (historyMode === "push") history.replaceState(null, "", hash);
    else if (historyMode === "replace") history.replaceState(null, "", hash);
  }
  const isSummary = id === "sec-summary";
  $(".summary").hidden = !isSummary;
  $(".review").hidden = id !== "sec-review";
  // 审稿意见整行都可点，把悬浮问答按钮移入标题栏，避免遮挡回复和折叠操作。
  if (changed) {
    if (id === "sec-review") $(".review-head").append(qaOpen);
    else if (qaOpen.parentNode !== drawer.parentNode) drawer.before(qaOpen);
  }
  $("#pages").hidden = section.start === undefined;
  const visible = section.start === undefined ? [] : blocks.slice(section.start, section.end);
  const rendered = visible.filter((block) => block !== mainTitle);
  renderPages(rendered);
  readingPosition.section(Boolean(rendered.length));
  minimap.section(rendered, id === "sec-review");
  cardsById.forEach(arrangeBlock);
  if (id === "sec-authors" && !cardsById.size) {
    $("#pages").append(element("p", "暂无作者信息。", "empty"));
  }
  if (isSummary) renderSummary(summary);
  $("#toc-current").textContent = section.label;
  tocList.querySelector("[aria-current]")?.removeAttribute("aria-current");
  const currentLink = tocList.children[index].firstChild;
  currentLink.setAttribute("aria-current", "location");
  if (changed) revealTocEntry(currentLink);
  $("#prev-section").disabled = index === 0;
  $("#next-section").disabled = index === sections.length - 1;
}

function navigateSection(id) {
  pendingHash = null;
  selectSection(id, "push");
  reportPosition(id);
  tocToggle.setAttribute("aria-expanded", "false");
  const manuscript = $(".manuscript");
  manuscript.scrollIntoView({ block: "start" });
  manuscript.focus({ preventScroll: true });
  const first = manuscript.querySelector("#pages .block");
  if (first) minimap.pin(first.id);
}

tocList.addEventListener("click", (event) => {
  const link = event.target.closest("a");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  navigateSection(link.hash.slice(1));
});
for (const [selector, step] of [["#prev-section", -1], ["#next-section", 1]]) {
  $(selector).addEventListener("click", () => {
    navigateSection(sections[sections.indexOf(activeSection) + step].id);
  });
}

function restoreHash(id) {
  if (/^page-[1-9]\d*$/.test(id)) {
    const target = blocks.find(block => block.page === Number(id.slice(5)) && block !== mainTitle);
    if (!target) return false;
    jump(target.id);
  } else if (sections.some((section) => section.id === id)) {
    selectSection(id);
    const first = $("#pages .block");
    if (first) {
      $(".manuscript").scrollIntoView({block: "start"});
      minimap.pin(first.id);
    }
  } else if (blockSections.has(id)) {
    selectSection(blockSections.get(id));
    jump(id);
  } else {
    return false;
  }
  return true;
}

window.addEventListener("hashchange", () => {
  if (!activeSection) return;
  pendingHash = null;
  if (!restoreHash(location.hash.slice(1))) selectSection("sec-summary");
});

function updateContent(data, job) {
  const processing = !job.finished;
  const prior = readingPosition.scope || (!activeSection &&
    (embedded ? params.get("from_scope") : history.state?.readingScope));
  const replaced = prior && prior !== data.reading_scope;
  if (replaced) {
    minimap.reset();
    closeMenu();
    activeSection = pendingHash = null;
    blocks = [];
    renderPages([]);
    for (const link of historyLog.querySelectorAll("a.source")) link.replaceWith(link.textContent);
  }
  if (canTrash(data.paper)) {
    showTrashStatus(Boolean(data.paper.is_trashed));
    configureDelete($("#delete-paper"), data.paper, moved => {
      stopWatching();
      showTrashStatus(!moved);
      openReading(reviewView ? "?reviews=1" : "./");
    });
  }
  const anchor = Array.from($("#pages").querySelectorAll(".block")).find((node) => {
    const rect = node.getBoundingClientRect();
    return rect.bottom > 0 && rect.top < innerHeight;
  });
  const top = anchor?.getBoundingClientRect().top;
  const previousBlock = blocks[activeSection?.start]?.id;
  if (showChoices) {
    pendingHash = "sec-summary";
  } else if (!activeSection) {
    const page = params.get("page");
    pendingHash = replaced ? null : location.hash.slice(1) || (page && "page-" + page);
  }
  blocks = data.blocks;
  indexDeferredSections(data.deferred_sections);
  translationView.update(data, job);
  summary = data.summary;
  stages = data.stages;
  watchComponentProgress(data, job);
  updateJob(job, data.paper?.has_fulltext);
  // A metadata-only record is already in this desk. Keep its mark and reviews
  // available and let the user attach a PDF to this same paper.
  const missing = embedded && data.paper.has_fulltext === false;
  if (missing) {
    pendingHash = "sec-review";
    showChoices = false;
  } else if (!$("#missing-fulltext").hidden && !openedReview) {
    // The empty PDF previously showed reviews as a fallback, not as a choice.
    pendingHash = "sec-summary";
    showChoices = true;
  }
  const reviewsOnly = missing || (!showChoices && !blocks.length && !summary && location.hash === "#sec-review");
  $("#missing-fulltext").hidden = $("#review-supplement").hidden = !missing;
  $("#review-choices").hidden = !embedded || missing || !reviewsOnly;
  $("#reading-tools").hidden = !embedded || missing;
  $("#reader").classList.toggle("reviews-only", reviewsOnly);
  buildSections();
  const readable = blocks.filter(block => block !== mainTitle);
  pdfEdition = data.paper.document_id;
  pdfScope = data.pdf_scope;
  const savedBlock = readingPosition.update(data.reading_scope, readable);
  syncFulltextLink();
  // 仅普通重开时恢复。指定入口、换版和后台任务刷新都保留各自的定位。
  if (!activeSection && !replaced && !pendingHash && !reviewView && params.get("ask") !== "1") {
    pendingHash = savedBlock;
  }
  if (replaced) {
    reportPosition("sec-summary");
    window.scrollTo(0, 0);
  }
  minimap.update(data.paper, readable).then(syncFulltextLink);
  const head = $(".paper-head");
  if (mainTitle) head.id = mainTitle.id;
  else head.removeAttribute("id");
  renderToc();
  // 切块、翻译期间保留当前审稿人的展开状态，只在首次载入和任务结束后更新整块内容。
  updateReviewTask(data, job);
  if (!activeSection || !processing) renderReviewPanel(data);
  if (pendingHash && restoreHash(pendingHash)) {
    pendingHash = null;
  } else {
    // 按页目录变为章节目录时，沿用读者眼前的块。
    const current = sections.find((section) => section.id === activeSection?.id);
    if (!processing) pendingHash = null;
    const nextId = current?.id || blockSections.get(anchor?.id) || blockSections.get(previousBlock) || "sec-summary";
    selectSection(nextId, pendingHash ? "preserve" : "replace");
    if (anchor) {
      const replacement = document.getElementById(anchor.id);
      if (replacement) window.scrollBy(0, replacement.getBoundingClientRect().top - top);
    }
  }
  if (showChoices) {
    // 导入只定位一次。保留阅读记录和问答输入，后续任务刷新不拉回摘要。
    showChoices = false;
    tocToggle.setAttribute("aria-expanded", "false");
    if (!drawer.inert && narrowScreen.matches) setDrawerOpen(false);
    requestAnimationFrame(() => {
      if (activeSection?.id !== "sec-summary" || $("#reader").hidden) return;
      const target = $("#prepare-actions:not([hidden])") || $("#job-progress:not([hidden])") || $(".summary h2");
      target.scrollIntoView({block:"nearest"});
    });
  }
  for (const link of historyLog.querySelectorAll("a.source")) {
    if (!blockSections.has(link.hash.slice(1))) link.remove();
  }
}

function watchJob() {
  stopWatching();
  let source, timer, lastJob;
  let stopped = false, refreshing = false, pending = false;
  let polling = typeof EventSource === "undefined";

  stopWatching = () => {
    stopped = true;
    clearTimeout(timer);
    source?.close();
  };

  function schedule(delay) {
    if (refreshing) { pending = true; return; }
    clearTimeout(timer);
    if (!stopped) timer = setTimeout(refresh, delay);
  }

  // SSE 重连会重放历史事件。合并通知后只读最新快照，串行刷新，避免旧请求覆盖结果。
  function subscribe() {
    source = new EventSource("/api/reading" + paperPath + "/progress");
    source.onmessage = () => schedule(100);
    source.addEventListener("done", () => {
      source.close();
      source = null;
      schedule(0);
    });
    source.onerror = () => {
      source.close();
      source = null;
      polling = true;
      schedule(0);
    };
  }

  async function refresh() {
    if (stopped) return;
    refreshing = true;
    pending = false;
    let delay = polling ? 3000 : 15000;
    try {
      const job = await api(paperPath + "/job", undefined, AbortSignal.timeout(15000));
      if (stopped) return;
      const { stage, done } = job.progress;
      const changed = !lastJob || job.started_at !== lastJob.started_at ||
        stage !== lastJob.progress.stage || done !== lastJob.progress.done;
      // 正文只在首次载入、入库进度变化、阶段切换和结束时获取。
      if (job.finished || changed) {
        const beforeSave = markVersion;
        const [data, tools] = await Promise.all([api(paperPath, undefined, AbortSignal.timeout(30000)), researchTools]);
        if (stopped) return;
        detailTools = tools;
        hasPDF = data.paper.has_fulltext;
        if (!canRead(data.paper) && (data.paper.is_trashed || (!embedded && location.hash !== "#sec-review"))) {
          stopWatching();
          readingJob = null;
          showCatalogLink(data.paper);
          return;
        }
        if (!lastJob) {
          document.title = data.paper.short_name + " · 阅读工作台";
          $("#title").textContent = data.paper.title;
          $("#venue").textContent = data.paper.venue;
          if (beforeSave === markVersion) renderStatuses(data.paper.status);
          $("#reader").hidden = false;
          $("#loading").hidden = true;
        }
        updateContent(data, job);
        // Translation and review jobs can refresh the same document many times.
        if (visitPending && !data.paper.is_trashed) {
          visitPending = false;
          recordActivity(reviewView ? "查看审稿" : "打开精读");
        }
      } else if (job.errors.length !== lastJob.errors.length || job.progress.message !== lastJob.progress.message) {
        updateJob(job, hasPDF);
      }
      const subscribedReview = lastJob?.mode === "review" && !lastJob.finished;
      lastJob = job;
      if (job.finished) {
        stopWatching();
        if (job.mode === "review" && subscribedReview) {
          detailTools?.readingChanges?.postMessage({paper:paperId, reviews:true});
        }
      }
      else if (!polling && !source) subscribe();
    } catch (error) {
      if (stopped) return;
      const permanent = [400, 401, 403, 404, 422].includes(error.status);
      const notice = permanent ? error.message : "暂时无法确认任务状态，稍后自动重连。";
      if ($("#reader").hidden) $("#loading").textContent = notice;
      else updateJob(null, hasPDF, notice);
      if (permanent) stopWatching();
      lastJob = null;
      delay = 3000;
    } finally {
      refreshing = false;
      if (!stopped) schedule(pending ? 0 : delay);
    }
  }
  return refresh();
}

function openMenu(blockId, x, y) {
  menuBlock = blockId;
  menu.hidden = false;
  menu.style.left = Math.max(0, Math.min(x, innerWidth - menu.offsetWidth - 6)) + "px";
  menu.style.top = Math.max(0, Math.min(y, innerHeight - menu.offsetHeight - 6)) + "px";
  menu.focus({ preventScroll: true });
}

function closeMenu() {
  menu.hidden = true;
  menuBlock = null;
}

document.addEventListener("pointerdown", (event) => {
  if (event.target !== menu) closeMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.isComposing) return;
  if (menuBlock) {
    cardsById.get(menuBlock).querySelector(".more").focus({ preventScroll: true });
    closeMenu();
  } else if (!drawer.inert) {
    setDrawerOpen(false);
  }
});
window.addEventListener("scroll", closeMenu);
window.addEventListener("resize", closeMenu);
menu.addEventListener("click", async () => {
  const blockId = menuBlock;
  if (!blockId) return;
  closeMenu();
  try {
    const sourceId = blocks.find(block => block.id === blockId)?.shared_id || blockId;
    const material = await api("/materials", { paper_id: paperId, block_id: sourceId, tags: [], note: "" });
    const card = cardsById.get(blockId);
    if (embedded && card && material?.id) {
      const link = card.querySelector(".saved-material") || element("a", "查看这张素材", "saved-material");
      link.href = "/#library?" + new URLSearchParams({saved: material.id});
      link.target = "_parent";
      card.append(link);
    }
    toast("已存入素材库");
  } catch (error) {
    toast(error.message);
  }
});

const drawer = $("#qa");
const qaOpen = $("#qa-open");
const historyLog = $("#qa-history");
const questionInput = $("#question");
// 自动排版：截图左、译文和解读右；截图左、解读放下方横排；整块上下排。三种都量一下，取整块最矮的，少留空白。
function arrangeBlock(card) {
  const side = card.querySelector(".side");
  if (!side || !card.isConnected) return;
  const notes = card.querySelector(".notes");
  const pair = card.querySelector(".pair");
  const layouts = [[false, side], [true, side]];
  if (notes) layouts.splice(1, 0, [false, pair]);
  let best, bestHeight = Infinity;
  for (const layout of layouts) {
    const [stacked, home] = layout;
    card.classList.toggle("stacked", stacked);
    if (notes) home.append(notes);
    if (card.offsetHeight < bestHeight - 1) [best, bestHeight] = [layout, card.offsetHeight];
  }
  card.classList.toggle("stacked", best[0]);
  if (notes) best[1].append(notes);
}

// 窗口缩放、问答抽屉开合都会改变正文宽度，宽度变了就重排。
const readerLayout = createReadingLayout(minimap, () => cardsById.forEach(arrangeBlock));
let arrangeTimer, pagesWidth = 0;
new ResizeObserver(([entry]) => {
  const width = Math.round(entry.contentRect.width);
  if (width === pagesWidth) return;
  pagesWidth = width;
  clearTimeout(arrangeTimer);
  arrangeTimer = setTimeout(() => readerLayout.keepPosition(() => cardsById.forEach(arrangeBlock)), 150);
}).observe($("#pages"));

const narrowScreen = matchMedia("(max-width: 900px)");

function syncDrawerBackground() {
  const covered = !drawer.inert && narrowScreen.matches;
  $(".reader-content").inert = covered;
  $(".masthead").inert = covered;
}

function setDrawerOpen(open) {
  drawer.inert = !open;
  qaOpen.setAttribute("aria-expanded", String(open));
  readerLayout.keepPosition(() => {
    $("#reader").classList.toggle("qa-open", open);
    readerLayout.apply();
  });
  syncDrawerBackground();
  (open ? questionInput : qaOpen).focus({ preventScroll: true });
}

qaOpen.addEventListener("click", () => setDrawerOpen(true));
$("#qa-close").addEventListener("click", () => setDrawerOpen(false));
narrowScreen.addEventListener("change", syncDrawerBackground);

document.addEventListener("click", (event) => {
  const link = event.target.closest("a.source, a.block-id");
  if (link) {
    event.preventDefault();
    if (drawer.contains(link) && narrowScreen.matches) setDrawerOpen(false);
    pendingHash = null;
    jump(link.hash.slice(1));
  }
});

questionInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    questionInput.form.requestSubmit();
  }
});

$("#question-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  const question = questionInput.value.trim();
  if (!question || button.disabled) { questionInput.focus(); return; }
  const turn = element("div", undefined, "qa-turn");
  const output = element("p", "思考中", "qa-answer");
  turn.append(element("h3", question), output);
  historyLog.append(turn);
  historyLog.scrollTop = historyLog.scrollHeight;
  questionInput.value = "";
  button.disabled = true;
  try {
    const result = await api(paperPath + "/qa", { question });
    const answer = typeof result === "string" ? result : result?.answer;
    if (typeof answer !== "string") throw new Error("问答返回的数据缺少回答正文");
    output.replaceChildren();
    citedText(output, answer, result.sources);
  } catch (error) {
    output.textContent = error.message;
  } finally {
    button.disabled = false;
    historyLog.scrollTop = historyLog.scrollHeight;
  }
});

let libraryVersion = 0;
let currentLibrary;
const deskQuery = $("#desk-query"), deskStatus = $("#desk-status");
const selection = $("#desk-selection"), picked = new Map();
const operation = $("#desk-operation"), selectAll = $("#desk-all"), applySelection = $("#desk-apply");
let applying = false, confirmingTrash = false, deskTop = 0;
if (embedded && !paperId) {
  try {
    const last = JSON.parse(sessionStorage.getItem("yanxi.desk.return"));
    sessionStorage.removeItem("yanxi.desk.return");
    if (last) {
      deskQuery.value = last.query || "";
      deskStatus.value = last.filter || "";
      if (Number.isFinite(last.top)) deskTop = last.top;
    }
  } catch { /* No previous search or browser storage. */ }
  if (reviewView) deskStatus.value = "reviews";
}
function updateSelection(reset = true) {
  if (reset) {
    confirmingTrash = false;
    $("#desk-feedback").textContent = "";
  }
  const all = [...document.querySelectorAll(".desk-pick")];
  const selected = all.filter(box=>box.checked).length;
  selectAll.indeterminate = selected>0 && selected<all.length;
  selectAll.checked = selected>0 && selected===all.length;
  selectAll.disabled = !all.length;
  $("#desk-clear").disabled = !picked.size;
  const extra = picked.size-selected;
  $("#desk-picked").textContent = "已选 "+picked.size+" 篇"+(extra ? "（含筛选外 "+extra+" 篇）":"");
  applySelection.disabled = !picked.size || !operation.value || applying;
  applySelection.textContent = confirmingTrash ? "确认移入回收站" : "应用";
}
function selectMode(active) {
  if (applying) return;
  selection.hidden = !active;
  $("#library").classList.toggle("selecting",active);
  picked.clear();
  operation.value = "";
  if (currentLibrary) renderLibrary(...currentLibrary);
  parent.postMessage({type:"reading-select",active},location.origin);
}
selectAll.onchange = () => {
  for (const box of document.querySelectorAll(".desk-pick")) {
    if (selectAll.checked) picked.set(box.dataset.id,box.dataset.status);
    else picked.delete(box.dataset.id);
    box.checked = selectAll.checked;
  }
  updateSelection();
};
$("#desk-clear").onclick = () => {
  picked.clear();
  for (const box of document.querySelectorAll(".desk-pick")) box.checked=false;
  updateSelection();
};
operation.onchange = () => updateSelection();
applySelection.onclick = () => {
  if (applying || !picked.size || !operation.value || selection.hidden) return;
  if (operation.value === "trash" && !confirmingTrash) {
    confirmingTrash = true;
    $("#desk-feedback").textContent = "将从工作台和论文库移除 "+picked.size+" 篇，可在论文库回收站恢复。";
    updateSelection(false);
    return;
  }
  const selected = currentLibrary[0].filter(p=>picked.has(p.id)).map(({id,title})=>({id,title,status:picked.get(id)}));
  if (!selected.length) return;
  applying = $("#library").inert = true;
  parent.postMessage({type:"reading-batch",selected,action:operation.value},location.origin);
};
deskQuery.oninput = deskStatus.onchange = () => {
  if (currentLibrary) renderLibrary(...currentLibrary);
};
let libraryOrder;
let progressTimer;
async function loadLibrary() {
  clearTimeout(progressTimer);
  const version = ++libraryVersion;
  const [papers, available, cards] = await Promise.all([
    api("/papers?scope=reading"), api("/reviews/availability").catch(() => null),
    researchTools,
  ]);
  if (version === libraryVersion) renderLibrary(papers, available, cards);
}

// 多篇论文共用一次核对。保留已有列表和排序，仅在提取完成后更新对应论文的研究卡。
function followLibraryProgress(pending, tools) {
  clearTimeout(progressTimer);
  const version = libraryVersion;
  async function refresh() {
    if (version !== libraryVersion) return;
    if (!document.hidden) {
      try {
        const rows = await api("/papers?scope=reading", undefined, AbortSignal.timeout(15000));
        if (version !== libraryVersion) return;
        const latest = new Map(rows.map(paper => [paper.id, paper]));
        for (const [id, {paper, node, methods}] of pending) {
          const fresh = latest.get(id);
          if (!fresh || !node.isConnected) {
            if (node.isConnected) node.textContent = "AI 进度暂不可用";
            renderComponentProgress(methods, null);
            pending.delete(id);
            continue;
          }
          paper.reading_stages = fresh.reading_stages;
          paper.reading_running = fresh.reading_running;
          paper.reading_failed = fresh.reading_failed;
          const previous = paper.component_extraction?.status;
          paper.component_extraction = fresh.component_extraction;
          paper.block_count = fresh.block_count;
          renderComponentProgress(methods, paper.component_extraction);
          if (previous !== "done" && paper.component_extraction?.status === "done" && tools?.researchPanel) {
            const panel = node.closest(".paper-row")?.querySelector(".research-panel");
            if (panel) panel.replaceWith(tools.researchPanel(paper, {kind:"reading"}));
          }
          node.textContent = progressLabel(tools, paper.reading_stages, paper.reading_running, paper.reading_failed);
          if (!paper.reading_running && !componentBusy(paper.component_extraction)) pending.delete(id);
        }
      } catch {
        if (version !== libraryVersion) return;
        for (const [id, {node, methods, paper}] of pending) {
          if (node.isConnected) {
            if (paper.reading_running) node.textContent = "AI 进度暂不可用";
            if (componentBusy(paper.component_extraction)) renderComponentProgress(methods, {status:"unknown"});
          }
          else pending.delete(id);
        }
      }
    }
    if (pending.size) progressTimer = setTimeout(refresh, 3000);
  }
  if (pending.size) progressTimer = setTimeout(refresh, 3000);
}

function renderLibrary(papers, available, cards) {
  currentLibrary = [papers, available, cards];
  const local = papers.filter(p => !p.is_trashed);
  const readable = local.filter(p => p.has_fulltext !== undefined || p.block_count > 0);
  const reviewed = local.filter(p => available?.[p.id]?.count > 0);
  const query = deskQuery.value.trim().toLowerCase();
  const reviews = embedded ? deskStatus.value === "reviews" : reviewView || deskStatus.value === "reviews";
  const visible = (reviews ? reviewed : readable).filter(p => (!deskStatus.value || deskStatus.value==="reviews" || deskStatus.value === p.status) &&
    (!query || [p.title, p.short_name, p.id, p.venue, p.authors, p.doi, cards?.researchTitle(p)].join(" ").toLowerCase().includes(query)));
  $("#desk-filters").hidden = false;
  $("#desk-matches").textContent = visible.length + " 篇";
  $("#view-papers span").textContent = readable.length;
  $("#desk-status option[value=reviews]").textContent = available ? "有审稿 · "+reviewed.length : "有审稿";
  $("#view-reviews span").textContent = available ? reviewed.length : "…";
  $(reviewView ? "#view-reviews" : "#view-papers").setAttribute("aria-current", "page");
  const summary = $("#library-summary");
  summary.hidden = true;
  if (!available) {
    summary.textContent = "审稿标记暂时无法载入，请刷新重试。";
    summary.hidden = false;
  } else if (reviews && visible.length) {
    const total = visible.reduce((n, p) => n + available[p.id].count, 0);
    const ready = visible.filter((p) => available[p.id].state === "ready").length;
    summary.textContent = visible.length + " 篇论文，共 " + total + " 份正式审稿，" + ready + " 篇已整理。";
    summary.hidden = false;
  }
  const list = $("#paper-list");
  if (embedded) {
    $("#library .library-head").hidden = $(".masthead").hidden = true;
  }
  if (cards && !libraryOrder) {
    libraryOrder = cards.paperSorter(list);
    if (embedded) {
      const density = element("details",undefined,"desk-display");
      density.append(element("summary","显示"), libraryOrder.controls.querySelector(".research-bar"));
      libraryOrder.controls.querySelector(".paper-sort").after(density);
      $("#desk-matches").before(libraryOrder.controls);
    } else $("#library .library-views").after(libraryOrder.controls);
  }
  list.replaceChildren();
  const pending = new Map();
  for (const paper of visible) {
    const review = available?.[paper.id];
    const row = element("div", undefined, "paper-row");
    const href = "?paper=" + encodeURIComponent(paper.id) + (reviews ? "&reviews=1" : "");
    const link = element("a", undefined, "paper-link");
    link.href = href + (reviews ? "#sec-review" : "");
    const title = cards?.researchTitle(paper) || paper.title;
    const status = (cards?.readingStates ?? fallbackMarks)[paper.status] || "未标记";
    const details = [cards?.publicationLabel(paper) ?? paper.venue, "个人阅读标记「" + status + "」",
      paper.has_fulltext ? "本机全文" : paper.block_count ? "" : "待补全文"];
    const meta = element("small", details.filter(Boolean).join(" · "), "paper-meta");
    if (paper.has_fulltext) {
      const node = element("span", progressLabel(cards, paper.reading_stages, paper.reading_running, paper.reading_failed), "ai-progress");
      const methods = element("span", "", "component-progress");
      renderComponentProgress(methods, paper.component_extraction);
      meta.append(" · ", node, methods);
      if (paper.reading_running || componentBusy(paper.component_extraction)) pending.set(paper.id, {node, methods, paper});
    }
    if (title !== paper.title) meta.append(" · ", paper.title);
    link.append(element("strong", title), meta);
    if (!selection.hidden) {
      const box = element("input",undefined,"desk-pick");
      box.type = "checkbox";
      box.dataset.id = paper.id;
      box.dataset.status = paper.status;
      box.setAttribute("aria-label","选择《"+title+"》");
      box.checked = picked.has(paper.id);
      box.onchange = () => {
        if (box.checked) picked.set(paper.id,paper.status);
        else picked.delete(paper.id);
        updateSelection();
      };
      link.removeAttribute("href");
      link.onclick = () => box.click();
      row.append(box);
    }
    row.append(link);
    const actions = element("div", undefined, "paper-row-actions");
    if (paper.has_fulltext === false) {
      const supplement = element(embedded ? "button" : "a", "补充全文", "paper-original-link");
      if (embedded) supplement.onclick = () => tellWorkspace("reading-supplement", paper.id);
      else supplement.href = "/#papers?" + new URLSearchParams({paper:paper.id});
      actions.append(supplement);
    }
    if (!paper.is_trashed) {
      const label = {ready:"已整理", partial:"待补齐", original:"待整理"}[review?.state];
      const text = review?.count ? review.count + " 份审稿 · " + (label || "查看") : "审稿意见";
      const badge = element("a", text, review?.count ? "review-badge" : "review-entry");
      if (review) badge.dataset.state = review.state;
      badge.setAttribute("aria-label", [paper.short_name || paper.title, text].join("，"));
      badge.href = href + "#sec-review";
      actions.append(badge);
    }
    if (canTrash(paper)) {
      const remove = element("button", "删除", "paper-delete");
      remove.type = "button";
      configureDelete(remove, paper, moved => {
        if (row.isConnected) renderLibrary(papers.filter(p => p.id !== paper.id), available, cards);
        else loadLibrary().catch(error => toast(error.message));
        toast(moved ? "已移回论文库，阅读成果已保留。" : "已移入回收站，可在论文库恢复。");
      });
      actions.append(remove);
    }
    if (selection.hidden && actions.childElementCount) row.append(actions);
    if (cards) row.append(cards.researchPanel(paper, {kind:"reading"}));
    list.append(row);
  }
  followLibraryProgress(pending, cards);
  libraryOrder?.refresh();
  if (!selection.hidden) {
    const valid = new Set(readable.map(p=>p.id));
    for (const id of picked.keys()) if (!valid.has(id)) picked.delete(id);
    updateSelection(!applying);
  }
  if (!visible.length && (available || !reviews)) {
    const empty = reviews && !query ? "暂无正式审稿。" : query || deskStatus.value
      ? "没有匹配的论文，请调整搜索或状态。"
      : embedded ? "工作台暂无论文，请从论文库导入。" : "暂未导入论文正文。";
    list.append(element("p", empty, "empty"));
  }
  $("#library").hidden = false;
  if (deskTop) {
    window.scrollTo(0,deskTop);
    deskTop = 0;
  }
}

async function load() {
  if (await standalone()) return;
  if (paperId) {
    if (embedded) {
      $("#library-link").textContent = "← 返回工作台";
      $("#record-link").href = "/#papers?" + new URLSearchParams({paper:paperId});
      $("#review-supplement").onclick = () => tellWorkspace("reading-supplement", paperId);
      $("#review-choices").href = "?paper=" + encodeURIComponent(paperId) + "#sec-summary";
      const tools = $("#reading-tools");
      for (const link of tools.querySelectorAll("[data-tool]")) {
        const tool = link.dataset.tool;
        const destination = tool === "figures" ? {figures:"1"} : {tool};
        link.href = "/#source?" + new URLSearchParams({paper:paperId, mode:"original", from:"detail", ...destination});
      }
      document.addEventListener("click", e=>{
        if (!tools.contains(e.target) || e.target.closest("a")) tools.open = false;
      });
      tools.onkeydown = e=>{
        if (e.key === "Escape") {tools.open=false; tools.querySelector("summary").focus();}
      };
    }
    if (reviewView) $("#library-link").href = "?reviews=1";
    await watchJob();
  } else {
    await loadLibrary();
    $("#loading").hidden = true;
  }
}

$("#prepare-actions").addEventListener("click", async event => {
  const button = event.target.closest("[data-prepare]");
  if (!button || button.disabled || button.hidden || !$("#paper-trashed").hidden) return;
  requestingMode = button.dataset.prepare;
  updateTaskButtons();
  updateSectionActions();
  $("#review-retry").disabled = true;
  try {
    await api(paperPath + "/prepare", {mode:requestingMode}, AbortSignal.timeout(30000));
    detailTools?.readingChanges?.postMessage({paper:paperId, ai:true});
  } catch (error) {
    toast(error.message);
  } finally {
    // 即使启动请求断开，服务也可能已经接收。核实状态后再允许重试。
    await watchJob();
    requestingMode = null;
    updateTaskButtons();
    updateSectionActions();
  }
});

researchTools.then(tools => {
  tools?.readingChanges?.addEventListener("message", ({data}) => {
    if (Array.isArray(data?.updates)) {
      if (!paperId) {
        if (!embedded) loadLibrary().catch(error => toast(error.message));
        return; // Embedded lists are refreshed once by the parent.
      }
      data = data.updates.find(update => update.paper === paperId);
      if (data?.is_trashed) { showTrashStatus(true); return; }
    }
    if (!data?.paper || (embedded && window.frameElement?.closest("[hidden]"))) return;
    if (!paperId) loadLibrary().catch(error => toast(error.message));
    else if (data.paper === paperId) {
      if (Object.hasOwn(tools.readingStates, data.mark)) {
        ++markVersion;
        renderStatuses(data.mark);
      } else if ((data.ai || data.reviews) && !requestingMode && !requestingSection) void watchJob();
    }
  });
});

if (embedded && paperId) {
  window.addEventListener("message", event => {
    if (event.origin !== location.origin || event.source !== parent) return;
    if (event.data?.type === "reading-fulltext-ready" && event.data.paper === paperId) {
      // A second tab may have replaced the PDF for the same paper. Refresh the
      // document and job together without reloading the iframe or its draft.
      if (!requestingMode && !requestingSection) void watchJob();
    } else if (event.data?.type === "reading-visible") {
      visitPending = true;
      showChoices = event.data.showChoices === true;
      watchJob().then(() => {
        if (event.data.showChoices) return;
        const block = $("#reading-progress").dataset.block;
        if (block && !$("#reader").hidden && !$("#pages").hidden) reportPosition(block);
      });
    }
  });
}

if (embedded && !paperId) {
  document.addEventListener("click",e=>{
    const menu=$(".desk-display");
    if (menu && (!menu.contains(e.target) || e.target.closest("button"))) menu.open=false;
  });
  document.addEventListener("keydown",e=>{
    if (e.key!=="Escape" || document.querySelector("dialog[open]")) return;
    const menu=$(".desk-display[open]");
    if (menu) {menu.open=false; menu.querySelector("summary").focus();}
    else if (!selection.hidden) selectMode(false);
  });
  window.addEventListener("message", event => {
    if (event.origin !== location.origin || event.source !== parent) return;
    const data=event.data;
    if (data?.type==="reading-select") selectMode(selection.hidden);
    if (data?.type==="reading-batch" && applying) {
      if (data.progress) { $("#desk-feedback").textContent=data.progress; return; }
      applying = $("#library").inert = false;
      for (const update of data.updates) picked.delete(update.paper);
      if (!data.failures.length) selectMode(false);
      else {
        updateSelection();
        toast(data.failures.length+" 篇未完成。"+data.failures.slice(0,2).join(" / "));
      }
    }
    if (["reading-library-changed", "reading-visible"].includes(data?.type)) {
      if (data.type==="reading-visible" && !selection.hidden) selectMode(false);
      if (data.revealImports) {
        // Newly imported papers are marked 待读 and may be hidden by the current filter.
        deskQuery.value = deskStatus.value = "";
        window.scrollTo(0, 0);
      }
      loadLibrary().catch(error => toast(error.message));
    }
  });
}

// 浏览器从历史缓存恢复列表时，详情页可能刚刚完成审稿整理。
window.addEventListener("pageshow", (event) => {
  if (event.persisted) load().catch((error) => toast(error.message));
});
load().then(() => {
  if (!embedded || !paperId || $("#reader").hidden || params.get("ask") !== "1") return;
  try {
    questionInput.value = sessionStorage.getItem("research-assistant/question/" + paperId) || "";
  } catch { /* Session storage may be unavailable. */ }
  if (blocks.length) setDrawerOpen(true);
  else toast("请先生成精读，再对照原文提问。");
}).catch((error) => { $("#loading").textContent = error.message; });
