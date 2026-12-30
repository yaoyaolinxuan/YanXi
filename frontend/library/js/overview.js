import {aiProgressLabel} from "/reading/research.js";
import {paperUrl} from "./discovery.js";
import {api, element} from "./library.js";
import {mountPaperGraph} from "./paper-graph.js";

const stores = {
  papers:["论文库", "#papers?scope=all&q=", "还没有论文。可以检索 arXiv 或批量导入 PDF。"],
  experiments:["实验台", "#experiments", "还没有实验记录。可在实验台导入研究数据。"],
  drafts:["写作台", "#write", "还没有草稿。可在写作台新建论文。"],
  frontier:["科研前沿", "#frontier", "更新科研前沿后，这里会显示本期推荐。"],
};
function link(name, url, cls) {
  const a = element("a", name, cls);
  a.href = url;
  return a;
}

function dateLabel(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ?
    date.toLocaleDateString("zh-CN", {month:"short", day:"numeric"}) : "";
}

function itemHref(key, item) {
  const id = encodeURIComponent(item.id);
  switch (key) {
    case "papers": return paperUrl(item.id, item.has_fulltext);
    case "drafts": return "#write?draft=" + id;
    case "experiments": return "#experiments?id=" + id;
    case "frontier": return "#frontier?paper=" + id;
    default: return "#frontier";
  }
}

function recent(container, key, items, states) {
  const [name, url, hint] = stores[key];
  const list = element("div", undefined, "ov-list");
  if (!items.length) list.append(element("p", hint, "ov-placeholder"));
  for (const item of items) {
    const title = item.title?.trim() || (key === "drafts" ? "未命名论文" : "未命名条目");
    const row = link(undefined, itemHref(key, item));
    row.title = title;
    row.append(element("span", title));
    let fields;
    if (key === "drafts") fields = [item.venue, item.word_count + " 字", dateLabel(item.updated_at)];
    if (key === "experiments") fields = ["第 " + item.version + " 版", dateLabel(item.updated_at)];
    if (key === "papers") fields = [
      "个人标记「" + states[item.status] + "」",
      item.has_fulltext ? aiProgressLabel(item.reading_stages, item.reading_running, item.reading_failed) : "仅题录",
      item.has_fulltext ? "阅读原文" : "查看题录", item.venue, item.year,
    ];
    if (key === "frontier") fields = [item.venue || item.source_name, item.year];
    row.append(element("small", fields.filter(Boolean).join(" · ")));
    list.append(row);
  }
  container.replaceChildren(list, link("进入" + name + " →", url, "ov-more"));
}

export function mountOverview(root, states) {
  const find = selector => root.querySelector(selector);
  const graphRoot = find("#overview-graph");
  const tabs = find(".ov-tabs");
  const refreshButton = find("#overview-refresh");
  const notice = find("#overview-error");
  const search = find("#overview-search");
  let data, request, timer;
  let feed = "papers";
  // Reuse the same graph, grouping, search and expanded view as the paper catalogue.
  const graph = mountPaperGraph(graphRoot, () => {}, "mine");

  function render() {
    for (const node of root.querySelectorAll("[data-count]")) {
      node.textContent = node.dataset.count === "desk"
        ? data.counts.to_read + data.counts.skimmed + data.counts.deep_read
        : data.counts[node.dataset.count];
    }
    const jobs = data.counts.active_jobs;
    const ai = data.counts.ai_running;
    find("#ov-jobs").textContent = [jobs && jobs + " 项后台任务", ai && ai + " 篇 AI 处理中"].filter(Boolean).join(" · ");
    const latest = dateLabel(data.frontier_updated_at);
    find("#ov-frontier-time").textContent = latest ? latest + " 更新" : "浏览科研前沿";
    recent(find("#ov-recent"), feed, data[feed], states);
  }

  function cancelRefresh() {
    clearTimeout(timer);
    request?.abort();
    request = null;
    refreshButton.removeAttribute("aria-busy");
  }

  function close() {
    cancelRefresh();
    graph.close();
  }

  async function refresh({reloadGraph = true} = {}) {
    cancelRefresh();
    if (root.hidden || document.hidden) return;
    if (reloadGraph && !graphRoot.querySelector("dialog[open]")) graph.load();
    const now = new Date();
    find("time").textContent = now.toLocaleDateString("zh-CN", {year:"numeric",month:"long",day:"numeric"}) + " · " + now.toLocaleDateString("zh-CN", {weekday:"long"});
    const controller = new AbortController();
    request = controller;
    refreshButton.setAttribute("aria-busy","true");
    try {
      const result = await api("/api/library/overview", undefined, controller.signal);
      if (request !== controller) return;
      data = result;
      notice.hidden = true;
      render();
      if (data.counts.active_jobs || data.counts.ai_running) timer = setTimeout(() => refresh({reloadGraph:false}), 5000);
    } catch (error) {
      if (request !== controller) return;
      notice.textContent = (data ? "更新失败，仍显示上次的结果。" : "总览暂时无法加载。") + error.message;
      notice.hidden = false;
    } finally {
      if (request === controller) {
        request = null;
        refreshButton.removeAttribute("aria-busy");
      }
    }
  }
  search.onsubmit = event => {
    event.preventDefault();
    location.hash = "#papers?" + new URLSearchParams({scope:"all",q:search.querySelector("input").value.trim()});
  };
  tabs.onclick = event => {
    const button = event.target.closest("[data-feed]");
    if (!button) return;
    feed = button.dataset.feed;
    for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab === button));
    if (data) recent(find("#ov-recent"), feed, data[feed], states);
  };
  refreshButton.onclick = () => refresh();
  // A user can leave the editor while its final autosave is still in flight.
  window.addEventListener("draft-saved", () => refresh({reloadGraph:false}));
  document.addEventListener("visibilitychange", () => refresh());
  return {refresh, close, updateStatus:graph.updateStatus};
}
