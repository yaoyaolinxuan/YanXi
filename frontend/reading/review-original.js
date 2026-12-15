"use strict";

const showReviewOriginal = (() => {
  const dialog = document.getElementById("original-dialog");
  const body = document.getElementById("original-body");
  const picker = document.getElementById("original-picker");
  let notes;
  let activeArchive;
  let generation = 0;
  // 只处理归档中用到的几种排版标记。原文一律作为文本显示，不注入 HTML。
  function formattedLine(value) {
    return value.replace(/\$\\underline\{\\text\{([^{}]+)\}\}\$/g, "$1")
      .replace(/\$([^$\n]+)\$/g, "$1").replace(/\\([%{}\[\]])/g, "$1")
      .replace(/\*\*(.+?)\*\*/g, "$1").replace(/^[*-] /, "• ");
  }

  function renderText(parent, text, section) {
    let table;
    // 保留空行、标题、表格和列表项，合并英文段落在原帖里的手动折行。
    const lines = text.replace(/([^\n|])\n(?!\s*(?:\n|[|#>*-]|\d+\. |[ws]\d+\. |\[\d+\]))/g, "$1 ");
    for (const raw of lines.split("\n")) {
      const line = raw.trim();
      if (!line) continue;
      if (line.startsWith("|") && line.endsWith("|")) {
        if (/^[|: \-]+$/.test(line)) continue;
        if (!table) {
          const wrap = element("div", undefined, "original-table");
          table = element("table");
          wrap.append(table);
          parent.append(wrap);
        }
        const cell = table.rows.length ? "td" : "th";
        const row = table.insertRow();
        for (const value of line.slice(1, -1).split("|")) {
          row.append(element(cell, formattedLine(value.trim())));
        }
        continue;
      }
      table = null;
      const question = line.match(/^\*\*Q(\d+):\*\*/);
      const heading = question || /^#+ /.test(line);
      const part = element(heading ? "h4" : "p", formattedLine(line.replace(/^#+ /, "")));
      if (question && Number(question[1]) === section) part.className = "original-match";
      parent.append(part);
    }
  }

  // 由服务端返回原帖连续引文。优先精确高亮；跨行或含标记时定位到对应段落。
  function locateQuote(article, quote) {
    const value = formattedLine(quote.trim());
    if (!value) return;
    const parts = article.querySelectorAll("p, h4, th, td");
    for (const part of parts) {
      const start = part.textContent.indexOf(value);
      if (start < 0) continue;
      const match = element("mark", value, "original-match");
      part.replaceChildren(part.textContent.slice(0, start), match, part.textContent.slice(start + value.length));
      return;
    }
    const compact = (s) => s.replace(/[\s*#|_\\]/g, "").toLowerCase();
    const target = compact(value);
    const texts = Array.from(parts, (part) => compact(part.textContent));
    let offset = texts.join("").indexOf(target);
    if (offset < 0 || !target.length) return;
    for (const [i, text] of texts.entries()) {
      if (offset < text.length) {
        parts[i].classList.add("original-match");
        return;
      }
      offset -= text.length;
    }
  }

  function authorName(note) {
    return note.signatures?.[0]?.split("/").at(-1).replaceAll("_", " ") || "";
  }

  function display(id, section) {
    const note = notes.get(id);
    picker.value = id;
    picker.hidden = false;
    const date = new Date(note.cdate);
    const day = note.cdate && Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 10) + " UTC" : "";
    const meta = element("p", [authorName(note), day, note.license].filter(Boolean).join(" · "), "original-meta");
    const article = element("div", undefined, "original-post");
    article.lang = "en";
    if (note.content.title?.value) article.append(element("h3", note.content.title.value));
    for (const [key, field] of Object.entries(note.content)) {
      if (key === "title" || field?.value == null || field.value === "") continue;
      if (key !== "comment") {
        const heading = key.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
        article.append(element("h4", heading));
      }
      renderText(article, String(field.value), section);
    }
    if (typeof section === "string") locateQuote(article, section);
    const venue = $("#venue").textContent.trim();
    const source = element("footer", ["OpenReview", venue, "原帖仅调整排版"].filter(Boolean).join(" · "));
    if (note.license === "CC BY 4.0") source.append(element("div", "CC BY 4.0 · https://creativecommons.org/licenses/by/4.0/"));
    source.append(element("div", "https://openreview.net/forum?id=" + note.forum + "&noteId=" + note.id));
    body.replaceChildren(meta, article, source);
    const match = article.querySelector(".original-match");
    body.scrollTop = match ? match.offsetTop - 16 : 0;
  }

  function useArchive(archive) {
    const names = new Map();
    for (const entry of archive.entries || []) {
      names.set(entry.id, entry.reviewer + " · 审稿意见");
    }
    for (const [reviewer, thread] of Object.entries(archive.sources || {})) {
      names.set(thread.review, reviewer + " · 审稿意见");
      for (const point of Object.values(thread.points || {})) {
        if (point?.note_id) names.set(point.note_id, reviewer + " · 作者回复");
      }
    }
    notes = new Map(archive.notes.map((note) => [note.id, note]));
    const kinds = { Meta_Review: "综合意见", Decision: "录用决定", Official_Review: "审稿意见" };
    picker.replaceChildren(...archive.notes.map((note, index) => {
      const title = names.get(note.id) || kinds[note._kind] || note.content.title?.value || authorName(note) || "讨论";
      return new Option((index + 1) + ". " + title, note.id);
    }));
    activeArchive = archive;
  }

  picker.addEventListener("change", () => display(picker.value));
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape") event.stopPropagation();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });

  return async function open(noteId, section, archive) {
    const current = ++generation;
    picker.hidden = true;
    body.replaceChildren(element("p", "正在载入英文原帖…", "original-meta"));
    dialog.showModal();
    try {
      if (!archive) throw new Error();
      if (archive !== activeArchive) useArchive(archive);
      if (dialog.open && current === generation) display(noteId || notes.keys().next().value, section);
    } catch {
      body.replaceChildren(element("p", "暂时无法读取英文原帖，请关闭后重试。", "original-meta"));
    }
  };
})();
