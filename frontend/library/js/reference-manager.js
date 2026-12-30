import {button, el, request} from "./reader.js";
import {matchesPaper, paperUrl} from "./discovery.js";
import {joinReading, waitForTask} from "./paper-import.js";

const post = (route, data = {}) => request("/api/library/references/" + route, data);
const library = async () => (await request("/api/library/papers?scope=mine")).papers;
const $ = id => document.getElementById(id);

function download(name, text, type) {
  const link = el("a");
  link.download = name;
  link.href = URL.createObjectURL(new Blob([text], {type:type + ";charset=utf-8"}));
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

function report(node, text, error = false) {
  node.textContent = text;
  node.dataset.error = String(error);
}

function linkTo(label, href) {
  const link = el("a", null, label);
  link.href = href;
  if (href.startsWith("#")) link.onclick = () => $("references-dialog").close();
  return link;
}

// Keep the raw file in this tab. Send only one page at a time to the local parser.
async function readPages(file) {
  if (file.size > 25 * 1024 * 1024) throw Error("文件超过 25 MiB，请分批从 Zotero 导出。");
  let data;
  try { data = JSON.parse(await file.text()); }
  catch { throw Error("无法读取文件，请选择 UTF-8 编码的 CSL JSON 或 Zotero JSON。"); }
  const rows = Array.isArray(data) ? data : data?.items;
  if (!Array.isArray(rows) || !rows.length) throw Error("文件中没有题录列表，请检查导出格式。");
  const pages = [], encoder = new TextEncoder();
  let batch = [], size = 0, skipped = 0;
  for (const row of rows) {
    if (!row || typeof row !== "object" || Array.isArray(row)) { skipped++; continue; }
    const length = encoder.encode(JSON.stringify(row)).length + 1;
    if (length > 380000) { skipped++; continue; }
    if (batch.length === 30 || size + length > 380000) {
      pages.push(batch);
      batch = []; size = 0;
    }
    batch.push(row);
    size += length;
  }
  if (batch.length) pages.push(batch);
  if (!pages.length) throw Error("文件里没有可读取的题录。请移除过大的笔记或附件信息后重试。");
  return {name:file.name, pages, skipped};
}

function mountZotero(changed) {
  const box = $("zotero-import"), notice = $("zotero-notice"), results = $("zotero-results");
  const collection = $("zotero-collection"), selectAll = $("zotero-all"), save = $("zotero-save");
  const prev = $("zotero-prev"), next = $("zotero-next"), file = $("zotero-file");
  const selected = new Set();
  let items = [], source, page;

  async function run(message, operation) {
    if (box.disabled) return;
    box.disabled = true;
    report(notice, message);
    try { await operation(); }
    catch (error) { report(notice, error.message, true); }
    finally { box.disabled = false; }
  }

  function eligible(item) {
    return !item.ambiguous && !item.personal_id && !item.in_trash && !!item.title;
  }

  function counts() {
    const total = items.filter(eligible).length;
    selectAll.disabled = !total;
    selectAll.checked = total > 0 && selected.size === total;
    selectAll.indeterminate = selected.size > 0 && selected.size < total;
    save.disabled = !selected.size;
    save.textContent = selected.size ? "保存所选题录（" + selected.size + "）" : "保存所选题录";
  }

  async function savePapers(rows, restore = false) {
    const totals = {created:0, existing:0, restored:0, failed:0};
    const fulltext = [];
    for (const [index, item] of rows.entries()) {
      report(notice, "正在" + (restore ? "恢复" : "保存") + "第 " + (index + 1) + " / " + rows.length + " 篇…");
      try {
        const paper = await post("save", restore ? {token:item.token, restore:true} : {token:item.token});
        totals[paper.save_status]++;
        Object.assign(item, {personal_id:paper.id, in_trash:false, has_fulltext:paper.has_fulltext, status:paper.status,
          message:{created:"题录已保存到论文库，标为未读。", existing:"已在论文库中，无需重复保存。", restored:"已恢复原记录。"}[paper.save_status]});
        if (paper.has_fulltext) fulltext.push(paper.id);
        selected.delete(item);
      } catch (error) {
        totals.failed++;
        if (error.code === "in_trash") { item.in_trash = true; selected.delete(item); }
        item.message = error.message;
      }
    }
    render();
    if (rows.length > totals.failed) changed(fulltext);
    const summary = [["新增", totals.created], ["已入库", totals.existing], ["已恢复", totals.restored],
      ["未保存", totals.failed]].filter(([, n]) => n).map(([name, n]) => name + " " + n + " 篇").join(" · ");
    report(notice, summary + (totals.failed ? "，请查看条目提示。" : "。"), totals.failed > 0);
  }

  async function importPdf(item, key, destination) {
    try {
      const task = await post("zotero-pdf", {token:item.token, attachment:key, destination});
      const result = await waitForTask(task, text => report(notice, text));
      if (result?.paper_id !== item.personal_id) throw Error("请在论文库核对导入结果。");
      item.has_fulltext = true;
      item.status = result.status;
      item.message = item.status === "unread" ? "已保存全文到论文库。" : "已保存全文，可在阅读工作台查看。";
      changed([item.personal_id]);
    } catch (error) {
      if (error.code === "in_trash") item.in_trash = true;
      if (error.code === "has_fulltext") item.has_fulltext = true;
      item.message = error.message;
    }
    render();
    report(notice, item.message, !item.has_fulltext);
  }

  function card(item) {
    const row = el("article"), body = el("div"), check = el("input");
    row.dataset.record = item.id;
    check.type = "checkbox";
    check.checked = selected.has(item);
    check.disabled = !eligible(item);
    check.setAttribute("aria-label", "选择 " + item.title);
    check.onchange = () => { check.checked ? selected.add(item) : selected.delete(item); counts(); };
    const meta = [item.year, item.venue, item.doi && "DOI " + item.doi].filter(Boolean);
    body.append(el("h3", null, item.title), el("p", "ref-meta", meta.join(" · ")));
    if (item.authors?.length) body.append(el("p", "ref-meta", item.authors.join(", ")));
    if (item.abstract) {
      const details = el("details");
      details.append(el("summary", null, "摘要"), el("p", null, item.abstract));
      body.append(details);
    }
    const actions = el("div", "ref-line ref-record-actions");
    if (item.ambiguous) {
      actions.append(el("span", null, "多个题录匹配，请在论文库核对。"));
    } else if (item.in_trash) {
      const restore = button("从回收站恢复");
      restore.dataset.restore = "";
      restore.onclick = () => run("正在恢复…", () => savePapers([item], true));
      actions.append(restore);
    } else if (item.personal_id) {
      actions.append(linkTo("查看题录", paperUrl(item.personal_id, false)));
      const unread = item.status === "unread";
      if (item.has_fulltext) actions.append(linkTo("阅读原文", paperUrl(item.personal_id)));
      else if (item.attachments?.length) {
        const files = el("select"), add = button(unread ? "导入 PDF 到论文库" : "补充全文");
        files.setAttribute("aria-label", "选择 PDF 附件");
        for (const attachment of item.attachments) files.add(new Option(attachment.title, attachment.key));
        add.dataset.pdf = "";
        add.onclick = () => run("正在读取本机 PDF…", () => importPdf(item, files.value, "library"));
        actions.append(files, add);
        if (unread) {
          const toReading = button("导入 PDF 到工作台");
          toReading.onclick = () => run("正在读取本机 PDF…", () => importPdf(item, files.value, "reading"));
          actions.append(toReading);
        }
      }
      if (unread) {
        const join = button("加入阅读工作台");
        join.onclick = () => run("正在加入阅读工作台…", async () => {
          const saved = await joinReading(item.personal_id);
          item.status = saved.status;
          item.message = item.has_fulltext ? "已加入阅读工作台。" : "已加入阅读工作台，可稍后补充全文。";
          report(notice, item.message);
          render();
        });
        actions.append(join);
      }
    } else if (item.attachments?.length) {
      actions.append(el("span", null, item.attachments.length + " 份 PDF · 保存题录后可选"));
    }
    if (/^[A-Z0-9]{8}$/.test(item.zotero_key || "")) {
      actions.append(linkTo("Zotero ↗", "zotero://select/library/items/" + item.zotero_key));
    }
    if (actions.childElementCount) body.append(actions);
    if (item.message) body.append(el("p", "ref-message", item.message));
    row.append(check, body);
    return row;
  }

  function render() {
    results.replaceChildren(...items.map(card));
    $("zotero-selection").hidden = !items.length;
    counts();
  }

  async function showPage(target) {
    const local = !!source.pages;
    let data;
    if (local) {
      // A page of notes or non-paper items must not block later pages.
      data = await post("zotero-file", {rows:source.pages[target - 1]}).catch(error =>
        ({items:[], notice:error.message, failed:true}));
    } else {
      data = await post("zotero-search", {...source, page:target});
    }
    items = data.items;
    selected.clear();
    page = target;
    render();
    const more = local ? page < source.pages.length : data.has_more;
    $("zotero-pages").hidden = page === 1 && !more;
    prev.disabled = page === 1;
    next.disabled = !more;
    $("zotero-page").textContent = "第 " + page + (local ? " / " + source.pages.length : "") + " 页";
    const label = local ? source.name + " · 本页 " + items.length + " 条" : "我的文库 · 共 " + data.total + " 条";
    const skipped = source.skipped ? "已跳过 " + source.skipped + " 条无效或过大的记录。" : "";
    report(notice, [label, skipped, data.notice].filter(Boolean).join("　"), data.failed);
    results.scrollTop = 0;
  }

  function clearResults() {
    items = []; selected.clear(); render();
    $("zotero-pages").hidden = true;
    source = null;
  }

  function start(input) {
    clearResults();
    source = input;
    return showPage(1);
  }

  $("zotero-form").onsubmit = event => {
    event.preventDefault();
    run("正在检索 Zotero…", () => start({q:$("zotero-query").value.trim(), collection:collection.value}));
  };
  $("zotero-collections").onclick = () => run("正在读取集合…", async () => {
    const data = await post("zotero-collections");
    collection.replaceChildren(new Option("全部集合", ""));
    for (const entry of data.items) collection.add(new Option(entry.name, entry.key));
    collection.hidden = !data.items.length;
    report(notice, data.items.length ? "选好集合后点击「检索」。" : "未找到集合，仍可检索整个文库。");
  });
  $("zotero-pick").onclick = () => file.click();
  file.onchange = () => {
    const picked = file.files[0];
    file.value = "";
    if (picked) run("正在读取文件…", async () => {
      clearResults();
      source = await readPages(picked);
      await showPage(1);
    });
  };
  prev.onclick = () => run("正在读取上一页…", () => showPage(page - 1));
  next.onclick = () => run("正在读取下一页…", () => showPage(page + 1));
  selectAll.onchange = () => {
    selected.clear();
    if (selectAll.checked) items.filter(eligible).forEach(item => selected.add(item));
    render();
  };
  save.onclick = () => run("正在保存题录…", () => savePapers([...selected]));
}

function matches(paper, filter) {
  const query = filter.trim().toLowerCase();
  const authors = paper.authors || [];
  return matchesPaper(paper, query) || authors.some(name => name.toLowerCase().includes(query));
}

function mountExport() {
  const panel = $("csl-panel"), filter = $("csl-query"), list = $("csl-list");
  const notice = $("csl-notice"), all = $("csl-all"), exportButton = $("csl-export");
  const selected = new Set();
  let papers = [], visible = [];

  function counts() {
    const count = visible.filter(p => selected.has(p.id)).length;
    all.checked = !!count && count === visible.length;
    all.indeterminate = count > 0 && count < visible.length;
    all.disabled = !visible.length;
    $("csl-count").textContent = "已选 " + selected.size + " / 500";
    exportButton.disabled = !selected.size || selected.size > 500;
  }
  function render() {
    visible = papers.filter(paper => matches(paper, filter.value));
    list.replaceChildren(...visible.map(paper => {
      const row = el("label"), choice = el("input");
      choice.type = "checkbox";
      choice.checked = selected.has(paper.id);
      choice.onchange = () => { choice.checked ? selected.add(paper.id) : selected.delete(paper.id); counts(); };
      row.append(choice, el("span", null, paper.title));
      return row;
    }));
    if (!visible.length) list.append(el("p", "ref-meta", "没有符合条件的论文。"));
    counts();
  }
  filter.oninput = render;
  all.onchange = () => {
    for (const paper of visible) all.checked ? selected.add(paper.id) : selected.delete(paper.id);
    render();
  };
  exportButton.onclick = async () => {
    panel.disabled = true;
    try {
      const data = await post("csl", {ids:[...selected]});
      download("研析题录.json", JSON.stringify(data.items, null, 2), "application/json");
      report(notice, "已生成 " + data.items.length + " 条题录，请在 Zotero 中选择「文件 → 导入」。");
    } catch (error) { report(notice, error.message, true); }
    finally { panel.disabled = false; }
  };
  const toggle = document.querySelector("#references-dialog [data-csl-open]");
  toggle.onclick = async () => {
    panel.hidden = !panel.hidden;
    toggle.textContent = panel.hidden ? "导出到 Zotero" : "返回导入";
    $("zotero-import").hidden = !panel.hidden;
    if (panel.hidden) return;
    report(notice, "正在读取论文库…");
    list.replaceChildren();
    selected.clear();
    filter.value = "";
    panel.disabled = toggle.disabled = true;
    try {
      papers = await library();
      render();
      report(notice, "导出 CSL JSON 文件，不含 PDF 附件。");
    } catch (error) { papers = []; render(); report(notice, error.message, true); }
    finally { panel.disabled = toggle.disabled = false; }
  };
}

function mountObsidian() {
  const box = $("obsidian-panel"), filter = $("obsidian-query"), list = $("obsidian-list");
  const vault = $("obsidian-vault"), path = $("obsidian-path"), preview = $("obsidian-preview");
  const notice = $("obsidian-notice"), create = $("obsidian-create"), open = $("obsidian-open");
  const save = $("obsidian-download");
  let papers = [], current, folder, revision, version = 0;

  function reset() {
    save.disabled = create.disabled = true;
    open.hidden = true;
    open.removeAttribute("href");
    path.textContent = preview.textContent = "";
  }
  function display(data, created = false) {
    revision = data.revision;
    path.textContent = [vault.value && folder, data.filename].filter(Boolean).join("/");
    preview.textContent = data.markdown;
    preview.scrollTop = 0;
    save.disabled = false;
    save.onclick = () => download(data.filename, data.markdown, "text/markdown");
    const exists = created || data.exists;
    create.disabled = !vault.value || exists;
    if (exists && data.open_url?.startsWith("obsidian://open?")) {
      open.href = data.open_url;
      open.hidden = false;
    }
    report(notice, created ? "已创建论文卡片。" : exists ? "此卡片已存在，保留原笔记。下方为本次生成的内容。" :
      vault.value ? "确认后新建笔记，保留已有文件。" : "未找到本机仓库，可下载 Markdown 文件后放入 Obsidian。");
  }
  async function select(id) {
    current = id;
    const view = ++version;
    for (const row of list.querySelectorAll("button")) row.setAttribute("aria-pressed", String(row.dataset.paper === id));
    reset();
    if (!id) { report(notice, "未找到匹配的论文。"); return; }
    report(notice, "正在生成卡片预览…");
    try {
      const data = await post("obsidian-preview", {id, vault:vault.value});
      if (view === version) display(data);
    } catch (error) {
      if (view === version) report(notice, error.message, true);
    }
  }
  function render(id) {
    const shown = papers.filter(paper => matches(paper, filter.value));
    list.replaceChildren(...shown.map(paper => {
      const row = button(paper.title);
      row.dataset.paper = paper.id;
      row.append(el("small", null, [paper.year, paper.venue].filter(Boolean).join(" · ")));
      row.onclick = () => select(paper.id);
      return row;
    }));
    select(shown.find(p => p.id === id)?.id || shown[0]?.id);
    list.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest"});
  }

  filter.oninput = () => render(current);
  vault.onchange = () => select(current);
  create.onclick = async () => {
    if (!current || !vault.value || create.disabled) return;
    const view = ++version;
    box.disabled = true;
    report(notice, "正在创建论文卡片…");
    try {
      const data = await post("obsidian-create", {id:current, vault:vault.value, revision});
      if (view === version) display(data, true);
    } catch (error) {
      if (view !== version) return;
      if (error.code === "note_exists" || error.code === "card_changed") {
        box.disabled = false;
        await select(current);
        if (error.code === "card_changed") report(notice, error.message, true);
      } else report(notice, error.message, true);
    } finally {
      if (view === version) box.disabled = false;
    }
  };
  return async paper => {
    const view = ++version;
    box.disabled = true;
    reset();
    filter.value = "";
    list.replaceChildren();
    report(notice, "正在读取论文库与本机仓库…");
    try {
      const [rows, data] = await Promise.all([library(), post("obsidian-vaults")]);
      if (view !== version) return;
      box.disabled = false;
      papers = rows;
      folder = data.folder;
      vault.replaceChildren(...data.items.map(v => new Option(v.name, v.id)));
      vault.hidden = create.hidden = !data.items.length;
      render(paper?.id);
      if (paper && current !== paper.id) {
        select(null);
        report(notice, "这篇论文已不在论文库中，请重新选择。", true);
      }
    } catch (error) {
      if (view !== version) return;
      box.disabled = false;
      papers = [];
      report(notice, error.message, true);
    }
  };
}

let activate;
export function openReferences(paper) {
  const dialog = $("references-dialog");
  if (!dialog.open) dialog.showModal();
  activate(paper ? "obsidian" : "zotero", paper);
}

export function mountReferenceManager(changed) {
  const dialog = el("dialog");
  dialog.id = "references-dialog";
  dialog.setAttribute("aria-labelledby", "references-heading");
  dialog.innerHTML = `
    <div class="ref-heading">
      <h2 id="references-heading">文献管理</h2>
      <div class="ref-tabs" role="group" aria-label="文献工具">
        <button data-ref-tab="zotero" aria-controls="zotero-panel" aria-pressed="true">Zotero</button>
        <button data-ref-tab="obsidian" aria-controls="obsidian-panel" aria-pressed="false">Obsidian</button>
      </div>
      <button data-close>关闭</button>
    </div>
    <section id="zotero-panel">
      <div class="ref-line ref-intro">
        <h3>Zotero 个人文库</h3>
        <button data-csl-open>导出到 Zotero</button>
      </div>
      <fieldset id="zotero-import">
        <form id="zotero-form" class="ref-line">
          <select id="zotero-collection" aria-label="Zotero 集合" hidden></select>
          <input id="zotero-query" type="search" maxlength="200" placeholder="题名、作者、年份，留空查看最近添加" aria-label="Zotero 检索词">
          <button id="zotero-search" type="submit" class="primary">检索</button>
        </form>
        <div class="ref-line ref-secondary">
          <button id="zotero-collections">加载集合</button>
          <button id="zotero-pick">导入 JSON 文件</button>
          <input type="file" id="zotero-file" accept=".json,application/json" hidden>
          <details><summary>如何连接</summary>
            <p>打开本机 Zotero，在「设置 → 高级」中允许此计算机上的其他应用程序与 Zotero 通信。只读访问个人文库，不修改 Zotero。已下载到 Zotero 内部存储的 PDF 可以单独导入。</p>
            <p>离线时可选择 Zotero 导出的 CSL JSON 或 Zotero JSON 文件。先预览题录，再按页勾选保存。</p>
          </details>
        </div>
        <p id="zotero-notice" role="status">检索本机 Zotero，或选择 CSL JSON、Zotero JSON 文件预览。保存题录不会自动导入 PDF。</p>
        <div id="zotero-selection" class="ref-line ref-selection" hidden>
          <label><input type="checkbox" id="zotero-all">全选本页未入库</label>
          <button id="zotero-save" class="primary" disabled>保存所选题录</button>
        </div>
        <div id="zotero-results"></div>
        <div id="zotero-pages" class="ref-line" hidden>
          <button id="zotero-prev">上一页</button><span id="zotero-page"></span><button id="zotero-next">下一页</button>
        </div>
      </fieldset>
      <fieldset id="csl-panel" hidden>
        <input id="csl-query" type="search" aria-label="筛选待导出题录" placeholder="在论文库中搜索题名、作者或 DOI">
        <p id="csl-notice" role="status"></p>
        <div class="ref-line ref-selection">
          <label><input id="csl-all" type="checkbox">全选筛选结果</label>
          <span id="csl-count"></span><button id="csl-export" class="primary" disabled>导出 CSL JSON</button>
        </div>
        <div id="csl-list"></div>
      </fieldset>
    </section>
    <fieldset id="obsidian-panel" hidden>
      <div class="ref-line ref-intro">
        <h3>Obsidian 论文卡片</h3>
        <select id="obsidian-vault" aria-label="Obsidian 仓库"></select>
      </div>
      <input id="obsidian-query" type="search" aria-label="选择论文" placeholder="在论文库中搜索题名、作者或 DOI">
      <div class="ref-layout">
        <div id="obsidian-list" role="group" aria-label="已入库论文"></div>
        <div class="ref-preview">
          <p id="obsidian-notice" role="status"></p>
          <p id="obsidian-path"></p>
          <pre id="obsidian-preview" aria-label="Markdown 预览" tabindex="0"></pre>
          <div class="ref-line">
            <button id="obsidian-create" class="primary" disabled>创建论文卡片</button>
            <button id="obsidian-download" disabled>下载 Markdown</button>
            <a id="obsidian-open" hidden>在 Obsidian 打开 ↗</a>
          </div>
        </div>
      </div>
    </fieldset>`;
  document.body.append(dialog);
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  mountZotero(changed);
  mountExport();
  const loadNotes = mountObsidian();
  const tabs = dialog.querySelectorAll("[data-ref-tab]");
  activate = (tab, paper) => {
    for (const b of tabs) {
      const active = b.dataset.refTab === tab;
      b.setAttribute("aria-pressed", String(active));
      $(b.getAttribute("aria-controls")).hidden = !active;
      if (active) b.focus({preventScroll:true});
    }
    if (tab === "obsidian") loadNotes(paper);
    dialog.scrollTop = 0;
  };
  for (const b of tabs) b.onclick = () => {
    if (b.getAttribute("aria-pressed") !== "true") activate(b.dataset.refTab);
  };
  for (const b of document.querySelectorAll("[data-references]")) b.onclick = () => openReferences();
}
