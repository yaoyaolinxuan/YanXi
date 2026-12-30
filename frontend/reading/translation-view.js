"use strict";

function translationPageRange(numbers) {
  if (!numbers?.length) return "";
  const ranges = [];
  let first = numbers[0], last = first;
  const range = () => first === last ? String(first) : first + "–" + last;
  for (const number of numbers.slice(1)) {
    if (number !== last + 1) {
      ranges.push(range());
      first = number;
    }
    last = number;
  }
  return "第 " + [...ranges, range()].join("、") + " 页";
}

function translationSectionName(range, heading) {
  if (range.kind === "references") return "参考文献";
  if (range.kind === "appendix") return "附录与补充实验";
  if (/acknowledg|致谢/i.test(heading.en)) return "致谢";
  if (/funding|资助/i.test(heading.en)) return "资助声明";
  return (heading.zh?.trim() || heading.en.trim()).slice(0, 40) || "结论后章节";
}

// Only display an edge of the neighboring sentence. Never rewrite a saved
// translation, merge block IDs, or add the other block's notes to this one.
function continuationText(zh, previous) {
  const text = zh?.trim();
  if (!text) return "";
  if (previous) {
    const end = text.replace(/[。！？…]+$/u, "");
    const tail = end.split(/[。！？]/u).at(-1).trim();
    return tail.length > 180 ? "…" + tail.slice(-180) : tail;
  }
  const lead = text.match(/^[^。！？]*[。！？]?/u)[0];
  return lead.length > 180 ? lead.slice(0, 180) + "…" : lead;
}

function createTranslationView() {
  const neighbors = new Map();
  const line = document.getElementById("translation-scope");
  let scope;

  function update(data, job) {
    scope = data.translation_scope;
    const byId = new Map(data.blocks.map(block => [block.id, block]));
    neighbors.clear();
    function connect(block, other, previous) {
      const links = neighbors.get(block.id) || {};
      links[previous ? "before" : "after"] = {
        id:other.id, page:other.page, text:continuationText(other.zh, previous),
      };
      neighbors.set(block.id, links);
    }
    for (const pair of scope?.continuations || []) {
      const from = byId.get(pair.from_id), to = byId.get(pair.to_id);
      if (from && to) {
        connect(from, to, false);
        connect(to, from, true);
      }
    }
    line.hidden = !scope || data.paper.has_fulltext === false;
    line.replaceChildren();
    if (line.hidden) return;
    const prefix = scope.total_pages ? "PDF 共 " + scope.total_pages + " 页 · " : "";
    const pages = translationPageRange(scope.body_pages);
    // Page tasks can finish out of order. Show the scope only after cutting.
    const cutting = !job.finished && job.progress.stage === "segment";
    const failed = job.errors?.some(message => /^切块/.test(message));
    if (!data.blocks.length || cutting || failed) {
      line.textContent = prefix + "默认翻译正文，参考文献、附录等可按需补译。";
      return;
    }
    const translated = data.stages?.translate ?? !scope.body_pending_pages.length;
    let text = !pages ? "未识别到正文" : translated ? "正文" + pages + "已译" : "默认翻译正文" + pages;
    if (!translated && scope.body_pending_pages.length && scope.body_pending_pages.length < scope.body_pages.length) {
      text += "，还有 " + scope.body_pending_pages.length + " 页含未译内容";
    }
    line.append(prefix + text);
    if (!data.deferred_sections?.length) {
      if (scope.section_count) line.append(" · 其他章节已补译");
      return;
    }
    const links = element("div", undefined, "translation-links");
    links.append("按需补译");
    for (const section of data.deferred_sections) {
      const heading = byId.get(section.start_id), end = byId.get(section.end_id);
      if (!heading || !end) continue;
      const name = translationSectionName(section, heading);
      const span = heading.page === end.page ? heading.page : heading.page + "–" + end.page;
      const target = element("a", name + "（第 " + span + " 页）", "source translation-target");
      target.href = "#" + heading.id;
      target.title = "前往该章节查看原文并选择是否补译";
      links.append(target);
    }
    line.append(links);
  }

  function progressSuffix() {
    return scope?.total_pages ? "（PDF 共 " + scope.total_pages + " 页）" : "";
  }

  function attach(container, block) {
    container.querySelectorAll(".continuation").forEach(node => node.remove());
    const links = neighbors.get(block.id);
    if (!links) return;
    const paragraph = container.querySelector("p");
    for (const [direction, neighbor] of Object.entries(links)) {
      const previous = direction === "before";
      const row = element("span", undefined, "continuation");
      const label = (previous ? "接第 " : "续见第 ") + neighbor.page + " 页";
      const link = element("a", label, "source");
      link.title = "跳转到 " + neighbor.id;
      link.href = "#" + neighbor.id;
      const excerpt = block.zh?.trim() ? neighbor.text : "";
      if (previous) {
        row.append(link, excerpt);
        paragraph.before(row);
      } else {
        row.append(excerpt, link);
        paragraph.after(row);
      }
    }
  }

  return {update, neighbors, attach, progressSuffix};
}
