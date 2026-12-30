import {paperUrl} from "./discovery.js";
import {api, element} from "./library.js";
import {fetchingDestination, fetchPaper, joinReading, pdfImportButton, readingChoicesUrl, taskProgress} from "./paper-import.js";
import {aiProgressLabel} from "/reading/research.js";

export function reviewLink(paper) {
  const link = element("a", "审稿意见");
  link.href = "#source?" + new URLSearchParams({paper:paper.id, mode:"reading", reading_section:"sec-review"});
  link.setAttribute("aria-label", (paper.short_name || paper.title) + "，审稿意见");
  return link;
}

function readingAction(paper) {
  const status = paper.reading_running ? "查看进度" : paper.reading_stages?.full ? "查看精读" : "";
  const link = element("a", status || "选择处理方式");
  link.href = status ? "#source?" + new URLSearchParams({paper:paper.id, mode:"reading"}) : readingChoicesUrl(paper.id);
  if (!status) link.title = "进入阅读工作台，选择仅摘要、仅翻译或精读";
  return link;
}

// Monitor only active jobs. Re-read the saved stages even on failure, since a
// finished run may have written just a summary or a translation.
export async function followReading(paper, current, render) {
  const id = encodeURIComponent(paper.id);
  while (current()) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    if (!current()) return;
    try {
      const job = await api("/api/reading/papers/" + id + "/job");
      if (!job.finished) continue;
      const fresh = await api("/api/library/papers/" + id);
      if (!current()) return;
      // A reader may have saved a different personal mark during the request.
      paper.reading_stages = fresh.reading_stages;
      paper.reading_running = fresh.reading_running;
      paper.reading_failed = fresh.reading_failed;
      paper.component_extraction = fresh.component_extraction;
      render();
      return;
    } catch {
      // The progress link remains available if the workbench is unreachable.
      return;
    }
  }
}

export function paperAccess(paper, connected, {title, record = false, onSaved, track = true} = {}) {
  const root = element("div", undefined, "paper-access");
  const label = element("div", undefined, "paper-availability");
  label.setAttribute("role", "status");
  const actions = element("div", undefined, "paper-access-actions");
  const error = element("p");
  error.setAttribute("role", "alert");
  root.append(label, actions, error);
  const visible = () => root.isConnected && !root.closest("[hidden]");
  const missing = () => paper.status === "unread" ? "仅题录 · 论文库" : "仅题录 · 待补全文";
  let revision = 0;

  function render() {
    const current = ++revision;
    error.textContent = "";
    actions.replaceChildren();
    const original = paperUrl(paper.id, paper.has_fulltext);
    if (title) {
      title.href = original;
      title.title = paper.has_fulltext ? "在阅读工作台阅读原文" : "在论文库查看题录";
    }
    if (paper.is_trashed) {
      label.textContent = "已在回收站，恢复后可继续使用。";
      return;
    }
    if (paper.status === "unread") {
      const join = element("button", "加入阅读工作台");
      join.type = "button";
      join.title = paper.has_fulltext ? "标为待读，使用现有 PDF" : "标为待读，可以稍后补充全文";
      join.onclick = async () => {
        join.disabled = true;
        try {
          const saved = await joinReading(paper.id);
          paper.status = saved.status;
          if (visible()) render();
        } catch (reason) {
          error.textContent = reason.message;
          join.disabled = false;
        }
      };
      actions.append(join);
    }
    if (!paper.has_fulltext) {
      label.textContent = missing();
      acquisition();
      connected.then(available => {
        if (available && current === revision && !paper.is_trashed && root.isConnected) actions.append(reviewLink(paper));
      });
      return;
    }
    const stage = aiProgressLabel(paper.reading_stages, paper.reading_running, paper.reading_failed);
    label.textContent = (record || title ? "本机全文" : "全文已保存到本机") + " · " + stage;
    const extraction = paper.component_extraction;
    if (extraction && paper.reading_stages?.full) {
      const state = {queued:"组件排队中", running:"组件提取中", failed:"组件提取失败", pending:"待补提取", done:"组件已提取"};
      const link = element("a", state[extraction.status] + " · " + extraction.count + " 个");
      link.href = "#components";
      label.append(" · ", link);
    }
    if (title || record) {
      const read = element("a", "阅读原文");
      read.href = original;
      actions.append(read);
    }
    if (!title && paper.pdf_url) {
      const pdf = element("a", "导出原始 PDF");
      pdf.href = paper.pdf_url;
      pdf.download = (paper.short_name || paper.title || paper.id).replace(/[\\/:*?"<>|]/g, "-").slice(0, 72) + ".pdf";
      actions.append(pdf);
    }
    connected.then(available => {
      if (!available || paper.is_trashed || !root.isConnected || current !== revision) return;
      actions.append(readingAction(paper), reviewLink(paper));
      if (track && (paper.reading_running || ["running", "queued"].includes(extraction?.status))) void followReading(paper, visible, render);
    });
  }

  function acquisition() {
    const progress = taskProgress();
    const download = element("button", "下载全文");
    download.type = "button";
    download.title = "补齐全文，保留当前阅读状态";
    const canFetch = paper.can_fetch ?? Boolean(paper.arxiv_id || paper.openreview_forum);
    const upload = pdfImportButton({
      label:"上传 PDF", paperId:paper.id, destination:"library",
      start() {
        setBusy(true);
        label.textContent = "导入中";
        return progress.update;
      },
      done:saved, failed:failed,
    });
    upload.querySelector("button").title = "将本地 PDF 关联到这篇论文，保留当前阅读状态";
    function setBusy(busy) {
      download.disabled = busy;
      for (const button of actions.querySelectorAll("button")) button.disabled = busy;
    }
    function saved(result) {
      paper.has_fulltext = true;
      paper.pdf_url = result.pdf_url;
      if (result.status) paper.status = result.status;
      render();
      onSaved?.(result.paper_id, false);
    }
    function failed(reason) {
      label.textContent = missing();
      progress.error(reason);
      setBusy(false);
    }
    async function fetch(destination) {
      if (download.disabled) return;
      setBusy(true);
      label.textContent = "下载中";
      progress.update("正在获取 PDF…");
      try {
        const result = await fetchPaper(paper, (message, value) => {
          label.textContent = value > 0 ? "下载中 · " + Math.round(value) + "%" : "下载中";
          progress.update(message, value);
        }, destination);
        // The task outlives a filter change or navigation to the workbench.
        if (result) saved(result);
      } catch (reason) {
        download.textContent = "重试下载全文";
        failed(reason);
      }
    }
    download.onclick = () => { void fetch("library"); };
    if (canFetch) actions.append(download);
    actions.append(upload, progress.root);
    const pending = fetchingDestination(paper);
    if (pending) queueMicrotask(() => { if (visible()) void fetch(pending); });
  }
  render();
  return root;
}
