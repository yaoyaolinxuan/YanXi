import {getEvidence, meaningful} from "./research-data.js";
import {getInsight} from "./research-topics.js";

const storageKey = "yanxi.research.v1";
const renders = new WeakMap();
const rankings = new WeakMap();

function readDensity() {
  try { return JSON.parse(localStorage.getItem(storageKey))?.detailed === true; }
  catch { return false; }
}
let detailed = readDensity();

function refresh() {
  document.querySelectorAll(".research-bar, .research-panel").forEach(node => renders.get(node)?.());
}
function setDensity(value) {
  if (value === detailed) return;
  detailed = value;
  try { localStorage.setItem(storageKey, JSON.stringify({detailed})); } catch {}
  refresh();
}
window.addEventListener("storage", e => {
  if (e.key === storageKey || e.key === null) {
    detailed = readDensity();
    refresh();
  }
});

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}
function button(label, action, cls) {
  const b = el("button", cls, label);
  b.type = "button";
  b.onclick = action;
  return b;
}
function link(label, href, cls) {
  const a = el("a", cls, label);
  a.href = href;
  if (href.startsWith("/#")) a.target = "_top";
  return a;
}
function citation(paper, entry, label) {
  const href = document.querySelector("#paper-list")
    ? "?paper=" + encodeURIComponent(paper.id) + "#" + entry.blockId
    : "/#source?" + new URLSearchParams({mode:"reading", paper:paper.id, block:entry.blockId});
  return link(label + " · 第 " + entry.page + " 页", href, "research-original");
}
function modal(title, subtitle) {
  const dialog = el("dialog", "research-dialog");
  dialog.setAttribute("aria-label", title);
  const head = el("div", "research-head");
  const close = button("×", () => dialog.close(), "research-close");
  close.setAttribute("aria-label", "关闭");
  head.append(el("h2", "", title), close);
  dialog.append(head, el("p", "research-sub", subtitle));
  dialog.onclick = event => {
    if (event.target.closest("a")) dialog.close();
    else if (event.target === dialog) {
      const r = dialog.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close();
    }
  };
  dialog.onclose = () => dialog.remove();
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

export function researchBar() {
  const bar = el("div", "research-bar");
  bar.setAttribute("role", "group");
  bar.setAttribute("aria-label", "卡片显示");
  const compact = button("精简", () => setDensity(false));
  const full = button("详细", () => setDensity(true));
  bar.append(compact, full);
  const render = () => {
    compact.setAttribute("aria-pressed", String(!detailed));
    full.setAttribute("aria-pressed", String(detailed));
  };
  renders.set(bar, render);
  render();
  return bar;
}

// Keep independently opened workbench tabs up to date without reloading a PDF or a draft.
export const readingChanges = typeof BroadcastChannel === "function" ? new BroadcastChannel("yanxi-reading-changes") : null;
export const readingStates = {to_read:"待读", skimmed:"已略读", deep_read:"已精读", reread:"值得再读"};
// AI output reflects the current PDF. A reader's personal mark never enters this calculation.
export const aiProgressLabels = {
  pending: "AI 未处理", running: "AI 处理中", summary: "AI 已有摘要", translate: "AI 正文已翻译",
  both: "AI 已有摘要和译文", full: "AI 精读已生成", failed: "AI 处理失败",
};
export function aiProgress(stages, running = false, failed = false) {
  if (running) return "running";
  if (stages?.full) return "full";
  if (stages?.summary && stages.translate) return "both";
  if (stages?.summary) return "summary";
  if (stages?.translate) return "translate";
  return failed ? "failed" : "pending";
}
export function aiProgressLabel(stages, running = false, failed = false) {
  return aiProgressLabels[aiProgress(stages, running, failed)];
}

const stateRank = new Map(Object.keys(readingStates).map((status, i) => [status, i]));
const rank = card => stateRank.get(card.paper.status) ?? stateRank.size;
// An explicitly cleared bibliography year overrides the imported year.
const publicationYear = paper => paper.publication_year === undefined ? paper.year : paper.publication_year;

export function publicationLabel(paper) {
  const venue = paper.publication_venue ?? paper.venue ?? "";
  const year = publicationYear(paper);
  return [venue.replace(/\s+\d{4}$/, ""), year].filter(Boolean).join(" ");
}

// One entry per paper, shared by the reader and catalog on this origin.
// Only explicit visits and saves count. Prefetching evidence must never touch this.
const activityPrefix = "yanxi.paperActivity.v1.";
const unsavedActivity = new Map();
const activityDate = new Intl.DateTimeFormat("zh-CN", {
  year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23",
});

export function recordPaperActivity(id, action) {
  if (!id) return;
  const item = {at:Date.now(), action};
  try {
    localStorage.setItem(activityPrefix + id, JSON.stringify(item));
    unsavedActivity.delete(id);
  } catch { unsavedActivity.set(id, item); }
  window.dispatchEvent(new Event("paper-activity"));
}

function lastActivity(id) {
  if (unsavedActivity.has(id)) return unsavedActivity.get(id);
  try {
    const item = JSON.parse(localStorage.getItem(activityPrefix + id));
    if (Number.isSafeInteger(item?.at) && item.at > 0 && Number.isFinite(new Date(item.at).getTime()) &&
        typeof item.action === "string") return item;
  } catch {}
}

function updateActivity(entry) {
  const item = lastActivity(entry.card.paper.id);
  entry.at = item?.at || 0;
  if (!item) {
    entry.stamp?.remove();
    entry.stamp = null;
    return;
  }
  if (!entry.stamp) {
    entry.stamp = el("time", "paper-activity");
    (entry.row.querySelector(".paper-meta") || entry.row).prepend(entry.stamp);
  }
  const date = new Date(item.at);
  entry.stamp.dateTime = date.toISOString();
  entry.stamp.title = date.toLocaleString("zh-CN", {hour12:false});
  entry.stamp.textContent = activityDate.format(item.at) + " " + item.action;
}

// Move existing rows so a sort never restarts a download or drops a status message.
export function paperSorter(list) {
  const key = "yanxi.paperSort." + list.id;
  const controls = el("div", "paper-list-tools");
  const select = el("select", "paper-sort");
  select.setAttribute("aria-label", "论文排序");
  const empty = el("span", "paper-activity-hint", "暂无操作记录，打开论文后会排在最前。");
  empty.hidden = true;
  controls.append(select, researchBar(), empty);
  const modes = {
    recent: ["按操作时间", "最近阅读或修改的论文优先，记录保存在当前浏览器"],
    time: ["按发表时间", "按发表年份从新到旧，年份未知的排在最后"],
    relevance: ["按相关程度", "按研究设置的关键词匹配排序，未设关键词时按研究依据的完整程度排序"],
    status: ["按个人阅读标记", Object.values(readingStates).join(" → ") + " → 未标记"],
  };
  for (const [value, [label, hint]] of Object.entries(modes)) {
    const option = new Option(label, value);
    option.title = hint;
    select.append(option);
  }
  select.value = "recent";
  try {
    const saved = localStorage.getItem(key);
    if (Object.hasOwn(modes, saved)) select.value = saved;
  } catch {}
  let entries = [];
  function reorder() {
    const mode = select.value;
    select.title = modes[mode][1];
    list.dataset.order = mode;
    if (mode === "recent") entries.forEach(updateActivity);
    empty.hidden = mode !== "recent" || !entries.length || entries.some(entry => entry.at);
    const sorted = entries.slice().sort((a, b) => {
      if (mode === "recent") return b.at - a.at || b.year - a.year;
      if (a.pinned !== b.pinned) return b.pinned - a.pinned;
      if (mode === "status") return rank(a.card) - rank(b.card) || b.year - a.year;
      if (mode === "relevance") {
        return b.card.relevance - a.card.relevance || b.card.total - a.card.total || b.year - a.year;
      }
      return b.year - a.year;
    });
    sorted.forEach(({row}, i) => {
      if (list.children[i] !== row) list.insertBefore(row, list.children[i]);
    });
  }
  select.onchange = () => {
    try { localStorage.setItem(key, select.value); } catch {}
    reorder();
  };
  function activityChanged() {
    if (select.value === "recent") reorder();
  }
  window.addEventListener("paper-activity", activityChanged);
  window.addEventListener("storage", event => {
    if (!event.key || event.key.startsWith(activityPrefix)) activityChanged();
  });
  function refresh() {
    const current = [];
    for (const row of list.children) {
      const card = rankings.get(row.querySelector(".research-panel"));
      if (!card) continue;
      const year = publicationYear(card.paper) ?? 0;
      current.push({row, card, year, pinned:row.classList.contains("graph-choice")});
    }
    entries = current;
    reorder();
    // Evidence arrives asynchronously. Reconcile ties once, only for this result set.
    Promise.allSettled(current.map(entry => entry.card.ready)).then(() => {
      if (entries === current && select.value === "relevance") reorder();
    });
  }
  return {controls, refresh, statusChanged() { if (select.value === "status") reorder(); }};
}

export function researchTitle(paper) {
  return paper.title || paper.short_name || paper.id;
}

export function currentInsight(paper, evidence) {
  return getInsight(paper, evidence);
}

// Relevance is a reading priority, never a claim about scientific quality.
// Missing evidence earns no credit. Nothing here uses popularity or read status.
export function assess(insight, data = {}) {
  const components = data.components || [];
  const reusable = components.find(c => [c.io, c.formula, c.procedure, c.description].some(meaningful));
  const anchors = data.highlights || [];
  const guided = ["论文摘要", "摘要导读"].includes(insight.source);
  const row = (label, max, [points, reason]) => [label, points, max, reason];
  const topicScore = insight.hasKeywords
    ? [insight.relevance, insight.why]
    : meaningful(data.problem) ? [30, "研究问题有对应的原文块。"]
    : guided ? [20, "已有摘要，可据此初步了解研究问题。"]
    : meaningful(insight.method) ? [10, "仅有选读提示，需阅读原文确认问题。"]
    : [0, "尚无可核对的研究问题或摘要。"];
  const methodScore = meaningful(data.method) ? [25, "研究方法或论证路径可回到原文。"]
    : reusable ? [20, "组件「" + reusable.name + "」已记录研究步骤或内容。"]
    : components.length ? [10, "有组件名称，仍需核对具体方法。"]
    : [0, "尚无方法摘录。"];
  const evidenceScore = anchors.length ? [25, "有 " + anchors.length + " 处原文定位，首处在第 " + anchors[0].page + " 页。"]
    : data.hasBlocks ? [15, "已分段的原文可查，尚未关联摘要或组件。"]
    : guided ? [10, "有摘要，待核对全文。"]
    : [0, "暂无原文定位。"];
  const rows = [
    row(insight.hasKeywords ? "主题匹配" : "研究问题", 30, topicScore),
    row("方法与论证", 25, methodScore),
    row("原文依据", 25, evidenceScore),
    row("研究发现", 20, meaningful(data.findings) ? [20, "研究发现有对应的原文块。"] : [0, "尚无附出处的研究发现。"]),
  ];
  const total = rows.reduce((sum, row) => sum + row[1], 0);
  const level = !guided && !data.hasBlocks && !components.length && !insight.hasKeywords ? "依据不足"
    : total >= 80 ? "有帮助" : total >= 60 ? "值得参考" : total >= 40 ? "可借鉴" : "待补资料";
  return {rows, total, level};
}

function scoreDetails(paper, score, source) {
  const dialog = modal("选读参考评分", [paper.short_name || paper.title, window.YanXiProfile?.name, source].filter(Boolean).join(" · "));
  const table = el("table");
  const head = table.createTHead().insertRow();
  for (const name of ["评分项", "得分", "依据"]) head.append(el("th", "", name));
  const body = table.createTBody();
  for (const [name, value, max, why] of score.rows) {
    const row = body.insertRow();
    row.append(el("th", "", name), el("td", "", value + " / " + max), el("td", "", why));
  }
  table.createTFoot().insertRow().append(el("th", "", "合计"), el("td", "", score.total + " / 100"), el("td", "", score.level));
  dialog.append(table,
    el("p", "research-note", "80–100 有帮助　60–79 值得参考　40–59 可借鉴　0–39 待补资料"),
    el("p", "research-note", "未设关键词时按研究问题、方法、出处和发现的可查程度评分。设置关键词后，首项改为主题匹配。总分只帮助安排阅读顺序，不评价论文本身的质量。"));
}
function addFact(parent, label, text) {
  if (!text) return;
  const p = el("p", "research-fact");
  p.append(el("b", "", label), document.createTextNode(text));
  parent.append(p);
}
function describe(paper, c, insight, source) {
  const dialog = modal(c.name, (paper.short_name || paper.title) + " · " + source);
  addFact(dialog, c.keyword ? "选读依据" : "方法", c.keyword ? insight.why : c.description || insight.method || "此方法来自" + insight.source + "，具体实现需核对原文。");
  if (c.inputs && c.outputs) addFact(dialog, "输入 → 输出", c.inputs + " → " + c.outputs);
  else addFact(dialog, "输入输出", c.io);
  if (c.procedure !== c.description) addFact(dialog, "步骤", c.procedure);
  addFact(dialog, "公式", c.formula);
  addFact(dialog, "适用范围", c.scope);
  addFact(dialog, "假设", c.assumption);
  addFact(dialog, "局限", c.limits);
  addFact(dialog, "启发：", insight.idea);
  const nav = el("div", "research-links");
  if (c.blockId) nav.append(citation(paper, c, "查看原文"));
  else if (/^https?:\/\//i.test(paper.source_url || "")) {
    const a = link("论文原文 ↗", paper.source_url);
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    nav.append(a);
  }
  if (c.componentId) {
    nav.append(link("打开组件库", "/#components?" + new URLSearchParams({saved:c.componentId})));
  } else if (paper.has_fulltext && c.blockId) {
    nav.append(link("提取方法组件", "/#source?" + new URLSearchParams({mode:"original", paper:paper.id, tool:"methods"})));
  }
  dialog.append(nav);
}

export function researchPanel(paper, {kind, hero = false} = {}) {
  const panel = el("div", "research-panel");
  panel.dataset.kind = kind;
  const ranking = {paper};
  rankings.set(panel, ranking);
  let data;
  const render = () => {
    panel.dataset.density = detailed ? "detailed" : "compact";
    const insight = currentInsight(paper, data);
    const verified = data?.components.length > 0;
    const methods = verified ? data.components : insight.matches.slice(0, 3).map(name => ({name, keyword:true}));
    const source = data?.hasBlocks || verified ? data.source : insight.source;
    const score = assess(insight, data);
    ranking.total = score.total;
    ranking.relevance = score.rows[0][1];
    const rating = button("", () => scoreDetails(paper, score, source), "research-rating");
    rating.dataset.band = Math.floor(score.total / 20);
    rating.setAttribute("aria-haspopup", "dialog");
    rating.title = "查看自动评分表";
    rating.setAttribute("aria-label", "查看评分表，" + score.total + " 分，" + score.level);
    rating.append(el("span", "research-relevance", score.rows[0][0] + " " + ranking.relevance + "/30"),
                  el("strong", "", String(score.total)), el("span", "", score.level), el("span", "", "⌄"));
    const core = el("div", "research-core");
    const top = el("div", "research-methods");
    top.append(el("span", "research-label", methods.length ? (verified ? "关键组件" : "关注词") : source));
    for (const c of methods) {
      const chip = button(c.name, () => describe(paper, c, insight, source), "research-chip");
      chip.setAttribute("aria-haspopup", "dialog");
      chip.title = c.description || insight.method;
      top.append(chip);
    }
    const method = data?.summary && data.summary !== paper.title ? data.summary : insight.method || "";
    const idea = el("p", "research-idea");
    idea.append(el("b", "", "启发："), document.createTextNode(insight.idea));
    if ((!hero || !paper.contribution) && method && !methods.some(c => c.name === method)) {
      core.append(el("p", "research-method", method));
    }
    if (hero) {
      addFact(core, "结果与局限", paper.impact_note);
      addFact(core, "研究关联", insight.why);
    }
    core.append(idea);
    panel.replaceChildren(rating, top, core);
    if (detailed) {
      const more = el("div", "research-detail");
      if (!hero) addFact(more, "匹配依据", insight.why);
      else addFact(more, "选读理由", paper.reason);
      addFact(more, "研究发现", data?.findings);
      if (!hero) addFact(more, "投入与约束", data?.limitation || paper.impact_note);
      if (paper.is_public && paper.reason && !method.startsWith(paper.reason.trim())) {
        addFact(more, "推荐理由", paper.reason);
      }
      const refs = el("div", "research-links");
      refs.append(el("span", "research-label", source));
      for (const h of data?.highlights || []) refs.append(citation(paper, h, h.label));
      more.append(refs);
      panel.append(more);
    }
  };
  renders.set(panel, render);
  render();
  if (kind !== "frontier" && !paper.is_public) {
    ranking.ready = getEvidence(paper).then(evidence => {
      data = evidence;
      render();
    });
  }
  return panel;
}
