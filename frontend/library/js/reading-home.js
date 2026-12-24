import {api, element} from "./library.js";
import {researchBar, researchPanel, researchTitle} from "/reading/research.js";
import {bibliographyButton} from "./bibliography.js";
import {mountPaperGraph} from "./paper-graph.js";
import {pdfImportButton, taskProgress} from "./paper-import.js";

const statusNames = {
  to_read: "待读",
  skimmed: "已略读",
  deep_read: "已精读",
  reread: "值得再读",
};

function paperCard(paper, graph, statusControl, onChange) {
  const hasFulltext = paper.has_fulltext === true;
  const item = element("li");
  const link = element("a", undefined, "reading-home__card");
  const route = new URLSearchParams({paper: paper.id, mode: "original"});
  link.href = "#source?" + route;

  const metadata = element("div", undefined, "reading-home__paper-meta");
  const availability = element("span", hasFulltext ? "本机全文" : "题录", "reading-home__availability");
  if (hasFulltext) availability.classList.add("reading-home__availability--fulltext");
  metadata.append(element("span", [paper.venue || paper.year, paper.is_classic ? "经典" : ""].filter(Boolean).join(" · ")), availability);

  const body = element("div", undefined, "reading-home__paper-body");
  const name = researchTitle(paper);
  body.append(element("h2", name));
  if (paper.title !== name) body.append(element("p", paper.title));

  const action = element("div", undefined, "reading-home__paper-action");
  const label = element("span", hasFulltext ? "阅读全文" : "获取全文", "reading-home__open");
  const arrow = element("span", "→", "reading-home__arrow");
  arrow.setAttribute("aria-hidden", "true");
  label.append(arrow);
  link.append(metadata, body, label);
  action.append(bibliographyButton(paper.id), statusControl(paper, () => onChange(paper)));
  item.append(link, researchPanel(paper, {kind:"home"}), action);
  item.classList.toggle("graph-choice", paper.id === graph.selected());
  item.onpointerenter = event => { if (event.pointerType !== "touch") graph.highlight(paper.id); };
  item.onpointerleave = () => graph.highlight(null);
  return item;
}

export function mountReadingHome(root, navigationVersion, statusControl) {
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
  let uploadVersion;
  const upload = pdfImportButton({
    label: "导入 PDF",
    start() {
      uploadVersion = navigationVersion();
      return progress.update;
    },
    done(result) {
      progress.hide();
      if (uploadVersion === navigationVersion() && !root.closest("[hidden]")) {
        location.hash = "#source?" + new URLSearchParams({paper: result.paper_id, mode: "original"});
      } else if (!root.closest("[hidden]")) refresh();
    },
    failed: progress.error,
  });
  actions.append(search, upload);
  heading.append(element("h1", "我的论文"), actions);

  const toolbar = element("div", undefined, "reading-home__toolbar");
  const filters = element("div", undefined, "reading-home__filters");
  filters.setAttribute("role", "group");
  filters.setAttribute("aria-label", "按阅读状态筛选");
  const count = element("p", undefined, "reading-home__count");
  count.setAttribute("role", "status");
  const classicLabel = element("label");
  const classic = element("input");
  classic.type = "checkbox";
  classic.onchange = () => render();
  classicLabel.append(classic, " 只看经典");
  const group = element("button");
  group.hidden = true;
  toolbar.append(filters, classicLabel, count, group, researchBar());

  const list = element("ul", undefined, "reading-home__list");
  list.setAttribute("aria-label", "论文清单");
  const message = element("div", undefined, "reading-home__message");
  message.hidden = true;
  const head = element("div", undefined, "catalog-head");
  const summary = element("div");
  summary.append(heading, progress.root, toolbar);
  const map = element("section");
  map.id = "reading-graph";
  map.setAttribute("aria-label", "我的论文知识图谱");
  map.append(element("div", "正在整理论文关联…", "pg-loading"));
  head.append(summary, map);
  home.append(head, list, message);
  root.replaceChildren(home);
  const graph = mountPaperGraph(map, () => render(true), "mine");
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

  for (const [value, title] of [["", "全部"], ...Object.entries(statusNames)]) {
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
  }

  function render(fromGraph = false) {
    if (!papers) return;
    const query = input.value.trim().toLowerCase();
    const matches = papers.filter(paper => {
      if (classic.checked && !paper.is_classic) return false;
      if (status && paper.status !== status) return false;
      return !query || [paper.id, paper.short_name, paper.title, paper.venue, paper.doi,
        paper.arxiv_id && "arxiv:" + paper.arxiv_id].some(
        field => typeof field === "string" && field.toLowerCase().includes(query),
      );
    });

    const selected = graph.selected();
    if (fromGraph && selected && !matches.some(p => p.id === selected) && (query || classic.checked || status)) {
      clearFilters();
      return;
    }
    graph.setMatches(matches);
    const visible = matches.filter(p => graph.includes(p.id));
    if (selected) visible.sort((a,b) => Number(b.id === selected) - Number(a.id === selected));
    const name = graph.filterName();
    group.hidden = !name;
    group.textContent = name ? name + " ×" : "";
    count.textContent = `${visible.length} 篇论文`;
    list.replaceChildren(...visible.map(paper => paperCard(paper, graph, statusControl, statusChanged)));
    message.hidden = visible.length > 0;
    if (visible.length) return;
    if (papers.length === 0) {
      const discover = element("a", "前往科研前沿");
      discover.href = "#frontier";
      message.replaceChildren(element("p", "导入第一篇 PDF，或从科研前沿选择感兴趣的论文。"), discover);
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

  async function refresh(params = new URLSearchParams()) {
    const current = ++version;
    if (!papers) {
      count.textContent = "正在加载论文…";
      message.hidden = true;
    }
    list.setAttribute("aria-busy", "true");
    const loading = graph.load(params.get("focus"), {mode:params.get("groupBy"), expanded:params.get("expand")==="1"});
    try {
      const data = await api("/api/library/papers?scope=mine");
      if (current !== version) return;
      papers = [...data.papers].sort((first, second) =>
        Number(second.has_fulltext === true) - Number(first.has_fulltext === true),
      );
      render(true);
    } catch (error) {
      if (current !== version) return;
      papers = undefined;
      list.replaceChildren();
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
