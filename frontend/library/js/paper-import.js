import {localFetch} from "./local-api.js";
import {button, el, request} from "./reader.js";

export function readingChoicesUrl(id) {
  return "#source?" + new URLSearchParams({paper:id, mode:"reading", reading_section:"sec-summary"});
}

// A stale search card must never downgrade a paper marked in another window.
export async function joinReading(id, {notify = true} = {}) {
  const response = await localFetch("/api/library/papers/" + encodeURIComponent(id) + "/status", {
    method:"PATCH", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({status:"to_read", expected:"unread"}),
  });
  const saved = await response.json().catch(() => null);
  if (!response.ok || saved?.id !== id || !["to_read", "skimmed", "deep_read"].includes(saved.status)) {
    throw Object.assign(Error(saved?.error?.message || "未能加入阅读工作台，请刷新后重试。"), {code:saved?.error?.code});
  }
  if (notify) window.dispatchEvent(new CustomEvent("paper-membership-changed", {detail:{paper:id, mark:saved.status}}));
  return saved;
}

// Only the most recent explicit import may take the user to its paper. Polling
// resumed after a reload or a redraw never creates a navigation request.
let lastImport = 0;
window.addEventListener("hashchange", () => { ++lastImport; });
export function beginImport(dialog = null) {
  const request = ++lastImport;
  dialog?.addEventListener("close", () => {
    if (request === lastImport) ++lastImport;
  }, {once:true});
  return () => request === lastImport && document.querySelector("dialog[open]") === dialog;
}

export function taskProgress() {
  const root = el("div", "paper-task-progress");
  root.hidden = true;
  const message = el("span");
  message.setAttribute("role", "status");
  const bar = el("progress");
  bar.max = 100;
  bar.setAttribute("aria-label", "任务进度");
  root.append(message, bar);
  return {
    root,
    update(text, progress) {
      root.hidden = false;
      message.textContent = text;
      bar.hidden = false;
      if (Number.isFinite(progress)) bar.value = progress;
      else bar.removeAttribute("value");
    },
    error(error) {
      root.hidden = false;
      message.textContent = error.message;
      bar.hidden = true;
    },
    hide() { root.hidden = true; },
  };
}

export async function waitForTask(response, report, isCurrent = () => true) {
  const id = response.task_id || response.id;
  if (!id) throw new Error("未收到后台任务编号，请重试。");
  let task = response;
  while (isCurrent()) {
    if (task.status === "succeeded") return task.result;
    if (task.status === "failed" || task.status === "cancelled") {
      throw Object.assign(new Error(task.error?.message || task.error || task.message || "后台任务未完成，请重试。"),
        {code:task.error?.code});
    }
    report(task.message || (task.status === "queued" ? "等待处理…" : "正在处理…"), task.progress);
    await new Promise(resolve => setTimeout(resolve, 550));
    if (isCurrent()) task = await request("/api/tasks/" + encodeURIComponent(id));
  }
  return null;
}

// A transfer to the library and one to the reader have different final actions.
// Reconnect only to a poller that owns the same requested destination.
const downloads = new Map();
export function fetchingDestination(paper) {
  if (paper.fetch_task) return paper.fetch_task.destination || "library";
  return ["library","reading"].find(dest => downloads.has(dest + ":" + paper.id));
}

export async function fetchPaper(paper, report, destination, isCurrent = () => true) {
  const key = destination + ":" + paper.id;
  let job = downloads.get(key);
  if (!job) {
    job = {listeners:new Set()};
    downloads.set(key, job);
    const resume = paper.fetch_task && (paper.fetch_task.destination || "library") === destination;
    const start = resume ? paper.fetch_task
      : request("/api/library/papers/" + encodeURIComponent(paper.id) + "/fetch", {destination});
    job.result = Promise.resolve(start).then(task => {
      if (task.paper_id) return task;
      return waitForTask(task, (message, progress) => {
        job.latest = [message, progress];
        for (const listener of job.listeners) listener(message, progress);
      });
    }).finally(() => downloads.delete(key));
  }
  const update = (...args) => {
    if (isCurrent()) report(...args);
    else job.listeners.delete(update);
  };
  job.listeners.add(update);
  if (job.latest) update(...job.latest);
  try {
    const result = await job.result;
    if (!isCurrent()) return null;
    if (result?.paper_id !== paper.id) throw new Error("未收到这篇论文的全文，请重试。");
    paper.has_fulltext = true;
    return result;
  } finally {
    job.listeners.delete(update);
    if ((paper.fetch_task?.destination || "library") === destination) delete paper.fetch_task;
  }
}

export async function uploadPDF(file, paperId, {batch = false, destination = "reading"} = {}) {
  const query = new URLSearchParams({filename:file.name, destination});
  if (paperId) query.set("paper_id", paperId);
  const endpoint = batch ? "/api/library/import/batch" : "/api/library/import";
  const response = await localFetch(endpoint + "?" + query, {
    method: "POST", headers: {"Content-Type": "application/pdf"}, body: file,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(data?.error?.message || "无法上传 PDF，请重试。");
  }
  return data;
}

const batchMessages = {
  imported: "已保存全文。",
  duplicate: "已复用相同 PDF。",
  restored: "已恢复原记录。",
  conflict: "同一论文已有不同版本，已保留库中原件。",
};

export async function importPDFBatch(files, onUpdate, shouldStop = () => false, destination = "library") {
  const results = [];
  for (const [index, file] of Array.from(files).entries()) {
    // An accepted job persists independently. Finish tracking it before stopping.
    if (shouldStop()) break;
    const report = message => onUpdate({index, file, status: "running", message, paperId: null});
    let outcome;
    try {
      if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") {
        throw new Error("请选择 PDF 文件。");
      }
      if (!file.size || file.size > 50 * 1024 * 1024) {
        throw new Error("PDF 文件为空或超过 50 MiB 上限。");
      }
      report("正在上传…");
      const task = await uploadPDF(file, null, {batch:true, destination});
      const result = await waitForTask(task, report);
      const status = result?.import_status;
      if (!result?.paper_id || !Object.hasOwn(batchMessages, status)) {
        throw new Error("未收到导入结果，请检查论文库后重试。");
      }
      const location = status === "conflict" ? "" : result.status === "unread" ? " 已在论文库。" : " 已在阅读工作台。";
      outcome = {index, file, status, message:batchMessages[status] + location, paperId:result.paper_id, mark:result.status};
    } catch (error) {
      outcome = {index, file, status: "failed", message: error.message || "导入失败。", paperId: null};
    }
    results.push(outcome);
    onUpdate(outcome);
  }
  return results;
}

export function pdfImportButton({label, paperId, destination = "reading", isCurrent = () => true, start, done, failed}) {
  const root = el("div", "paper-import");
  const choose = button(label, "reader-action");
  const input = el("input");
  input.type = "file";
  input.accept = ".pdf,application/pdf";
  input.hidden = true;
  choose.onclick = () => input.click();
  input.onchange = async () => {
    const file = input.files[0];
    input.value = "";
    if (!file || !isCurrent()) return;
    choose.disabled = true;
    const report = start();
    try {
      report("正在上传 " + file.name + "…");
      const data = await uploadPDF(file, paperId, {destination});
      if (!isCurrent()) return;
      const result = data.paper_id ? data : await waitForTask(data, report, isCurrent);
      if (!isCurrent()) return;
      if (!result?.paper_id) throw new Error("PDF 已处理，但未返回论文编号，请重试。");
      await done(result);
    } catch (error) {
      if (isCurrent()) failed(error);
    } finally {
      choose.disabled = false;
    }
  };
  root.append(choose, input);
  return root;
}
