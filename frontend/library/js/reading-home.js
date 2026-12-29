import {api, element} from "./library.js";
import {aiProgressLabel, paperSorter, publicationLabel, readingStates, researchPanel, researchTitle} from "/reading/research.js";
import {followReading, reviewLink} from "./paper-access.js";
import {matchesPaper} from "./discovery.js";
import {bibliographyButton} from "./bibliography.js";
import {mountPaperGraph} from "./paper-graph.js?v=timeline1";
import {beginImport, pdfImportButton, taskProgress} from "./paper-import.js";

function paperCard(paper, graph, statusControl, onChange) {
  const item = element("li");
  const link = element("a", undefined, "reading-home__card");
  const route = new URLSearchParams({paper: paper.id, mode: "original"});
  link.href = "#source?" + route;

  const metadata = element("div", undefined, "reading-home__paper-meta");
  const availability = element("span", undefined, "reading-home__availability reading-home__availability--fulltext");
  function renderProgress() {
    availability.textContent = "本机全文 · " + aiProgressLabel(paper.reading_stages, paper.reading_running, paper.reading_failed);
  }
  renderProgress();
  if (paper.reading_running) queueMicrotask(() => {
    void followReading(paper, () => item.isConnected && !item.closest("[hidden]"), renderProgress);
  });
  metadata.append(element("span", [publicationLabel(paper), paper.is_classic ? "经典" : ""].filter(Boolean).join(" · "), "paper-meta"), availability);

  const body = element("div", undefined, "reading-home__paper-body");
  const name = researchTitle(paper);
  body.append(element("h2", name));
  if (paper.title !== name) body.append(element("p", paper.title));

  const action = element("div", undefined, "reading-home__paper-action");
  const label = element("span", "阅读原文", "reading-home__open");
  const arrow = element("span", "→", "reading-home__arrow");
  arrow.setAttribute("aria-hidden", "true");
  label.append(arrow);
  link.append(metadata, body, label);
  action.append(bibliographyButton(paper.id), reviewLink(paper), statusControl(paper, () => onChange(paper)));
  item.append(link, researchPanel(paper, {kind:"home"}), action);
  item.classList.toggle("graph-choice", paper.id === graph.selected());
  item.onpointerenter = event => { if (event.pointerType !== "touch") graph.highlight(paper.id); };
  item.onpointerleave = () => graph.highlight(null);
  return item;
}

export function mountReadingHome(root, statusControl, onSaved) {
  const home = element("div", undefined, "reading-home");
  const heading = element("div", undefined, "reading-home__heading");
  const search = element("label", undefined, "reading-home__search");
  const input = element("input");
  input.type = "search";
  input.setAttribute("aria-label", "搜索论文");
  input.placeholder = "搜索论文名、简称或编号";
  search.append(input);
  const progress = taskProgress();
  const actions = element("div", undefined, "reading-home__heading-actions");
  let follow;
  const upload = pdfImportButton({
    label: "导入 PDF",
    start() {
      follow = beginImport();
      return progress.update;
    },
    done(result) {
      progress.hide();
      onSaved(result.paper_id, follow() && !root.closest("[hidden]"));
    },
    failed: progress.error,
  });
  actions.append(search, upload);
  heading.append(element("h1", "我的论文"), actions);

  const toolbar = element("div", undefined, "reading-home__toolbar");
  const filters = element("div", undefined, "reading-home__filters");
  filters.setAttribute("role", "group");
  filters.setAttribute("aria-label", "按个人阅读标记筛选");
  filters.append(element("span", "个人阅读标记"));
  const count = element("p", undefined, "reading-home__count");
  count.setAttribute("role", "status");
  const classicLabel = element("label");
  const classic = element("input");
  classic.type = "checkbox";
  classic.onchange = () => render();
  classicLabel.append(classic, " 只看经典");
  const group = element("button");
  group.hidden = true;
  const trash = element("a", "回收站", "paper-trash-link");
  trash.href = "#papers?scope=trash";
  const list = element("ul", undefined, "reading-home__list");
  list.id = "reading-home-list";
  list.setAttribute("aria-label", "论文清单");
  const order = paperSorter(list);
  toolbar.append(filters, classicLabel, count, group, trash, order.controls);
  const message = element("div", undefined, "reading-home__message");
  message.hidden = true;
  const head = element("div", undefined, "catalog-head");
  const summary = element("div");
  const hint = element("p", "这里只显示已有本机全文的论文。仅保存的题录可在", "catalog-tip");
  const library = element("a", "论文库");
  library.href = "#papers?availability=record";
  hint.append(library, "查看。");
  summary.append(heading, hint, progress.root, toolbar);
  const map = element("section");
  map.id = "reading-graph";
  map.setAttribute("aria-label", "我的论文知识图谱");
  map.append(element("div", "正在整理论文关联…", "pg-loading"));
  head.append(summary, map);
  home.append(head, list, message);
  root.replaceChildren(home);
  const graph = mountPaperGraph(map, () => render(true), "reading");
  group.onclick = graph.reset;

  let papers;
  let status = "";
  let version = 0;
  const statusButtons = new Map();

  function selectStatus(value) {
    status = value;
    for (const [key, button] of statusButtons) button.setAttribute("aria-pressed", String(key === value));
    render();
  }

  for (const [value, title] of [["", "全部"], ...Object.entries(readingStates)]) {
    const button = element("button", title);
    button.type = "button";
    button.setAttribute("aria-pressed", String(value === status));
    button.addEventListener("click", () => selectStatus(value));
    statusButtons.set(value, button);
    filters.append(button);
  }
  input.addEventListener("input", () => render());

  function clearFilters() {
    input.value = "";
    classic.checked = false;
    selectStatus("");
  }

  function statusChanged(paper) {
    graph.updateStatus(paper);
    if (status) render();
    else order.statusChanged();
  }

  function render(fromGraph = false) {
    if (!papers) return;
    const query = input.value.trim().toLowerCase();
    const matches = papers.filter(paper => {
      if (classic.checked && !paper.is_classic) return false;
      if (status && paper.status !== status) return false;
      return matchesPaper(paper, query);
    });

    const selected = graph.selected();
    if (fromGraph && selected && !matches.some(p => p.id === selected) && (query || classic.checked || status)) {
      clearFilters();
      return;
    }
    graph.setMatches(matches);
    const visible = matches.filter(p => graph.includes(p.id));
    const name = graph.filterName();
    group.hidden = !name;
    group.textContent = name ? name + " ×" : "";
    count.textContent = `${visible.length} 篇论文`;
    list.replaceChildren(...visible.map(paper => paperCard(paper, graph, statusControl, statusChanged)));
    order.refresh();
    message.hidden = visible.length > 0;
    if (visible.length) return;
    if (papers.length === 0) {
      const catalog = element("a", "去论文库下载全文");
      catalog.href = "#papers";
      message.replaceChildren(element("p", "还没有本机全文。可以导入 PDF，或"), catalog);
      return;
    }
    const reset = element("button", "清除筛选");
    reset.type = "button";
    reset.addEventListener("click", () => {
      graph.reset();
      clearFilters();
      input.focus();
    });
    message.replaceChildren(element("p", "没有符合条件的论文。"), reset);
  }

  async function refresh(params) {
    const current = ++version;
    if (!papers) {
      count.textContent = "正在加载论文…";
      message.hidden = true;
    }
    list.setAttribute("aria-busy", "true");
    const loading = params
      ? graph.load(params.get("focus"), {mode:params.get("groupBy"), expanded:params.get("expand")==="1"})
      : graph.load();
    try {
      const data = await api("/api/library/papers?scope=reading");
      if (current !== version) return;
      papers = data.papers.filter(paper => paper.has_fulltext);
      render(true);
    } catch (error) {
      if (current !== version) return;
      papers = undefined;
      list.replaceChildren();
      order.refresh();
      count.textContent = "";
      const retry = element("button", "重试");
      retry.type = "button";
      retry.addEventListener("click", () => refresh(params));
      message.replaceChildren(element("p", "论文清单暂时无法加载。" + (error.message || "")), retry);
      message.hidden = false;
    } finally {
      if (current === version) list.setAttribute("aria-busy", "false");
    }
    await loading;
  }

  return {refresh, close() { ++version; graph.close(); }};
}
