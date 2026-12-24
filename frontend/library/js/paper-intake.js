import {api, element, safeLink} from "./library.js";
import {localFetch} from "./local-api.js";
import {importPDFBatch, waitForTask} from "./paper-import.js";

const $ = selector => document.querySelector(selector);
const endpoint = "/api/library/arxiv";

function readingLink(id, label = "阅读原文") {
  const link = element("a", label);
  link.href = "#source?" + new URLSearchParams({mode:"original", paper:id});
  link.onclick = () => link.closest("dialog")?.close();
  return link;
}

async function download(item) {
  const response = await localFetch(endpoint + "/pdf?" + new URLSearchParams({id:item.arxiv_id}));
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw Error(data?.error?.message || "下载失败，请重试。");
  }
  const link = document.createElement("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = item.arxiv_id.replaceAll("/", "-") + ".pdf";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

function resultCard(item, changed) {
  const article = element("article");
  const meta = element("p", [item.date, "arXiv:" + item.arxiv_id].filter(Boolean).join(" · "), "intake-meta");
  const source = safeLink("原文 ↗", item.source_url);
  if (source) meta.append("　", source);
  const heading = item.short_name && !item.title.includes(item.short_name)
    ? item.short_name + " · " + item.title : item.title;
  article.append(meta, element("h3", heading));
  if (item.authors.length) {
    const byline = item.authors.slice(0, 6).join(", ") + (item.authors.length > 6 ? " 等" : "");
    article.append(element("p", byline, "intake-authors"));
  }
  if (item.abstract) {
    const details = element("details");
    details.append(element("summary", "摘要"), element("p", item.abstract));
    article.append(details);
  }
  const actions = element("div", undefined, "intake-options");
  const note = element("p", "", "intake-state");
  note.setAttribute("role", "status");
  article.append(actions, note);

  function buttons() {
    actions.replaceChildren();
    function action(label, execute, cls, hint) {
      const button = element("button", label, cls);
      button.type = "button";
      if (hint) button.title = hint;
      button.onclick = async () => {
        for (const b of actions.querySelectorAll("button")) b.disabled = true;
        note.dataset.error = "false";
        try {
          await execute();
        } catch (error) {
          note.dataset.error = "true";
          note.textContent = error.message;
        } finally {
          buttons();
        }
      };
      actions.append(button);
    }
    async function save() {
      note.textContent = "正在保存题录…";
      const paper = await api(endpoint, {id:item.id});
      item.personal_id = paper.id;
      note.textContent = "已加入论文库，仅保存题录。";
      changed();
    }
    if (item.has_fulltext) {
      actions.append(element("span", "已导入工作台"), readingLink(item.personal_id));
    } else {
      action("下载并导入工作台", async () => {
        if (!item.personal_id) await save();
        try {
          note.textContent = "正在下载全文并导入工作台…";
          const task = await api("/api/library/papers/" + encodeURIComponent(item.personal_id) + "/fetch", {});
          const result = task.paper_id ? task : await waitForTask(task, message => {note.textContent = message;});
          if (!result?.paper_id) throw Error("全文暂不可用，请重试。");
          item.has_fulltext = true;
          note.textContent = "全文已保存到本机，可在阅读工作台的「我的论文」中打开。";
          changed();
        } catch (error) {
          throw Error("全文获取失败。题录已保留，可重试。" + error.message);
        }
      }, "primary", "保存题录和 PDF，可在阅读工作台打开全文");
      if (!item.personal_id) action("加入论文库", save, "", "只保存题录，标为待读，不下载 PDF");
      else actions.append(element("span", "已加入论文库"));
    }
    if (item.can_enrich) action("补全题录", async () => {
      await api(endpoint, {id:item.id, enrich:true});
      item.can_enrich = false;
      note.textContent = "已补全缺失的题录信息。";
      changed();
    });
    action("下载 PDF", async () => {
      note.textContent = "正在下载 arXiv 原件…";
      await download(item);
      note.textContent = "已交给浏览器下载。";
    }, "", "仅通过浏览器下载 PDF，不导入工作台");
  }
  buttons();
  return article;
}

function mountSearch(changed) {
  const dialog = $("#arxiv-dialog");
  const form = $("#arxiv-search"), query = $("#arxiv-query"), notice = $("#arxiv-notice");
  const results = $("#arxiv-results"), pages = $("#arxiv-pages");
  const prev = $("#arxiv-prev"), next = $("#arxiv-next");
  let page, current;
  async function search(target, params, cachedOnly = false) {
    if (form.ariaBusy === "true") return;
    const paging = !cachedOnly && params === current;
    form.ariaBusy = "true";
    for (const input of form.elements) input.disabled = true;
    pages.hidden = true;
    notice.textContent = cachedOnly ? "正在核对本地入库状态…" : "正在检索 arXiv 论文…";
    const slow = setTimeout(() => {
      if (!cachedOnly) notice.textContent = "仍在等待在线结果。arXiv 不可用时会自动尝试 DataCite 和本地目录。";
    }, 4000);
    notice.dataset.error = "false";
    if (!paging) results.replaceChildren();
    dialog.scrollTop = 0;
    try {
      const request = new URLSearchParams({...params, page:target});
      if (cachedOnly) request.set("cached_only", "1");
      const data = await api(endpoint + "?" + request);
      page = data.page;
      current = params;
      const count = data.items.length ? "共 " + data.total + " 条结果 · 第 " + page + " 页" : "未找到论文，试试英文关键词或编号。";
      notice.textContent = [count, data.notice].filter(Boolean).join("　");
      results.replaceChildren(...data.items.map(item => resultCard(item, changed)));
      prev.disabled = page <= 1;
      next.disabled = !data.has_more;
      pages.hidden = prev.disabled && next.disabled;
      pages.querySelector("span").textContent = "第 " + page + " 页";
    } catch (error) {
      if (paging) pages.hidden = false;
      else current = null;
      notice.dataset.error = "true";
      notice.textContent = error.message + (paging ? " 仍显示第 " + page + " 页，可重试翻页。" : "");
    } finally {
      clearTimeout(slow);
      form.ariaBusy = "false";
      for (const input of form.elements) input.disabled = false;
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!query.value.trim()) {query.focus(); return;}
    search(1, {q:$("#arxiv-field").value + query.value.trim(), sort:$("#arxiv-sort").value});
  };
  prev.onclick = () => search(page - 1, current);
  next.onclick = () => search(page + 1, current);
  return () => {
    if (current && !results.querySelector("button:disabled")) search(page, current, true);
  };
}

function mountBatch(changed) {
  const dialog = $("#batch-dialog"), list = $("#batch-list");
  const start = $("#batch-start"), stop = $("#batch-stop");
  const notice = $("#batch-notice"), progress = $("#batch-progress");
  const pickers = dialog.querySelectorAll("[data-pick]");
  const launchers = document.querySelectorAll('[data-intake="batch"]');
  const labels = {imported:"已导入", duplicate:"已跳过", conflict:"版本冲突", failed:"失败"};
  let files = [], stopping = false;
  for (const picker of pickers) {
    const input = document.getElementById(picker.dataset.pick);
    if (input.id === "batch-folder" && !("webkitdirectory" in input)) picker.hidden = true;
    picker.onclick = () => input.click();
    input.onchange = () => {
      if (!input.files.length) return;
      files = [...input.files].filter(f => (/\.pdf$/i.test(f.name) || f.type === "application/pdf") && !f.name.startsWith("._"));
      const skipped = input.files.length - files.length;
      input.value = "";
      progress.hidden = true;
      notice.textContent = "已选择 " + files.length + " 篇 PDF" + (skipped ? "，已忽略 " + skipped + " 个其他文件" : "") + "。";
      list.replaceChildren(...files.map(file => {
        const row = element("li");
        row.append(element("span", file.webkitRelativePath || file.name), element("small", "待导入"));
        return row;
      }));
      start.disabled = files.length === 0;
      start.textContent = "开始导入";
    };
  }
  stop.onclick = () => { stopping = true; stop.disabled = true; };
  start.onclick = async () => {
    if (!files.length || start.disabled) return;
    stopping = false;
    start.disabled = true;
    stop.hidden = stop.disabled = false;
    for (const b of pickers) b.disabled = true;
    const total = files.length;
    Object.assign(progress, {value:0, max:total, hidden:false});
    const counts = {};
    function update({index,status,message,paperId}) {
      const row = list.children[index];
      row.dataset.status = status;
      row.querySelector("small").textContent = message;
      if (status === "running") {
        notice.textContent = "正在处理第 " + (index+1) + " / " + total + " 篇，关闭弹窗后本页仍会继续导入。";
        for (const b of launchers) b.textContent = "导入中 " + (index+1) + "/" + total;
        return;
      }
      progress.value = index + 1;
      counts[status] = (counts[status] || 0) + 1;
      if (paperId && status !== "conflict") row.append(readingLink(paperId, "打开"));
    }
    try {
      await importPDFBatch(files, update, () => stopping);
      const done = progress.value;
      for (let i=done; i<total; ++i) list.children[i].querySelector("small").textContent = "未导入";
      notice.textContent = (done === total ? "已完成" : "已停止") + " · " +
        Object.entries(counts).map(([key,n]) => labels[key] + " " + n).join(" · ") +
        (done < total ? " · 未导入 " + (total - done) : "");
    } finally {
      files = [];
      stop.hidden = true;
      for (const b of launchers) b.textContent = "批量导入";
      for (const b of pickers) b.disabled = false;
      if (counts.imported) changed();
    }
  };
}

export function mountIntake(changed) {
  mountBatch(changed);
  const refreshResults = mountSearch(changed);
  for (const button of document.querySelectorAll("[data-intake]")) {
    const dialog = document.getElementById(button.dataset.intake + "-dialog");
    button.onclick = () => {
      dialog.showModal();
      if (button.dataset.intake === "arxiv") refreshResults();
    };
    dialog.querySelector("[data-close]").onclick = () => dialog.close();
  }
}

