"use strict";

const $ = (selector) => document.querySelector(selector);
const params = new URLSearchParams(location.search);
const paperId = params.get("paper");
const reviewView = params.get("reviews") === "1";
const embedded = window.parent !== window && params.get("embed") === "1";
document.documentElement.classList.toggle("embedded", embedded);

function tellWorkspace(type, paper, reviews, anchor = "") {
  if (embedded) parent.postMessage({type, paper, reviews, anchor}, location.origin);
}

function openReading(href) {
  if (!embedded) {
    location.assign(href);
    return;
  }
  const url = new URL(href, location.href);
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
const statusLabels = { to_read: "待读", skimmed: "已略读", deep_read: "已精读", reread: "值得再读" };
const fieldLabels = { problem: "问题", method: "方法", novelty: "主要贡献", result: "研究发现", cost: "研究投入与约束" };
const kindLabels = { title: "标题", text: "正文", figure: "图", table: "表", equation: "公式" };
const noteLabels = { key: "关键信息", insight: "思考与引申", doubt: "疑点" };
const cardsById = new Map();
const blockSections = new Map();
let blocks = [];
let sections = [];
let activeSection;
let summary;
let mainTitle;
let pendingHash;
const menu = $("#material-menu");
let menuBlock = null;
let highlightTimer;
let highlightedBlock;
let toastTimer;
const minimap = createReadingMinimap(paperId, id => {
  pendingHash = null;
  jump(id);
});

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : { method: "POST" };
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
    throw new Error(typeof error.detail === "string" ? error.detail : "请求失败，请重试");
  }
  return response.status === 204 ? null : response.json();
}

function toast(message) {
  clearTimeout(toastTimer);
  $("#toast").textContent = message;
  toastTimer = setTimeout(() => { $("#toast").textContent = ""; }, 3000);
}

const upload = $("#upload");
const picker = $("#pdf-file");
upload.addEventListener("click", () => picker.click());
picker.addEventListener("change", async () => {
  const file = picker.files[0];
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  upload.disabled = true;
  upload.textContent = "正在上传…";
  try {
    const result = await api("/papers", body);
    openReading("?paper=" + encodeURIComponent(result.paper_id));
  } catch (error) {
    toast(error.message);
  } finally {
    picker.value = "";
    upload.disabled = false;
    upload.textContent = "上传论文";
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
  block.scrollIntoView({ block: "start" });
  block.focus({ preventScroll: true });
  minimap.pin(id);
  tellWorkspace("reading-position", paperId, reviewView, id);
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

function renderSummary(summary) {
  const target = $("#summary");
  target.replaceChildren();
  if (!summary?.items?.length) {
    target.append(element("p", "摘要生成中", "empty"));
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
  group.replaceChildren();
  for (const [value, label] of Object.entries(statusLabels)) {
    const button = element("button", label);
    button.type = "button";
    button.value = value;
    button.setAttribute("aria-pressed", String(value === current));
    button.addEventListener("click", async () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      for (const item of group.children) item.disabled = true;
      try {
        const saved = await api(paperPath + "/status", { status: value });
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
    image.style.maxWidth = `min(100%, ${Math.max(1, (x1 - x0) * 1.9)}px)`;
    image.onload = () => {
      image.style.maxWidth = `min(100%, ${image.naturalWidth * 72 / 200 * 1.9}px)`;
      arrangeBlock(card);
    };
    image.src = "/" + block.img;
  }
  card.querySelector(".translation h3").textContent = translated ? "中文翻译" : "未翻译";
  card.querySelector(".translation p").textContent = translated || block.en;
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

function renderPages(blocks) {
  const pages = $("#pages");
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
    const version = JSON.stringify(block);
    let card = cardsById.get(block.id);
    if (blockVersions.get(block.id) !== version) {
      card = renderBlock(block);
      blockVersions.set(block.id, version);
    }
    if (previous.nextElementSibling !== card) previous.after(card);
    previous = card;
  }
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
  mainTitle = byPage ? null : titles.find((block) => block.page === 1);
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
  renderPages(visible.filter((block) => block !== mainTitle));
  minimap.section(visible, id === "sec-review");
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
  tellWorkspace("reading-position", paperId, reviewView, id);
  tocToggle.setAttribute("aria-expanded", "false");
  const manuscript = $(".manuscript");
  manuscript.scrollIntoView({ block: "start" });
  manuscript.focus({ preventScroll: true });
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
  if (sections.some((section) => section.id === id)) {
    selectSection(id);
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

function updateContent(data, processing = false) {
  const hasPDF = data.paper?.has_fulltext;
  $("#prepare-reading").hidden = !hasPDF || processing || Boolean(data.blocks?.length);
  $("#get-fulltext").hidden = hasPDF !== false || processing;
  $("#get-fulltext").href = "/#source?" + new URLSearchParams({paper:paperId, mode:"original", view:"record"});
  const anchor = Array.from($("#pages").querySelectorAll(".block")).find((node) => {
    const rect = node.getBoundingClientRect();
    return rect.bottom > 0 && rect.top < innerHeight;
  });
  const top = anchor?.getBoundingClientRect().top;
  const previousBlock = blocks[activeSection?.start]?.id;
  if (!activeSection) pendingHash = location.hash.slice(1);
  blocks = data.blocks;
  summary = data.summary;
  // 有些论文只有公开讨论，还没有正文。进入审稿页时不展示空摘要和论文问答。
  const reviewsOnly = !blocks.length && !summary && location.hash === "#sec-review";
  $("#reader").classList.toggle("reviews-only", reviewsOnly);
  buildSections();
  minimap.update(data.paper, blocks);
  const head = $(".paper-head");
  if (mainTitle) head.id = mainTitle.id;
  else head.removeAttribute("id");
  renderToc();
  // 切块、翻译期间保留当前审稿人的展开状态，只在首次载入和任务结束后更新整块内容。
  updateReviewTask(data, processing);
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
  for (const link of historyLog.querySelectorAll("a.source")) {
    if (!blockSections.has(link.hash.slice(1))) link.remove();
  }
}

function watchJob() {
  const source = new EventSource("/api/reading" + paperPath + "/progress");
  const labels = { segment: "切块", glossary: "术语表", translate: "翻译", summary: "摘要", components: "组件", review: "审稿整理" };
  const stages = new Map();
  let pending = false;
  let refreshing = false;
  let finished = false;

  async function refresh() {
    pending = true;
    if (refreshing) return;
    refreshing = true;
    try {
      while (pending) {
        pending = false;
        const processing = !finished;
        updateContent(await api(paperPath), processing);
      }
    } catch (error) {
      toast(error.message);
      if (finished && stages.has("review")) showReviewTask("未能刷新审稿结果，请刷新页面。");
    } finally {
      refreshing = false;
    }
  }

  source.onmessage = ({ data }) => {
    const event = JSON.parse(data);
    if (event.stage === "error") {
      toast(event.message);
      return;
    }
    stages.set(event.stage, event);
    if (event.stage === "review") showReviewProgress(event.message);
    $("#progress-label").textContent = Array.from(stages.values(), (item) =>
      labels[item.stage] + (item.total ? " " + item.done + "/" + item.total : " …")).join(" · ");
    const bar = $("#progress-bar");
    bar.max = event.total || 1;
    if (event.total) bar.value = event.done;
    else bar.removeAttribute("value");
    $("#job-progress").hidden = false;
    if (event.done) refresh();
  };
  source.addEventListener("done", () => {
    finished = true;
    source.close();
    $("#job-progress").hidden = true;
    refresh();
  });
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
let arrangeTimer, pagesWidth = 0;
new ResizeObserver(([entry]) => {
  const width = Math.round(entry.contentRect.width);
  if (width === pagesWidth) return;
  pagesWidth = width;
  clearTimeout(arrangeTimer);
  arrangeTimer = setTimeout(() => cardsById.forEach(arrangeBlock), 150);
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
  $("#reader").classList.toggle("qa-open", open);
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
async function loadLibrary() {
  const version = ++libraryVersion;
  const [papers, available, cards] = await Promise.all([
    api("/papers"), api("/reviews/availability").catch(() => null),
    import("./research.js").catch(() => null),
  ]);
  if (version !== libraryVersion) return;
  const readable = papers.filter((p) => p.has_fulltext || p.block_count > 0);
  const reviewed = papers.filter((p) => available?.[p.id]?.count > 0);
  const visible = reviewView ? reviewed : readable;
  $("#view-papers span").textContent = readable.length;
  $("#view-reviews span").textContent = available ? reviewed.length : "…";
  $(reviewView ? "#view-reviews" : "#view-papers").setAttribute("aria-current", "page");
  const summary = $("#library-summary");
  summary.hidden = true;
  if (!available) {
    summary.textContent = "审稿标记暂时无法载入，请刷新重试。";
    summary.hidden = false;
  } else if (reviewView && reviewed.length) {
    const total = reviewed.reduce((n, p) => n + available[p.id].count, 0);
    const ready = reviewed.filter((p) => available[p.id].state === "ready").length;
    summary.textContent = reviewed.length + " 篇论文，共 " + total + " 份正式审稿，" + ready + " 篇已整理。";
    summary.hidden = false;
  }
  const list = $("#paper-list");
  if (embedded) {
    // Keep upload and the two list filters in one row in the embedded view.
    $("#library .library-head").append($(".nav-actions"));
    $("#library-link").hidden = true;
    $(".masthead").hidden = true;
  }
  if (cards && !$("#library .research-bar")) $("#library .library-views").after(cards.researchBar());
  list.replaceChildren();
  for (const paper of visible) {
    const review = available?.[paper.id];
    const row = element("div", undefined, "paper-row");
    const href = "?paper=" + encodeURIComponent(paper.id) + (reviewView ? "&reviews=1" : "");
    const link = element("a", undefined, "paper-link");
    link.href = href + (reviewView ? "#sec-review" : "");
    const title = cards?.researchTitle(paper) || paper.title;
    const details = [paper.venue, statusLabels[paper.status],
      paper.block_count ? "" : paper.has_fulltext ? "已有全文，可生成精读" : "未导入正文",
      title !== paper.title ? paper.title : ""];
    link.append(element("strong", title), element("small", details.filter(Boolean).join(" · ")));
    row.append(link);
    if (review?.count) {
      const label = { ready: "已整理", partial: "部分整理", original: "可读原文" }[review.state];
      const text = review.count + " 份审稿 · " + label;
      const badge = element("a", text, "review-badge");
      badge.dataset.state = review.state;
      badge.setAttribute("aria-label", [paper.short_name || paper.title, text].join("，"));
      badge.href = href + "#sec-review";
      row.append(badge);
    }
    if (cards) row.append(cards.researchPanel(paper, {kind:"reading"}));
    list.append(row);
  }
  if (!visible.length && (available || !reviewView)) {
    const hint = element("p", reviewView ? "暂未收录正式审稿。" : "点击「上传论文」导入 PDF 并使用已配置的模型生成精读。", "empty");
    if (!reviewView && embedded) {
      const original = element("a", "导入 PDF 并直接阅读原文（无需模型）");
      original.href = "/#source?mode=original";
      original.target = "_top";
      hint.append(element("br"), original);
    }
    list.append(hint);
  }
  $("#library").hidden = false;
}

async function load() {
  if (paperId) {
    if (reviewView) $("#library-link").href = "?reviews=1";
    const job = await api(paperPath + "/job");
    const data = await api(paperPath);
    const paper = data.paper;
    document.title = paper.short_name + " · 阅读工作台";
    $("#title").textContent = paper.title;
    $("#venue").textContent = paper.venue;
    renderStatuses(paper.status);
    $("#reader").hidden = false;
    $("#loading").hidden = true;
    updateContent(data, !job.finished);
    if (!job.finished) watchJob();
    else if (job.errors.length) toast(job.errors.at(-1));
  } else {
    await loadLibrary();
  }
  $("#loading").hidden = true;
}

$("#prepare-reading").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api(paperPath + "/prepare", {});
    await load();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

if (embedded && !paperId) {
  window.addEventListener("message", event => {
    if (event.origin === location.origin && event.source === parent && event.data?.type === "reading-library-changed") {
      loadLibrary().catch(error => toast(error.message));
    }
  });
}

// 浏览器从历史缓存恢复列表时，详情页可能刚刚完成审稿整理。
window.addEventListener("pageshow", (event) => {
  if (event.persisted && !paperId) loadLibrary().catch((error) => toast(error.message));
});
load().then(() => {
  if (!embedded || !paperId || params.get("ask") !== "1") return;
  try {
    questionInput.value = sessionStorage.getItem("yanxi/question/" + paperId) || "";
  } catch { /* Session storage may be unavailable. */ }
  if (blocks.length) setDrawerOpen(true);
  else toast("请先生成精读，再对照原文提问。");
}).catch((error) => { $("#loading").textContent = error.message; });
