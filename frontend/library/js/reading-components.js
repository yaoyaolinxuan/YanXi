import {button, el, pdfLink} from "./reader.js";

const origins = {seed: "项目预置", reading: "阅读摘选", extracted: "论文提取"};
const space = /[\p{White_Space}\u001c-\u001f]/u;
const compact = text => text.normalize("NFKC").replace(/\u00ad/g, "").replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ").replace(/^ | $/g, "");

function sourceLink(label, url) {
  const link = el("a", null, label);
  link.href = url;
  return link;
}

function excerptRange(text, excerpt) {
  if (!excerpt?.trim()) return null;
  const start = text.indexOf(excerpt);
  if (start !== -1) return [start, start + excerpt.length];
  const search = compact(excerpt);
  if (!search) return null;
  const spans = [];
  let normalized = "";
  for (const part of text.matchAll(/\P{M}\p{M}*|\p{M}+/gu)) {
    const [segment] = part;
    const end = part.index + segment.length;
    for (const char of segment.normalize("NFKC").replace(/\u00ad/g, "")) {
      if (space.test(char)) {
        if (normalized.endsWith(" ")) spans[spans.length - 1][1] = end;
        else {
          normalized += " ";
          spans.push([part.index, end]);
        }
      } else {
        normalized += char;
        for (let i = 0; i < char.length; i++) spans.push([part.index, end]);
      }
    }
  }
  for (let offset = normalized.indexOf(search); offset !== -1; offset = normalized.indexOf(search, offset + 1)) {
    const from = spans[offset][0];
    const to = spans[offset + search.length - 1][1];
    if (compact(text.slice(from, to)) === search) return [from, to];
  }
  return null;
}

export async function locateComponentExcerpt({api, paperId, componentId, documentId, page, requestedPage, text, status, isCurrent}) {
  status.textContent = "正在定位组件原文…";
  try {
    const card = await api("/api/library/components/" + encodeURIComponent(componentId));
    if (!isCurrent()) return;
    const refs = (card.source_refs || []).filter(ref => (ref.paper_id || card.paper_id) === paperId &&
      ref.page === requestedPage && ref.excerpt);
    const ref = refs.find(ref => ref.document_id === documentId) || refs[0];
    if (!ref) {
      status.textContent = "找不到该组件在本页的原文摘录。";
      return;
    }
    const range = ref.document_id === documentId && requestedPage === page.page && excerptRange(page.text || "", ref.excerpt);
    if (!range) {
      status.textContent = "已保存的原文摘录";
      if (ref.source_url) status.append(" · ", pdfLink("查看摘录所在的 PDF 原件 ↗", ref.source_url));
      status.append(el("blockquote", "reading-method-excerpt", ref.excerpt));
      return;
    }
    const [start, end] = range;
    const mark = el("mark", "reading-method-highlight", page.text.slice(start, end));
    mark.tabIndex = -1;
    text.replaceChildren(page.text.slice(0, start), mark, page.text.slice(end));
    status.textContent = "已标出组件原文 · " + card.name;
    mark.focus({preventScroll: true});
    mark.scrollIntoView({block: "center"});
  } catch (error) {
    if (isCurrent()) status.textContent = error.message;
  }
}

function markedExcerpt(text) {
  const selection = window.getSelection();
  if (!selection?.rangeCount || selection.isCollapsed) return "";
  const range = selection.getRangeAt(0);
  if (!text.contains(range.startContainer) || !text.contains(range.endContainer)) return "";
  return range.toString().trim();
}

function editFields(draft, labels) {
  const fields = el("div", "reading-method-fields");
  function field(label, input, limit, value) {
    input.required = true;
    input.maxLength = limit;
    input.value = value;
    const wrapper = el("label", "field", label);
    wrapper.append(input);
    fields.append(wrapper);
    return input;
  }
  const name = field("组件名称", el("input"), 120, draft.name);
  const procedure = field("方法说明", el("textarea"), 2000, draft.procedure);
  procedure.rows = 3;
  const group = el("fieldset", "reading-method-tags");
  group.append(el("legend", null, "方法标签"));
  const tags = Object.keys({...Object.fromEntries(draft.tags.map(tag => [tag, tag])), ...labels}).map(tag => {
    const choice = el("input");
    choice.type = "checkbox";
    choice.value = tag;
    choice.checked = draft.tags.includes(tag);
    const label = el("label");
    label.append(choice, labels[tag] || tag);
    group.append(label);
    return choice;
  });
  if (tags.length) fields.append(group);
  return {
    fields, name, field,
    values() {
      return {name: name.value.trim(), procedure: procedure.value.trim(),
        tags: tags.filter(choice => choice.checked).map(choice => choice.value)};
    },
    invalid() {
      for (const input of [name, procedure]) {
        input.setCustomValidity(input.value.trim() ? "" : "请填写此字段。");
        if (!input.validity.valid) return input;
      }
      return null;
    },
  };
}

function tagNames(tags, labels) {
  return tags.map(tag => labels[tag] || tag).join(" · ");
}

function dialog(title, id) {
  const root = el("dialog", "reading-method-dialog");
  const head = el("div", "reading-method-head");
  const heading = el("h2", null, title);
  heading.id = id;
  root.setAttribute("aria-labelledby", id);
  const close = button("关闭", "reader-action");
  close.onclick = () => root.close();
  head.append(heading, close);
  root.append(head);
  return root;
}

export function mountReadingComponents({api, paperId, trigger, route, openText, repeatSource, root}) {
  const paperApi = "/api/library/papers/" + encodeURIComponent(paperId);
  const picker = dialog("选取方法组件", "reading-method-picker-title");
  const manual = dialog("从原文创建方法组件", "reading-method-manual-title");
  root.append(picker, manual);
  const selectText = button("从本页划选原文", "reader-action");
  selectText.onclick = () => { picker.close(); openText(); };
  const skipToSaved = button("本篇已入库", "reader-action");
  skipToSaved.hidden = true;
  const tools = el("div", "reading-method-tools");
  tools.append(selectText, skipToSaved);
  const body = el("div", "reading-method-body");
  const footer = el("div", "reading-method-footer");
  const feedback = el("div", "reading-method-feedback");
  feedback.setAttribute("role", "status");
  const count = el("span", "hint");
  const save = button("存入组件库");
  const use = button("带入组合", "primary");
  footer.append(count, save, use);
  picker.append(tools, body, feedback, footer);
  let tagLabels;
  let loading = null;
  let candidates = [];
  let cards = [];
  let candidateDocument;
  let busy = false;
  let pickerVersion = 0;
  const drafts = new Map();
  const selected = new Set();

  function closeDialogs() {
    if (picker.open) picker.close();
    if (manual.open) manual.close();
  }

  function pick(list) {
    closeDialogs();
    window.dispatchEvent(new CustomEvent("pick-reading-components", {detail: {cards: list}}));
    location.hash = "#components";
  }

  function libraryLink(id) {
    return sourceLink("查看组件库", "#components?" + new URLSearchParams({saved: id}));
  }

  async function labels() {
    tagLabels ||= await api("/api/library/component-tags");
    return tagLabels;
  }

  const key = (documentId, source) => JSON.stringify([documentId, source.page, compact(source.excerpt)]);
  const candidateKey = candidate => key(candidateDocument, candidate);

  function selection() {
    return {
      chosenDrafts: candidates.filter(candidate => drafts.get(candidateKey(candidate))?.checked),
      chosenCards: cards.filter(card => selected.has(card.id)),
    };
  }

  function updateActions() {
    const {chosenDrafts, chosenCards} = selection();
    count.textContent = "已选 " + (chosenDrafts.length + chosenCards.length) + " 个";
    save.disabled = busy || !chosenDrafts.length;
    use.disabled = busy || (!chosenDrafts.length && !chosenCards.length);
    use.textContent = chosenDrafts.length ? "保存并带入组合" : "带入组合";
  }

  function followSource(link) {
    if (!link.getAttribute("href").startsWith("#source?")) return;
    link.addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (picker.open) picker.close();
      if (link.hash === location.hash) {
        event.preventDefault();
        repeatSource(new URLSearchParams(link.hash.split("?")[1]));
      }
    });
  }

  function choice(name, checked, changed) {
    const label = el("label", "reading-method-choice");
    const check = el("input");
    const title = el("strong", null, name);
    check.type = "checkbox";
    check.checked = checked;
    check.onchange = () => { changed(check.checked); updateActions(); };
    label.append(check, title);
    return {label, title};
  }

  function details(row, description, tags) {
    const procedure = el("p", "reading-method-description", description);
    const chips = el("p", "reading-method-tag-list", tagNames(tags, tagLabels || {}));
    row.append(procedure, chips);
    return {procedure, chips};
  }

  function source(row, label, url, excerpt) {
    const link = sourceLink(label, url);
    followSource(link);
    row.append(link);
    if (excerpt) row.append(el("blockquote", "reading-method-excerpt", excerpt));
  }

  function candidateRow(candidate) {
    const id = candidateKey(candidate);
    const draft = drafts.get(id) || {...candidate, checked: false};
    drafts.set(id, draft);
    const row = el("article", "reading-method-row");
    const top = el("div", "reading-method-row-head");
    const {label, title} = choice(draft.name, draft.checked, checked => { draft.checked = checked; });
    const edit = button("编辑", "reader-action");
    edit.setAttribute("aria-expanded", "false");
    top.append(label, edit);
    row.append(top);
    const {procedure, chips} = details(row, draft.procedure, draft.tags);
    source(row, "第 " + candidate.page + " 页原文", route({page: candidate.page, display: "text"}), candidate.excerpt);
    const editor = editFields(draft, tagLabels || {});
    const {fields} = editor;
    fields.hidden = true;
    draft.editor = editor;
    fields.oninput = () => {
      Object.assign(draft, editor.values());
      title.textContent = draft.name || "未命名组件";
      procedure.textContent = draft.procedure;
      chips.textContent = tagNames(draft.tags, tagLabels || {});
    };
    edit.onclick = () => {
      fields.hidden = !fields.hidden;
      edit.setAttribute("aria-expanded", String(!fields.hidden));
      edit.textContent = fields.hidden ? "编辑" : "收起编辑";
      if (!fields.hidden) editor.name.focus();
    };
    draft.showEditor = () => { if (fields.hidden) edit.click(); };
    row.append(fields);
    return row;
  }

  function savedRow(card) {
    const row = el("article", "reading-method-row");
    const top = el("div", "reading-method-row-head");
    const {label} = choice(card.name, selected.has(card.id), checked => {
      if (checked) selected.add(card.id);
      else selected.delete(card.id);
    });
    top.append(label, el("span", "reading-method-origin", origins[card.provenance || card.origin] || "已入库"));
    row.append(top);
    details(row, card.procedure, card.tags);
    const refs = (card.source_refs || []).filter(ref => ref.reader_url && ref.page);
    for (const ref of refs) {
      source(row, "第 " + ref.page + " 页原文", ref.reader_url.replace(/^\/#/, "#"), ref.excerpt);
    }
    if (!refs.length) source(row, "查看论文出处", route({view: "record"}));
    return row;
  }

  function render() {
    const known = new Set(cards.flatMap(card => (card.source_refs || []).filter(ref => ref.excerpt)
      .map(ref => key(ref.document_id, ref))));
    candidates = candidates.filter(candidate => !known.has(candidateKey(candidate)));
    const proposed = el("section", "reading-method-group");
    proposed.append(el("h3", null, "从原文识别的方法"));
    proposed.append(...(candidates.length ? candidates.map(candidateRow)
      : [el("p", "hint", "暂无方法候选。可以从本页原文划选一段创建组件。")]));
    const saved = el("section", "reading-method-group");
    const savedTitle = el("h3", null, "本篇已入库");
    savedTitle.tabIndex = -1;
    saved.append(savedTitle);
    saved.append(...(cards.length ? cards.map(savedRow) : [el("p", "hint", "本篇暂无已入库的组件。")]));
    skipToSaved.hidden = !cards.length;
    skipToSaved.onclick = () => {
      savedTitle.focus({preventScroll: true});
      savedTitle.scrollIntoView({block: "center"});
    };
    body.replaceChildren(proposed, saved);
    updateActions();
  }

  function loadPicker() {
    if (loading) return loading;
    body.replaceChildren(el("p", "hint", "正在读取本篇方法组件…"));
    feedback.replaceChildren();
    candidates = [];
    cards = [];
    skipToSaved.hidden = true;
    updateActions();
    loading = Promise.allSettled([
      api(paperApi + "/component-candidates"),
      api("/api/library/components?" + new URLSearchParams({paper_id: paperId})),
      labels(),
    ]).then(([candidateResult, cardResult, tagResult]) => {
      if (candidateResult.status === "fulfilled") {
        candidateDocument = candidateResult.value.document_id;
        candidates = candidateResult.value.candidates;
      }
      if (cardResult.status === "fulfilled") cards = cardResult.value;
      render();
      if ([candidateResult, cardResult, tagResult].some(result => result.status === "rejected")) {
        const retry = button("重试", "reader-action");
        retry.onclick = loadPicker;
        feedback.replaceChildren("部分方法组件信息加载失败。 ", retry);
      }
    }).finally(() => { loading = null; });
    return loading;
  }

  async function saveChosen(combine) {
    const version = pickerVersion;
    const {chosenDrafts, chosenCards} = selection();
    for (const candidate of chosenDrafts) {
      const draft = drafts.get(candidateKey(candidate));
      const invalid = draft.editor.invalid();
      if (invalid) {
        draft.showEditor();
        invalid.reportValidity();
        return;
      }
    }
    if (!chosenDrafts.length) {
      if (combine && chosenCards.length) pick(chosenCards);
      return;
    }
    busy = true;
    body.inert = true;
    selectText.disabled = true;
    updateActions();
    feedback.textContent = "正在保存…";
    const saved = [];
    const failures = [];
    for (const candidate of chosenDrafts) {
      const draft = drafts.get(candidateKey(candidate));
      try {
        const card = await api(paperApi + "/components", {document_id: candidateDocument, page: candidate.page,
          excerpt: candidate.excerpt, ...draft.editor.values()});
        drafts.delete(candidateKey(candidate));
        selected.add(card.id);
        saved.push(card);
      } catch (error) { failures.push(draft.name + " · " + error.message); }
    }
    const updated = new Map([...cards, ...saved].map(card => [card.id, card]));
    cards = [...updated.values()];
    busy = false;
    body.inert = false;
    selectText.disabled = false;
    if (combine && !failures.length && picker.open && pickerVersion === version) {
      pick([...new Map([...chosenCards, ...saved].map(card => [card.id, card])).values()]);
      return;
    }
    render();
    feedback.textContent = [saved.length ? "已保存 " + saved.length + " 个组件。" : "", ...failures].filter(Boolean).join(" ");
    if (saved.length) {
      const openLibrary = libraryLink(saved[0].id);
      openLibrary.onclick = () => picker.close();
      feedback.append(" ", openLibrary);
    }
    if (picker.open) feedback.scrollIntoView({block: "nearest"});
  }

  trigger.onclick = () => {
    if (picker.open) return;
    pickerVersion++;
    picker.showModal();
    if (!busy) void loadPicker();
  };
  save.onclick = () => saveChosen(false);
  use.onclick = () => saveChosen(true);

  function attachSelection({page, text, controls, documentId}) {
    const add = button("从选中文本创建组件", "reader-action");
    const hint = el("p", "hint reading-method-select-hint", "在下方划选原文，再创建方法组件。");
    const status = el("span", "reader-status");
    status.setAttribute("role", "status");
    add.onpointerdown = event => { if (markedExcerpt(text)) event.preventDefault(); };
    add.onclick = async () => {
      const excerpt = markedExcerpt(text);
      if (!excerpt) {
        status.textContent = "请先划选下方的一段原文。";
        return;
      }
      if ([...compact(excerpt).replace(/ /g, "")].length < 12 || excerpt.length > 4000) {
        status.textContent = "请划选 12 至 4000 个字符的原文摘录。";
        return;
      }
      status.textContent = "";
      const form = el("form", "reading-method-form");
      form.noValidate = true;
      const feedback = el("p", "reading-method-feedback", "正在载入方法标签…");
      feedback.setAttribute("role", "status");
      manual.querySelector("form")?.remove();
      form.append(feedback);
      manual.append(form);
      manual.showModal();
      let tags = {};
      try {
        tags = await labels();
        feedback.textContent = "";
      }
      catch { feedback.textContent = "方法标签加载失败。可关闭后重试，也可以直接保存。"; }
      if (!manual.open || !form.isConnected) return;
      const editor = editFields({name: "", procedure: "", tags: []}, tags);
      const excerptField = editor.field("原文摘录 · 第 " + page.page + " 页", el("textarea"), 4000, excerpt);
      excerptField.rows = 4;
      excerptField.lang = "en";
      const actions = el("div", "reading-method-footer");
      const keep = el("button", null, "保存到组件库");
      const combine = el("button", "primary", "保存并带入组合");
      keep.type = combine.type = "submit";
      actions.append(keep, combine);
      form.prepend(editor.fields);
      form.append(actions);
      editor.name.focus();
      form.onsubmit = async event => {
        event.preventDefault();
        const invalid = editor.invalid();
        if (invalid) { invalid.reportValidity(); return; }
        const original = excerptField.value.trim();
        if ([...compact(original).replace(/ /g, "")].length < 12 || original.length > 4000 || !excerptRange(page.text, original)) {
          feedback.textContent = "请填写与本页原文一致、至少 12 个字符的摘录。";
          excerptField.focus();
          return;
        }
        keep.disabled = combine.disabled = true;
        feedback.textContent = "正在保存…";
        try {
          let existing = false;
          const card = await api(paperApi + "/components", {document_id: documentId, page: page.page,
            excerpt: original, ...editor.values()}, code => { existing = code === 200; });
          selected.add(card.id);
          if (event.submitter === combine && manual.open && form.isConnected) pick([card]);
          else {
            if (form.isConnected) manual.close();
            const original = sourceLink("定位原文", route({page: page.page, display: "text", component: card.id}));
            followSource(original);
            status.replaceChildren(existing ? "这段原文已入库 · " : "已保存 · ", libraryLink(card.id), " · ", original);
          }
        } catch (error) { feedback.textContent = error.message; }
        finally { keep.disabled = combine.disabled = false; }
      };
    };
    controls.after(hint);
    controls.append(add, status);
    return add;
  }

  return {attachSelection, close: closeDialogs};
}
