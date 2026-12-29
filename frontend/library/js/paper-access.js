import {paperUrl} from "./discovery.js";
import {api, element} from "./library.js";
import {beginImport, fetching, fetchPaper, pdfImportButton, readingChoicesUrl, taskProgress} from "./paper-import.js";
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
  root.append(label, actions);
  const visible = () => root.isConnected && !root.closest("[hidden]");

  function render() {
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
    if (!paper.has_fulltext) {
      label.textContent = "仅题录 · 论文库";
      acquisition();
      return;
    }
    const stage = aiProgressLabel(paper.reading_stages, paper.reading_running, paper.reading_failed);
    label.textContent = (record || title ? "本机全文" : "全文已保存到本机") + " · " + stage;
    if (title || record) {
      const read = element("a", "阅读原文");
      read.href = original;
      actions.append(read);
    }
    connected.then(available => {
      if (!available || paper.is_trashed || !root.isConnected) return;
      actions.append(readingAction(paper), reviewLink(paper));
      if (track && paper.reading_running) void followReading(paper, visible, render);
    });
  }

  function acquisition() {
    const progress = taskProgress();
    const download = element("button", "下载全文到工作台");
    download.type = "button";
    download.title = "下载后可选仅摘要、仅翻译或精读，不会自动处理";
    let follow;
    const canFetch = paper.can_fetch ?? Boolean(paper.arxiv_id || paper.openreview_forum);
    const upload = pdfImportButton({
      label:"导入 PDF", paperId:paper.id,
      start() {
        follow = beginImport();
        download.disabled = true;
        label.textContent = "导入中";
        return progress.update;
      },
      done:saved, failed:failed,
    });
    upload.querySelector("button").title = "将本地 PDF 关联到这篇论文，加入阅读工作台";
    function saved(result) {
      paper.has_fulltext = true;
      render();
      onSaved?.(result.paper_id, follow?.());
    }
    function failed(reason) {
      label.textContent = "仅题录 · 论文库";
      progress.error(reason);
      download.disabled = upload.querySelector("button").disabled = false;
    }
    async function fetch() {
      if (download.disabled) return;
      download.disabled = upload.querySelector("button").disabled = true;
      label.textContent = "下载中";
      progress.update("正在获取 PDF…");
      try {
        const result = await fetchPaper(paper, (message, value) => {
          label.textContent = value > 0 ? "下载中 · " + Math.round(value) + "%" : "下载中";
          progress.update(message, value);
        });
        // The task outlives a filter change or navigation to the workbench.
        if (result) saved(result);
      } catch (reason) {
        download.textContent = "重试下载全文";
        failed(reason);
      }
    }
    download.onclick = () => {
      follow = beginImport();
      void fetch();
    };
    if (canFetch) actions.append(download);
    actions.append(upload, progress.root);
    if (fetching(paper)) queueMicrotask(() => { if (visible()) void fetch(); });
  }
  render();
  return root;
}
