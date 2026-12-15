import {localFetch} from "./local-api.js";
import {button, el, request} from "./reader.js";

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
      throw new Error(task.error?.message || task.error || task.message || "后台任务未完成，请重试。");
    }
    report(task.message || (task.status === "queued" ? "等待处理…" : "正在处理…"), task.progress);
    await new Promise(resolve => setTimeout(resolve, 550));
    if (isCurrent()) task = await request("/api/tasks/" + encodeURIComponent(id));
  }
  return null;
}

export async function uploadPDF(file, paperId) {
  const query = new URLSearchParams({filename: file.name});
  if (paperId) query.set("paper_id", paperId);
  const response = await localFetch("/api/library/import?" + query, {
    method: "POST", headers: {"Content-Type": "application/pdf"}, body: file,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(data?.error?.message || "无法上传 PDF，请重试。");
  }
  return data;
}

export function pdfImportButton({label, paperId, isCurrent = () => true, start, done, failed}) {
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
      const data = await uploadPDF(file, paperId);
      if (!isCurrent()) return;
      const result = data.paper_id ? data : await waitForTask(data, report, isCurrent);
      if (!isCurrent()) return;
      if (!result?.paper_id) throw new Error("PDF 已处理，但未返回论文编号，请重试。");
      done(result);
    } catch (error) {
      if (isCurrent()) failed(error);
    } finally {
      choose.disabled = false;
    }
  };
  root.append(choose, input);
  return root;
}
