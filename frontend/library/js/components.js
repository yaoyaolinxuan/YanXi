import {localFetch} from "./local-api.js";
import {element, safeLink} from "/library.js";
import {paperUrl} from "./discovery.js";

const originNames = {
  reading: "阅读摘选", extracted: "论文提取",
};
const selectionKey = "yanxi/component-selection";
const methodFields = {
  problem: "解决的问题", io: "研究材料与产出", formula: "公式", assumption: "假设",
  scope: "适用范围", limits: "局限", transfer: "迁移条件", code_ref: "资料或代码位置",
};

async function request(path, payload) {
  const options = payload === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  };
  const response = await localFetch(path, options);
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(data?.error?.message || "请求失败，请重试。");
  }
  if (!data) throw new Error("服务返回了无效数据，请重试。");
  return data;
}

function metaList(entries) {
  const list = element("dl", undefined, "component-meta");
  for (const [label, value] of entries) {
    if (!value) continue;
    const row = element("div");
    row.append(element("dt", label), element("dd", value));
    list.append(row);
  }
  return list;
}

export function mountComponents(root) {
  root.innerHTML = `
    <h1>组件库</h1>
    <p class="component-guide">精读完成后自动提取方法组件。已有精读可批量补提取，保留已存组件。也可在<a href="#papers">论文库</a>打开原文，手动摘选。</p>
    <section class="component-jobs" hidden>
      <div class="actions"><button type="button" data-batch disabled>批量补提取</button>
        <span class="component-caption" role="status" data-progress></span></div>
      <details><summary>查看逐篇进度</summary><div data-jobs></div></details>
    </section>
    <div class="component-layout">
      <div class="component-catalog">
        <div class="component-filters" role="search" aria-label="筛选组件">
          <label class="field component-query">搜索组件<input type="search" placeholder="组件名、论文名或关键词"></label>
          <label class="field">组件标签<select><option value="">全部标签</option></select></label>
          <label class="field">来源<select data-origin><option value="">全部来源</option></select></label>

        </div>
        <div class="component-count-row">
          <p class="component-caption" data-catalog-status aria-live="polite"></p>
          <button type="button" class="component-jump" hidden></button>
        </div>
        <div class="component-results" data-catalog-results></div>
      </div>
      <aside class="component-composer" aria-labelledby="component-composer-title">
        <h2 id="component-composer-title">组合方案</h2>
        <p data-selection-count class="component-caption" aria-live="polite">从组件卡选择候选组件。</p>
        <ul data-selection class="component-selection" aria-label="所选组件" hidden></ul>
        <form class="component-form">
          <label class="field">研究目标<textarea rows="4" maxlength="1600" required placeholder="例如，比较两项研究的取样方法，设计新的调查方案。"></textarea></label>
          <p class="component-caption">复制研究目标、方法说明和论文出处，便于整理研究方案。</p>
          <button type="submit" class="primary" disabled>复制组合清单</button>
          <p class="component-caption" data-proposal-status role="status"></p>
        </form>
        <div data-proposals aria-label="候选方案"></div>
      </aside>
    </div>
`;

  const find = selector => root.querySelector(selector);
  const query = find("input[type='search']");
  const filter = find("select");
  const origin = find("[data-origin]");
  for (const [value, label] of Object.entries(originNames)) origin.add(new Option(label, value));
  const catalogStatus = find("[data-catalog-status]");
  const results = find("[data-catalog-results]");
  const selectionCount = find("[data-selection-count]");
  const selection = find("[data-selection]");
  const jumpToSelection = find(".component-jump");
  const goal = find("textarea");
  const submit = find("[type='submit']");
  const proposalStatus = find("[data-proposal-status]");
  const proposals = find("[data-proposals]");
  const picked = new Map();
  const checkboxes = new Map();
  let tagLabels;
  let loadingTags;
  let searchNumber = 0;
  let incomingIds = [];
  let restoring = true;
  let activeRequest;

  function clearOutdatedProposal() {
    if (!activeRequest) return;
    const ids = activeRequest.component_ids;
    if (activeRequest.goal === goal.value.trim() && ids.length === picked.size && ids.every(id => picked.has(id))) return;
    activeRequest = null;
    proposals.replaceChildren();
    proposalStatus.textContent = "";
  }

  function selectionEntry(card) {
    const source = originNames[card.provenance || card.origin];
    const page = card.source_refs?.[0]?.page;
    const detail = [card.paper_name, source, page ? "第 " + page + " 页" : ""].filter(Boolean).join(" · ");
    return {name:card.name, detail, procedure:card.procedure, title:card.paper_title, url:card.paper_url};
  }

  jumpToSelection.onclick = () => {
    find(".component-composer").scrollIntoView({block:"start"});
    goal.focus({preventScroll:true});
  };

  function persistSelection() {
    try {
      sessionStorage.setItem(selectionKey, JSON.stringify({ids:[...picked.keys()], goal:goal.value}));
    } catch { /* The current tab can still hold the selection in memory. */ }
  }

  function restoreSelection(cards) {
    try {
      const saved = JSON.parse(sessionStorage.getItem(selectionKey));
      if (typeof saved?.goal === "string" && !goal.value) goal.value = saved.goal;
      if (Array.isArray(saved?.ids)) {
        const byId = new Map(cards.map(card => [card.id, card]));
        for (const id of saved.ids) {
          const card = byId.get(id);
          if (card) picked.set(id, selectionEntry(card));
        }
      }
    } catch { /* A missing session doesn't prevent a new selection. */ }
    restoring = false;
  }

  window.addEventListener("pick-reading-components", event => {
    const cards = event.detail?.cards;
    if (!Array.isArray(cards)) return;
    incomingIds = cards.map(card => card.id);
    for (const card of cards) picked.set(card.id, selectionEntry(card));
    if (!restoring) syncSelection();
  });

  function syncSelection() {
    clearOutdatedProposal();
    selection.hidden = picked.size === 0;
    jumpToSelection.hidden = picked.size === 0;
    jumpToSelection.textContent = `查看已选（${picked.size}）`;
    selectionCount.textContent = picked.size ? `已选 ${picked.size} 个组件` : "从组件卡选择候选组件。";
    selection.replaceChildren();
    for (const [id, {name, detail}] of picked) {
      const row = element("li");
      const remove = element("button", "移除");
      remove.type = "button";
      remove.setAttribute("aria-label", "移除 " + name + " · " + detail);
      remove.onclick = () => {
        picked.delete(id);
        const checkbox = checkboxes.get(id);
        if (checkbox) checkbox.checked = false;
        syncSelection();
        (checkbox || goal).focus();
      };
      const summary = element("div", name);
      summary.append(element("p", detail, "component-caption"));
      row.append(summary, remove);
      selection.append(row);
    }
    submit.disabled = !picked.size;
    if (!restoring) persistSelection();
  }

  function renderCard(card) {
    const article = element("article", undefined, "component-card");
    article.dataset.componentId = card.id;
    const line = element("p", undefined, "component-caption component-origin");
    const provenance = card.provenance || card.origin;
    article.dataset.provenance = provenance;
    const badge = element("span", originNames[provenance] || "来源待核对", "component-source");
    const paper = element("a", card.paper_name || card.paper_title || card.paper_id);
    paper.href = paperUrl(card.paper_id, card.has_fulltext);
    paper.title = card.paper_title || card.paper_id;
    line.append(badge, paper);
    if (card.is_new) line.append(element("span", "新产物（未充分验证）", "component-new"));
    const label = element("label", "选择", "component-check");
    const checkbox = element("input");
    checkbox.type = "checkbox";
    checkbox.checked = picked.has(card.id);
    checkbox.setAttribute("aria-label", "选择 " + card.name);
    checkboxes.set(card.id, checkbox);
    checkbox.onchange = () => {
      if (checkbox.checked) picked.set(card.id, selectionEntry(card));
      else picked.delete(card.id);
      syncSelection();
    };
    label.prepend(checkbox);
    const header = element("div", undefined, "component-card-title");
    header.append(element("h3", card.name), label);
    article.append(line, header);
    if (card.tags.length) {
      const tags = element("ul", undefined, "component-tags");
      tags.setAttribute("aria-label", "组件标签");
      for (const slug of card.tags) tags.append(element("li", tagLabels[slug] || slug));
      article.append(tags);
    }
    if (card.procedure) article.append(element("p", card.procedure, "component-description"));
    const excerpts = card.source_refs.filter(ref => ref.excerpt);
    if (excerpts.length) {
      const evidence = element("details", undefined, "component-evidence");
      evidence.append(element("summary", "核对原文摘录"));
      for (const ref of excerpts) {
        evidence.append(element("blockquote", ref.excerpt));
        const original = safeLink(`查看 PDF 第 ${ref.page} 页 ↗`, ref.source_url);
        if (original) evidence.append(original);
      }
      article.append(evidence);
    }

    const entries = Object.entries(methodFields).map(([field, title]) => [title, card[field]]);
    if (card.canonical && card.canonical !== card.name) entries.unshift(["规范名", card.canonical]);
    if (entries.some(([, value]) => value)) {
      const details = element("details");
      details.append(element("summary", "方法详情"), metaList(entries));
      article.append(details);
    }

    const footer = element("div", undefined, "component-card-links");
    for (const ref of card.source_refs) {
      const title = ref.excerpt ? `定位第 ${ref.page} 页的选文` : `第 ${ref.page} 页 · ${ref.title || ref.block_id}`;
      const link = safeLink(title, ref.reader_url, true);
      if (link) footer.append(link);
    }
    if (!footer.children.length) {
      if (provenance === "seed") footer.append(element("span", "仅关联论文，未标注原文段落", "component-caption"));
      const link = safeLink("论文来源 ↗", card.paper_url);
      if (link) footer.append(link);
    }
    article.append(footer);
    return article;
  }

  async function loadTags() {
    if (tagLabels) return;
    if (!loadingTags) {
      loadingTags = request("/api/library/component-tags").then(labels => {
        for (const [slug, title] of Object.entries(labels)) filter.add(new Option(title, slug));
        tagLabels = labels;
      }).finally(() => { loadingTags = undefined; });
    }
    await loadingTags;
  }

  async function refresh(focusIds = []) {
    const number = ++searchNumber;
    catalogStatus.textContent = "正在读取组件…";
    results.setAttribute("aria-busy", "true");
    const params = new URLSearchParams({q: query.value, tag: filter.value});
    try {
      const [, matches] = await Promise.all([loadTags(), request("/api/library/components?" + params)]);
      if (number !== searchNumber) return;
      if (restoring) {
        const unfiltered = !query.value && !filter.value;
        const all = unfiltered ? matches : await request("/api/library/components");
        if (number !== searchNumber) return;
        restoreSelection(all);
      }
      const cards = matches.filter(card => !origin.value || (card.provenance || card.origin) === origin.value);
      const priority = card => focusIds.includes(card.id) ? 0 : card.provenance === "seed" ? 2 : 1;
      cards.sort((a, b) => priority(a) - priority(b));
      const seeds = cards.filter(card => card.provenance === "seed").length;
      catalogStatus.textContent = cards.length ? `${cards.length} 个组件` + (seeds ? ` · 其中 ${seeds} 个为项目预置示例` : "")
        : "没有符合当前条件的组件。";
      if (!query.value && !filter.value) {
        const available = new Set(matches.map(card => card.id));
        for (const id of picked.keys()) if (!available.has(id)) picked.delete(id);
      }
      checkboxes.clear();
      for (const card of cards) if (picked.has(card.id)) picked.set(card.id, selectionEntry(card));
      results.replaceChildren(...cards.map(renderCard));
      syncSelection();
      if (focusIds.length && !root.hidden) {
        const target = [...results.children].find(node => focusIds.includes(node.dataset.componentId));
        if (target) {
          target.classList.add("component-arrival");
          target.tabIndex = -1;
          target.focus({preventScroll:true});
          target.scrollIntoView({block:"nearest"});
        } else catalogStatus.textContent = "找不到刚才选择的组件，可能已被移除。";
      }
    } catch (error) {
      if (number !== searchNumber) return;
      catalogStatus.textContent = error.message;
      const retry = element("button", "重新加载组件");
      retry.onclick = () => refresh(focusIds);
      results.replaceChildren(retry);
      checkboxes.clear();
    } finally {
      if (number === searchNumber) results.removeAttribute("aria-busy");
    }
  }

  const panel = find(".component-jobs");
  const batch = find("[data-batch]");
  const progress = find("[data-progress]");
  const jobs = find("[data-jobs]");
  const endpoint = "/api/reading/component-jobs";
  let timer, revision = 0, previous;
  async function updateJobs(ids) {
    clearTimeout(timer);
    const version = ++revision;
    batch.disabled = true;
    panel.querySelectorAll("[data-jobs] button").forEach(b => b.disabled = true);
    try {
      if (ids) await request(endpoint, {paper_ids: ids});
      const rows = await request(endpoint);
      if (version !== revision) return;
      panel.hidden = false;
      const pending = rows.filter(r => ["pending", "failed"].includes(r.status));
      const active = rows.filter(r => ["queued", "running"].includes(r.status));
      const done = rows.filter(r => r.status === "done");
      const failed = rows.filter(r => r.status === "failed");
      progress.textContent = rows.length
        ? `AI 精读已生成 ${rows.length} 篇 · 已提取 ${done.length} · 排队或提取中 ${active.length} · 失败 ${failed.length}`
        : "暂无可提取的精读论文";
      batch.textContent = `批量补提取（${pending.length} 篇）`;
      batch.disabled = !pending.length;
      batch.onclick = () => updateJobs(pending.map(r => r.id));
      panel.querySelector("details").hidden = !rows.length;
      jobs.replaceChildren();
      for (const row of rows) {
        const line = element("div", undefined, "component-job");
        const label = {queued:"排队中", running:"提取中", done:"已完成", pending:"待补提取", failed:"失败"}[row.status];
        const title = element("a", row.title);
        title.href = "#source?" + new URLSearchParams({paper:row.id, mode:"reading"});
        line.append(title, element("span", label + (row.status === "done" ? " · 新增 " + row.added + " 个" : "") + " · 共 " + row.count + " 个", "component-caption"));
        if (pending.includes(row)) {
          const retry = element("button", row.status === "failed" ? "重试" : "补提取");
          retry.onclick = () => updateJobs([row.id]);
          line.append(retry);
        }
        if (row.error) line.append(element("small", row.error));
        jobs.append(line);
      }
      const total = rows.reduce((n,r) => n + r.count, 0);
      if (previous !== undefined && previous !== total && location.hash.startsWith("#components")) void refresh();
      previous = total;
      if (active.length) timer = setTimeout(() => {
        if (!root.hidden && location.hash.startsWith("#components")) void updateJobs();
      }, 3000);
    } catch (error) {
      if (version !== revision) return;
      panel.hidden = false;
      progress.textContent = "组件任务状态读取失败，请刷新后重试。";
      batch.textContent = "刷新进度";
      batch.disabled = false;
      batch.onclick = () => updateJobs();
    }
  }

  async function openCatalog() {
    void updateJobs();
    const saved = new URLSearchParams(location.hash.split("?")[1]).get("saved");
    const ids = saved ? [saved] : incomingIds;
    incomingIds = [];
    if (ids.length) {
      query.value = filter.value = origin.value = "";
    }
    syncSelection();
    await refresh(ids);
  }

  find("form.component-form").onsubmit = async event => {
    event.preventDefault();
    const target = goal.value.trim();
    if (!target) {
      proposalStatus.textContent = "请输入研究目标。";
      goal.focus();
      return;
    }
    if (!picked.size) return;
    const payload = {goal:target, component_ids:[...picked.keys()]};
    activeRequest = payload;
    const lines = [...picked.values()].map(({name, detail, procedure, title, url}, i) =>
      [(i+1)+". "+name, procedure, detail, title, url].filter(Boolean).join("\n"));
    const content = ["研究目标 · "+target, ...lines].join("\n\n");
    proposals.replaceChildren();
    try {
      await navigator.clipboard.writeText(content);
      if (activeRequest === payload) proposalStatus.textContent = "已复制研究目标、组件和出处。";
    } catch {
      if (activeRequest !== payload) return;
      const copy = element("textarea");
      copy.readOnly = true;
      copy.value = content;
      copy.setAttribute("aria-label", "组合清单");
      proposals.replaceChildren(copy);
      copy.select();
      proposalStatus.textContent = "请复制选中的组合清单。";
    }
  };
  goal.addEventListener("input", () => {
    clearOutdatedProposal();
    if (!restoring) persistSelection();
  });
  query.addEventListener("input", () => refresh());
  filter.addEventListener("change", () => refresh());
  origin.addEventListener("change", () => refresh());
  return openCatalog;
}
