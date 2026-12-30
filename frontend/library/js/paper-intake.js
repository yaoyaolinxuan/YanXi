import {mountMultiSearch, sourceNames} from "./multi-search.js";
import {mountReferenceManager} from "./reference-manager.js";
import {paperUrl} from "./discovery.js";
import {api, element, safeLink} from "./library.js";
import {request} from "./reader.js";
import {beginImport, fetchPaper, importPDFBatch, joinReading, pdfImportButton, readingChoicesUrl, taskProgress} from "./paper-import.js";

const $ = selector => document.querySelector(selector);
const endpoint = "/api/library/arxiv";

function paperAction(id, fulltext = true) {
  const link = element("a", fulltext ? "阅读原文" : "查看题录");
  link.href = paperUrl(id, fulltext);
  link.onclick = () => link.closest("dialog")?.close();
  return link;
}

function choicesAction(id) {
  const link = element("a", "选择处理方式");
  link.href = readingChoicesUrl(id);
  link.onclick = () => link.closest("dialog")?.close();
  return link;
}

function resultCard(item, changed, provider) {
  const pubmed = provider === "pubmed", metadata = provider !== "arxiv";
  const article = element("article");
  const fields = metadata ? [item.year || "年份待核对", item.venue, pubmed && "PMID " + item.pmid]
                        : [item.date, "arXiv:" + item.arxiv_id];
  const meta = element("p", fields.filter(Boolean).join(" · "), "intake-meta");
  const source = safeLink(metadata ? sourceNames[provider] + " ↗" : "arXiv 来源页 ↗", item.source_url);
  if (source) meta.append("　", source);
  if (pubmed && item.pmc_url) meta.append("　", safeLink("PMC ↗", item.pmc_url));
  const heading = item.short_name && !item.title.includes(item.short_name)
    ? item.short_name + " · " + item.title : item.title;
  article.append(meta, element("h3", heading || "暂无题名，请前往来源页核对"));
  if (item.authors.length) {
    const byline = item.authors.slice(0, 6).join(", ") + (item.authors.length > 6 ? " 等" : "");
    article.append(element("p", byline, "intake-authors"));
  } else if (metadata) {
    article.append(element("p", "未提供作者", "intake-authors"));
  }
  if (metadata && item.doi) article.append(element("p", "DOI " + item.doi, "intake-meta"));
  if (item.abstract) {
    const details = element("details");
    details.append(element("summary", "摘要"), element("p", item.abstract));
    article.append(details);
  } else if (metadata) {
    article.append(element("p", "未提供摘要", "intake-meta"));
  }
  const actions = element("div", undefined, "intake-options");
  const note = element("p", "", "intake-state");
  note.setAttribute("role", "status");
  const progress = taskProgress();
  article.append(actions, progress.root, note);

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
          if (error.code === "in_trash") {
            item.in_trash = true;
            item.can_enrich = false;
          }
          note.dataset.error = "true";
          note.textContent = error.message;
        } finally {
          buttons();
        }
      };
      actions.append(button);
    }
    async function save(restore = false) {
      note.textContent = restore ? "正在恢复题录…" : "正在保存题录…";
      const payload = item.token ? {token:item.token} : {id:item.id};
      if (restore) payload.restore = true;
      const paper = await request("/api/library/" + (item.token ? "references/save" : provider), payload);
      Object.assign(item, {personal_id:paper.id, in_trash:false, has_fulltext:Boolean(paper.has_fulltext), status:paper.status});
      if (paper.save_status === "existing") {
        note.textContent = "这篇论文已在论文库中，无需重复保存。";
      } else if (paper.save_status === "restored") {
        note.textContent = "已恢复原记录和阅读状态。";
      } else {
        note.textContent = "题录已保存到论文库，标为未读。";
      }
      changed(item.has_fulltext ? [paper.id] : []);
    }
    async function join() {
      const saved = await joinReading(item.personal_id);
      item.status = saved.status;
      note.textContent = item.has_fulltext ? "已加入阅读工作台，使用已保存的全文。" : "已加入阅读工作台，可稍后补充全文。";
      changed();
    }
    async function download(destination) {
      const dialog = article.closest("dialog");
      const follow = beginImport(dialog);
      if (!item.personal_id) await save();
      try {
        note.textContent = "";
        progress.update("正在下载并校验全文…");
        const result = await fetchPaper({id:item.personal_id}, progress.update, destination);
        item.has_fulltext = true;
        item.status = result.status;
        const inReading = item.status !== "unread";
        note.textContent = inReading ? "已保存全文，可在阅读工作台查看。" : "已保存全文到论文库，标为未读。";
        const showChoices = destination === "reading" && inReading && article.isConnected && follow();
        if (showChoices) dialog.close();
        changed([item.personal_id], showChoices);
      } catch (error) {
        if (error.code === "in_trash") throw error;
        throw Error("题录已保留，下载失败。" + error.message);
      } finally {
        progress.hide();
      }
    }
    if (item.ambiguous) {
      actions.append(element("span", "有多条记录匹配编号，请先核对论文库。"));
      return;
    }
    if (item.in_trash) {
      action("从回收站恢复", () => save(true), "primary", "恢复原有题录、全文和个人阅读标记");
      return;
    }
    const inReading = item.personal_id && item.status && item.status !== "unread";
    // Crossref can also resolve an arXiv DOI to a verified preprint number.
    if ((!metadata || (item.token && item.arxiv_id)) && !item.has_fulltext) {
      if (inReading) {
        action("下载全文", () => download("library"), "primary", "补齐全文，保留阅读状态");
      } else {
        action("下载到论文库", () => download("library"), "primary", "保存题录和全文，新论文标为未读");
        action("下载并加入工作台", () => download("reading"), "", "先入论文库，下载成功后加入工作台并标为待读");
      }
    }
    if (item.personal_id) {
      actions.append(element("span", inReading ? "已在阅读工作台" : "已加入论文库"));
      if (!inReading) action("加入阅读工作台", join, "", item.has_fulltext ? "直接加入，无需重新下载" : "先标为待读，稍后补充全文");
      if (item.has_fulltext) actions.append(paperAction(item.personal_id), choicesAction(item.personal_id));
      actions.append(paperAction(item.personal_id, false));
    } else if (item.title) {
      action("保存题录到论文库", save, metadata ? "primary" : "", "仅保存题录和摘要，不下载 PDF");
    }
    if (item.can_enrich) action("补全题录", async () => {
      await api(endpoint, {id:item.id, enrich:true});
      item.can_enrich = false;
      note.textContent = "已补全缺失的题录信息。";
      changed();
    });
  }
  buttons();
  return article;
}

function mountSearch(changed, provider) {
  const pubmed = provider === "pubmed";
  const part = id => $("#" + provider + "-" + id);
  const dialog = part("dialog");
  const form = part("search"), query = part("query"), notice = part("notice");
  const results = part("results"), pages = part("pages");
  const prev = part("prev"), next = part("next");
  let page, current;
  function setBusy(busy) {
    form.ariaBusy = String(busy);
    query.readOnly = busy;
    for (const input of form.elements) if (input !== query) input.disabled = busy;
  }
  function resultLabel(params) {
    return "「" + params.q + "」 · " + (params.sort === "newest" ? "最新发表" : "相关性");
  }
  async function search(target, params, cachedOnly = false) {
    if (form.ariaBusy === "true") return;
    const paging = !cachedOnly && params === current;
    const restoreFocus = form.contains(document.activeElement) || pages.contains(document.activeElement);
    setBusy(true);
    pages.hidden = true;
    notice.textContent = cachedOnly ? "正在核对本地入库状态…" : "正在检索 " + (pubmed ? "PubMed" : "arXiv") + " 论文…";
    const slow = setTimeout(() => {
      if (!cachedOnly) notice.textContent = pubmed ? "正在等待 PubMed 题录和摘要…"
        : "仍在等待在线结果。arXiv 不可用时会自动尝试 DataCite 和本地目录。";
    }, 4000);
    notice.dataset.error = "false";
    if (!paging) results.replaceChildren();
    dialog.scrollTop = 0;
    try {
      const request = new URLSearchParams({...params, page:target});
      if (cachedOnly) request.set("cached_only", "1");
      const data = pubmed ? await api("/api/library/pubmed/search", Object.fromEntries(request))
                          : await api(endpoint + "?" + request);
      page = data.page;
      current = params;
      const count = data.items.length ? "共 " + data.total + " 条结果 · 第 " + page + " 页" : "未找到论文，试试英文关键词或编号。";
      notice.textContent = [resultLabel(params), count, data.notice].filter(Boolean).join("　");
      results.replaceChildren(...data.items.map(item => resultCard(item, changed, provider)));
      prev.disabled = page <= 1;
      next.disabled = !data.has_more;
      pages.hidden = prev.disabled && next.disabled;
      pages.querySelector("span").textContent = "第 " + page + " 页";
    } catch (error) {
      if (paging) pages.hidden = false;
      else current = null;
      notice.dataset.error = "true";
      notice.textContent = error.message + (paging ? " 仍显示" + resultLabel(params) + "的第 " + page + " 页，可重试翻页。" : "");
    } finally {
      clearTimeout(slow);
      setBusy(false);
      if (restoreFocus && dialog.open && document.activeElement === document.body) {
        query.focus({preventScroll:true});
      }
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!query.value.trim()) {query.focus(); return;}
    search(1, {q:(part("field")?.value || "") + query.value.trim(), sort:part("sort").value});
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
  const labels = {imported:"已导入", restored:"已恢复", duplicate:"已复用", conflict:"版本冲突", failed:"失败"};
  const destination = element("select");
  destination.id = "batch-destination";
  destination.append(new Option("论文库（新论文未读）", "library"), new Option("阅读工作台（新论文待读）", "reading"));
  const label = element("label", "导入到 ");
  label.append(destination);
  dialog.querySelector(".batch-controls").prepend(label);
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
    destination.disabled = start.disabled = true;
    stop.hidden = stop.disabled = false;
    for (const b of pickers) b.disabled = true;
    const total = files.length;
    Object.assign(progress, {value:0, max:total, hidden:false});
    const counts = {};
    const saved = new Set();
    function update({index,status,message,paperId,mark}) {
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
      if (paperId && status !== "conflict") {
        saved.add(paperId);
        row.append(paperAction(paperId), mark === "unread" ? paperAction(paperId, false) : choicesAction(paperId));
      }
    }
    try {
      await importPDFBatch(files, update, () => stopping, destination.value);
      const done = progress.value;
      for (let i=done; i<total; ++i) list.children[i].querySelector("small").textContent = "未导入";
      notice.textContent = (done === total ? "已完成" : "已停止") + " · " +
        Object.entries(counts).map(([key,n]) => labels[key] + " " + n).join(" · ") +
        (done < total ? " · 未导入 " + (total - done) : "");
    } finally {
      files = [];
      destination.disabled = false;
      stop.hidden = true;
      for (const b of launchers) b.textContent = "批量导入";
      for (const b of pickers) b.disabled = false;
      if (saved.size) changed([...saved]);
    }
  };
  return () => {
    if (!destination.disabled) destination.value = "library";
  };
}

export function mountIntake(changed) {
  const progress = taskProgress();
  $("#catalog-upload-progress").append(progress.root);
  $("#catalog-import").append(pdfImportButton({
    label:"导入 PDF", destination:"library",
    start() {
      $("#catalog-saved").hidden = true;
      return progress.update;
    },
    done(result) {
      progress.hide();
      const note=$("#catalog-saved");
      note.replaceChildren("全文已保存到论文库。",paperAction(result.paper_id,false));
      note.hidden=false;
      changed([result.paper_id]);
    },
    failed:progress.error,
  }));
  mountMultiSearch(resultCard, changed);
  mountReferenceManager(changed);
  const refreshResults = {batch:mountBatch(changed), arxiv:mountSearch(changed, "arxiv"), pubmed:mountSearch(changed, "pubmed")};
  for (const button of document.querySelectorAll("[data-intake]")) {
    const dialog = document.getElementById(button.dataset.intake + "-dialog");
    button.onclick = () => {
      dialog.showModal();
      refreshResults[button.dataset.intake]?.(button);
    };
    dialog.querySelector("[data-close]").onclick = () => dialog.close();
  }
}

