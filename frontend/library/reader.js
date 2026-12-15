// Reader actions keep their source IDs and writing templates in the library API.
import {localFetch} from "./local-api.js";


export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
export function button(text, className) {
  const node = el("button", className, text);
  node.type = "button";
  return node;
}
export function pdfLink(text, url) {
  const a = el("a", "reader-pdf-link", text);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener";
  return a;
}
export async function request(url, payload, reportStatus) {
  const response = await localFetch(url, payload ? {
    method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(payload)
  } : {});
  const value = await response.json().catch(() => null);
  if (!response.ok || !value) {
    const error = new Error(value?.error?.message || `工作台请求失败（HTTP ${response.status}），请重试。`);
    error.code = value?.error?.code;
    throw error;
  }
  if (reportStatus) reportStatus(response.status);
  return value;
}
function annotated(label, value) {
  const group = el("div", "reader-note");
  group.append(el("strong", null, label), el("p", null, value));
  return group;
}

function outlineReaderLink(label, url) {
  if (!url?.startsWith("#source?")) return null;
  const link = el("a", null, label);
  link.href = url;
  return link;
}

function appendOutlineSource(row, step, source) {
  const page = step.page ?? source?.page;
  const label = [
    step.source_heading || source?.section_title || source?.title,
    page ? "第 " + page + " 页" : "",
  ].filter(Boolean).join(" · ");
  const links = el("div", "reader-outline-source");
  const reader = outlineReaderLink(label || "查看原文", source?.reader_url);
  const pdfUrl = step.source_url || source?.source_url;
  if (reader) links.append(reader);
  if (pdfUrl) links.append(pdfLink(links.childElementCount ? "原文 PDF ↗" : label + " ↗", pdfUrl));
  const excerpt = step.excerpt || source?.excerpt;
  const evidencePage = step.evidence_page ?? source?.evidence_page;
  if (excerpt && evidencePage && evidencePage !== page) {
    const evidence = outlineReaderLink("摘录见第 " + evidencePage + " 页", source?.evidence_reader_url);
    if (evidence) links.append(evidence);
    if (source?.evidence_source_url) {
      links.append(pdfLink("摘录 PDF 第 " + evidencePage + " 页 ↗", source.evidence_source_url));
    }
  }
  if (links.childElementCount) row.append(links);
  if (excerpt) row.append(el("blockquote", "reader-outline-excerpt", excerpt));
}

function outlinePreview(card, showSources) {
  const list = el("ol", "reader-outline-preview");
  for (const [index, step] of card.template.steps.entries()) {
    const item = el("li");
    item.append(el("strong", null, step.heading), el("p", null, step.prompt));
    if (showSources) appendOutlineSource(item, step, card.sources?.[index]);
    list.append(item);
  }
  return list;
}

function paperOutlinePreview(card, showSources) {
  const list = el("ol", "reader-paper-outline");
  const lists = [list];
  for (const [index, step] of card.template.steps.entries()) {
    const maxLevel = list.firstElementChild ? lists.length + 1 : 1;
    const level = Math.max(1, Math.min(step.level || 1, maxLevel));
    if (level > lists.length) {
      const details = el("details");
      const children = el("ol");
      details.append(el("summary", null, "查看小节"), children);
      lists.at(-1).lastElementChild.append(details);
      lists.push(children);
    }
    lists.length = level;
    const row = el("li");
    row.append(el("strong", null, [step.number, step.heading].filter(Boolean).join("  ")),
      el("p", null, step.prompt));
    appendOutlineSource(row, step, showSources ? card.sources?.[index] : undefined);
    lists.at(-1).append(row);
  }
  return list;
}

function sourceClipPreview(card) {
  return el("p", null, card.template.excerpt || "已关联原文块及出处。");
}

export function collectButton(label, id) {
  const action = button(label, "reader-action");
  action.dataset.collectBlock = id;
  action.setAttribute("aria-expanded", "false");
  return action;
}

export function screenshotLink(block, collectHint) {
  const image = el("img");
  image.loading = "lazy";
  image.decoding = "async";
  image.src = block.image_url;
  image.alt = block.title + "，论文第 " + block.page + " 页原文截图";
  if (block.kind === "figure") image.classList.add("reader-figure-image");
  const zoom = el("a", "reader-zoom");
  zoom.href = block.image_url;
  zoom.target = "_blank";
  zoom.rel = "noopener";
  zoom.title = "点击查看高清原文，" + collectHint;
  zoom.setAttribute("aria-label", "查看高清截图 · " + block.title);
  zoom.append(image);
  return zoom;
}

export function attachMaterialCollector(root, paper, api = request) {
  const sections = new Map((paper.sections || []).flatMap(section =>
    section.blocks.map(block => [block.block_id, section])));
  let active = null;

  function closePanel(restoreFocus) {
    if (!active) return;
    const {slot, trigger} = active;
    slot.replaceChildren();
    trigger?.setAttribute("aria-expanded", "false");
    active = null;
    if (restoreFocus) trigger?.focus({preventScroll:true});
  }

  function openPanel(id, trigger) {
    const section = sections.get(id);
    const block = section?.blocks.find(b => b.block_id === id);
    const slot = root.querySelector('[data-source-block="' + CSS.escape(id) + '"] [data-collection-slot]');
    if (!block || !slot) return;
    const sources = [block];
    const payload = {paper_id: paper.paper_id, type:"source_clip", block_id: id, source_block_ids:[id]};
    const label = [paper.paper_name, block.title, "第 " + block.page + " 页"].filter(Boolean).join(" · ");
    const url = sources[0].source_url;
    const source = url ? pdfLink(label + " ↗", url) : el("span", "reader-block-label", label);
    showPreview(slot, trigger, payload, "原文摘录", source, sourceClipPreview);
  }

  function openPaperOutline(trigger) {
    const scope = paper.paper_outline;
    const slot = root.querySelector("[data-paper-outline-slot]");
    if (!slot) return;
    if (!scope) {
      openOutline(trigger, "paper_outline", slot);
      return;
    }
    const source = pdfLink(paper.paper_name + " · 正文 " + scope.section_count + " 章 · PDF 目录 ↗", scope.source_url);
    showPreview(slot, trigger, {paper_id:paper.paper_id, type:"paper_outline"}, "全文写作提纲", source, paperOutlinePreview);
  }

  function openOutline(trigger, type, slot = root.querySelector("[data-outline-slot]")) {
    if (!slot || (type !== "outline" && type !== "paper_outline")) return;
    const source = el("span", "reader-block-label", paper.paper_name);
    const [title, render] = type === "outline"
      ? ["引言写作提纲", outlinePreview] : ["全文写作提纲", paperOutlinePreview];
    showPreview(slot, trigger, {paper_id:paper.paper_id, type}, title, source, render, true);
  }

  function showPreview(slot, trigger, payload, title, source, renderPreview, fromPaper = false) {
    if (active?.saving) return;
    if (active?.slot === slot && active.trigger === trigger) {
      closePanel(true);
      return;
    }
    closePanel(false);
    const state = {slot, trigger, saving:false};
    active = state;
    trigger?.setAttribute("aria-expanded", "true");

    const panel = el("section", "reader-collection");
    panel.dataset.collectType = payload.type;
    panel.setAttribute("aria-label", title + "预览");
    const head = el("div", "reader-panel-head");
    const meta = el("div");
    const heading = el("h3", null, title);
    heading.tabIndex = -1;
    meta.append(heading, source);
    const close = button("收起", "reader-link-button");
    close.onclick = () => closePanel(true);
    head.append(meta);
    const content = el("div", "reader-preview");
    content.setAttribute("aria-live", "polite");
    const notes = el("details", "reader-collection-note");
    const label = el("label", "reader-note-field", "收藏备注");
    const input = el("input");
    input.maxLength = 500;
    label.append(input);
    notes.append(el("summary", null, "添加备注"), label);
    const controls = el("div", "reader-save-row");
    const message = el("span", "reader-status");
    message.setAttribute("role", "status");
    const save = button("存入素材库", "primary");
    controls.append(save, close);
    head.append(controls);
    panel.append(head, message, content, notes);
    slot.replaceChildren(panel);

    let preview;
    async function load() {
      save.disabled = true;
      save.textContent = "存入素材库";
      message.replaceChildren();
      content.textContent = "正在载入预览…";
      try {
        const card = await api("/api/library/material-preview", payload);
        if (active !== state) return;
        heading.textContent = card.title;
        content.replaceChildren(renderPreview(card, fromPaper));
        preview = card;
        save.disabled = false;
      } catch (error) {
        if (active !== state) return;
        const retry = button("重新加载", "reader-link-button");
        retry.onclick = load;
        content.replaceChildren(el("p", "reader-error", error.message), retry);
      }
    }

    save.onclick = async () => {
      if (state.saving || save.disabled) return;
      state.saving = true;
      save.disabled = true;
      close.disabled = true;
      input.disabled = true;
      save.textContent = "正在保存…";
      message.textContent = "";
      let status;
      try {
        const selection = fromPaper ? {block_id:preview.block_id, source_block_ids:preview.source_block_ids} : {};
        const card = await api("/api/library/materials", {...payload, ...selection, note:input.value.trim()}, code => {status = code;});
        if (!card?.id) throw new Error("素材库未返回收藏编号，请重试。");
        window.dispatchEvent(new CustomEvent("material-collected", {detail:card}));
        if (active !== state) return;
        closePanel(false);
        const done = el("div", "reader-saved");
        done.setAttribute("role", "status");
        const title = status === 200 ? "已在素材库中" : "已存入素材库";
        done.append(el("strong", null, title), el("span", null, card.title));
        const link = el("a", null, "查看这张素材");
        link.href = "#library?saved=" + encodeURIComponent(card.id);
        done.append(link);
        if (fromPaper) {
          const write = button("在写作台使用", "reader-action");
          write.onclick = () => {
            write.disabled = true;
            const apply = () => {
              window.dispatchEvent(new CustomEvent("apply-writing-material", {detail:card}));
              write.disabled = false;
            };
            if (location.hash === "#write") apply();
            else {
              window.addEventListener("hashchange", apply, {once:true});
              location.hash = "#write";
            }
          };
          done.append(write);
        }
        slot.replaceChildren(done);
        link.focus({preventScroll:true});
        done.scrollIntoView({block:"nearest"});
      } catch (error) {
        if (active !== state) return;
        state.saving = false;
        close.disabled = false;
        input.disabled = false;
        if (fromPaper && error.code === "structure_changed") {
          save.textContent = "存入素材库";
          const refresh = button("重新加载预览", "reader-link-button");
          refresh.onclick = load;
          message.replaceChildren(error.message, " ", refresh);
          return;
        }
        save.disabled = false;
        save.textContent = "重试保存";
        message.textContent = error.message;
      }
    };
    load();
    heading.focus({preventScroll:true});
    heading.scrollIntoView({block:"nearest"});
  }

  function click(event) {
    const outline = event.target.closest("[data-collect-outline]");
    if (outline) { openOutline(outline, outline.dataset.collectOutline); return; }
    const paperAction = event.target.closest("[data-collect-paper]");
    if (paperAction) { openPaperOutline(paperAction); return; }
    const action = event.target.closest("[data-collect-block]");
    if (action) openPanel(action.dataset.collectBlock, action);
  }
  function context(event) {
    const image = event.target.closest("[data-source-image]");
    const id = image?.closest("[data-source-block]")?.dataset.sourceBlock;
    const section = sections.get(id);
    const block = section?.blocks.find(b => b.block_id === id);
    if (!block || event.target.closest(".reader-pdf-link")) return;
    event.preventDefault();
    const trigger = image.querySelector(".reader-zoom") || image.closest("[data-source-block]").querySelector("[data-collect-block]");
    openPanel(id, trigger);
  }
  function keydown(event) {
    if (event.key === "Escape" && !event.defaultPrevented && active && !active.saving && !root.hidden && root.contains(event.target)) {
      event.preventDefault();
      closePanel(true);
    }
  }
  root.addEventListener("click", click);
  root.addEventListener("contextmenu", context);
  root.addEventListener("keydown", keydown);
  return () => {
    closePanel(false);
    root.removeEventListener("click", click);
    root.removeEventListener("contextmenu", context);
    root.removeEventListener("keydown", keydown);
  };
}
