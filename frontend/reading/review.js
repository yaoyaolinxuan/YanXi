"use strict";

// 从当前 PDF 的英文图注、表题或章节标题定位，换版或重切块后不依赖旧的块号。
function linkReviewReferences(paragraph, text, paperBlocks) {
  let offset = 0;
  for (const match of text.matchAll(/(图|表|Figure|Fig\.|Table)\s*(\d+)(?!\d|\.\d)|(?:附录|Appendix)\s*([A-Z]\.\d+)(?!\d|\.\d)/gi)) {
    const kind = match[3] ? "title" : /^(图|Fig)/i.test(match[1]) ? "figure" : "table";
    const number = (match[2] || match[3]).replace(".", "\\.");
    const prefix = kind === "figure" ? "(?:^|\\s)(?:Figure|Fig\\.)\\s*" : kind === "table" ? "^Table\\s*" : "^";
    const caption = new RegExp(prefix + number + "(?=[:\\s]|\\.(?!\\d)|$)", "i");
    const block = paperBlocks.find((b) => b.kind === kind && caption.test(b.en.trim()));
    if (!block) continue;
    const link = cite(block.id);
    link.textContent = match[0];
    link.title = "查看论文第 " + block.page + " 页";
    paragraph.append(text.slice(offset, match.index), link);
    offset = match.index + match[0].length;
  }
  paragraph.append(text.slice(offset));
}

function showReviewTask(message, action = "", busy = false) {
  const task = $("#review-task");
  const retry = $("#review-retry");
  task.hidden = !message && !action;
  task.setAttribute("aria-busy", String(busy));
  $("#review-message").textContent = message;
  retry.textContent = action;
  retry.hidden = !action;
  retry.disabled = busy;
}

function showReviewProgress(message) {
  showReviewTask(message || "正在整理审稿意见…", "", true);
}

function updateReviewTask(data, processing) {
  const info = data.review_status;
  const hasReview = data.review?.reviews?.length;
  if (!info) {
    showReviewTask("");
  } else if (info.state === "running") {
    showReviewProgress(info.message);
  } else if (processing) {
    if (!hasReview && $("#review-task").hidden) showReviewProgress("正在处理论文，稍后将自动整理审稿意见。");
  } else if (["partial", "error", "unavailable"].includes(info.state)) {
    showReviewTask(info.message || (info.state === "partial" ? "部分意见仅提供原文。" : "暂时无法整理审稿意见。"), "重试整理");
  } else {
    showReviewTask("", hasReview ? "" : "整理审稿");
  }
}

document.getElementById("review-retry").addEventListener("click", async () => {
  showReviewProgress("正在查找公开审稿记录…");
  try {
    await api(paperPath + "/review", null);
    watchJob();
  } catch (error) {
    showReviewTask(error.message, "重试整理");
  }
});

// 请求期间可能收到任务完成事件，只显示最新一次读取到的内容。
let reviewGeneration = 0;
async function renderReviewPanel(data) {
  const current = ++reviewGeneration;
  const { paper, review: stored, blocks: paperBlocks } = data;
  const status = $("#review-status");
  const forum = $("#review-forum");
  const review = stored;
  let archive;
  let warning = "";
  if (!stored?.reviews?.length && data.review_status) {
    try {
      archive = await api(paperPath + "/review/preview");
    } catch {
      warning = "审稿原文暂时无法载入，请刷新重试。";
    }
  } else if (data.review_status?.has_originals) {
    try {
      const result = await api(paperPath + "/review/originals");
      const id = result.notes[0]?.forum;
      if (!id || !result.notes.every((n) => n.id && n.forum === id && n.content) ||
          (stored?.forum_url && stored.forum_url !== "https://openreview.net/forum?id=" + id)) {
        throw new Error();
      }
      archive = result;
    } catch {
      warning = "原帖暂时无法载入，请刷新重试。";
    }
  }
  if (current !== reviewGeneration) return;
  forum.hidden = !archive;
  forum.onclick = () => showReviewOriginal(archive?.entries?.[0]?.id, undefined, archive);
  const decision = $("#review-decision");
  decision.hidden = !review?.decision;
  decision.textContent = review?.decision || "";
  const meta = $("#review-meta");
  meta.replaceChildren();
  meta.hidden = !review?.meta;
  if (review?.meta) {
    meta.append(element("h3", "领域主席综合意见"), element("p", review.meta));
  }
  const list = $("#review-list");
  const target = $("#review-points");
  const prior = list.querySelector('[aria-pressed="true"]')?.value;
  list.replaceChildren();
  target.replaceChildren();
  const reviews = review?.reviews;
  const entries = archive?.entries;
  list.hidden = !reviews?.length && !entries?.length;
  const count = reviews?.length || entries?.length;
  const toc = $('#toc-list a[href="#sec-review"]');
  if (toc) toc.textContent = count ? "审稿意见 · " + count + " 份" : "审稿意见";
  if (entries?.length) {
    if (data.review_status?.state === "unavailable" && $("#review-task").getAttribute("aria-busy") !== "true") {
      showReviewTask("", "整理审稿");
    }
    status.textContent = entries.length + " 份正式审稿 · 可直接阅读原文，也可整理为中文意见和作者回复。";
    for (const entry of entries) {
      const button = originalButton("审稿人 " + entry.reviewer, entry.id);
      button.className = "review-preview";
      if (entry.rating != null) button.append(element("strong", entry.rating + " 分"));
      button.append(element("span", "查看原文"));
      list.append(button);
    }
    return;
  }
  if (!reviews?.length) {
    status.textContent = warning || ($("#review-message").textContent ? "" : "这篇论文暂无已收录的审稿意见。");
    return;
  }

  function originalButton(label, noteId, section) {
    const button = element("button", label, "read-original");
    button.type = "button";
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-controls", "original-dialog");
    button.addEventListener("click", () => showReviewOriginal(noteId, section, archive));
    return button;
  }

  const total = reviews.reduce((n, r) => n + r.points.length, 0);
  status.textContent = [reviews.length + " 位审稿人", total + " 条意见", warning]
    .filter(Boolean).join(" · ");
  const selected = Math.max(0, reviews.findIndex((r) => r.reviewer === prior));
  reviews.forEach((reviewer, index) => {
    const name = "审稿人 " + (reviewer.reviewer || index + 1);
    const button = element("button");
    button.type = "button";
    button.value = reviewer.reviewer;
    button.append(element("span", name));
    if (reviewer.rating != null && reviewer.rating !== "") {
      button.append(element("strong", reviewer.rating + " 分"));
    }
    const group = element("div");
    group.id = "reviewer-" + index;
    group.hidden = index !== selected;
    button.setAttribute("aria-controls", group.id);
    button.setAttribute("aria-pressed", String(!group.hidden));
    button.addEventListener("click", () => {
      for (const sibling of list.children) sibling.setAttribute("aria-pressed", String(sibling === button));
      for (const other of target.children) other.hidden = other !== group;
    });
    list.append(button);
    target.append(group);

    const sources = archive?.sources?.[reviewer.reviewer];
    const tools = element("div", undefined, "review-tools");
    const answered = reviewer.points.filter((point) => point.response?.trim()).length;
    tools.append(element("span", reviewer.points.length + " 条意见 · " + answered + " 条有回复"));
    if (sources?.review) tools.append(originalButton("审稿原文", sources.review));
    group.append(tools);
    if (!reviewer.points.length) return;
    const toggleAll = element("button");
    toggleAll.type = "button";
    const rows = reviewer.points.map((point, i) => {
      const row = element("details", undefined, "review-point");
      row.open = i === 0;
      const prompt = element("summary");
      const code = element("span", point.id, "review-code");
      code.title = { W: "不足", Q: "问题或建议", R: "追问" }[point.id[0]] || "审稿意见";
      prompt.append(code, element("span", point.text));
      const reply = element("div", undefined, "review-reply");
      const issue = sources?.issues?.[point.id];
      const heading = element("div", undefined, "reply-head");
      heading.append(element("h4", "作者回复"));
      if (issue) heading.append(originalButton("意见原文", issue.note_id, issue.quote));
      if (point.response?.trim()) {
        const ref = sources?.points?.[point.id];
        const note = ref?.note_id;
        if (note) heading.append(originalButton("回复原文", note, ref.quote));
        const text = element("p");
        linkReviewReferences(text, point.response, paperBlocks);
        reply.append(heading, text);
      } else {
        if (issue) reply.append(heading);
        reply.append(element("p", "未收录这条意见的作者回复。", "empty"));
      }
      row.append(prompt, reply);
      group.append(row);
      return row;
    });
    function syncToggle() {
      toggleAll.textContent = rows.every((row) => row.open) ? "全部收起" : "全部展开";
    }
    toggleAll.addEventListener("click", () => {
      const expand = rows.some((row) => !row.open);
      for (const row of rows) row.open = expand;
      syncToggle();
    });
    for (const row of rows) row.addEventListener("toggle", syncToggle);
    syncToggle();
    tools.append(toggleAll);
  });
}
