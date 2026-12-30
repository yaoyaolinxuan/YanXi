import {attachMaterialCollector, button, el, pdfLink, request} from "./reader.js";
import {enableFigureCrop, showFigureGallery} from "./figure-gallery.js";
import {locateComponentExcerpt, mountReadingComponents} from "./reading-components.js";
import {recordPaperActivity} from "/reading/research.js";


function link(text, href, className) {
  const anchor = el("a", className, text);
  anchor.href = href;
  return anchor;
}

function readingRoute(paperId, params = {}) {
  const current = new URLSearchParams(location.hash.split("?")[1]);
  const next = new URLSearchParams({paper: paperId, mode: "original", ...params});
  // Retain the return path while paging, copying, cropping or browsing figures.
  // A paragraph rectangle belongs to the initial jump, never to a different page.
  if (current.get("paper") === paperId && current.get("from") === "detail") {
    next.set("from", "detail");
    for (const key of ["edition", "resume"]) {
      if (current.has(key)) next.set(key, current.get(key));
    }
  }
  return "#source?" + next;
}

function locationBox(params, page) {
  if (params.get("page") !== String(page) || !/^p\d+-b\d+$/.test(params.get("at") || "")) return;
  const values = (params.get("rect") || "").split(",").map(Number);
  if (values.length !== 4 || !values.every(v => Number.isFinite(v) && v >= 0 && v <= 1)) return;
  const [x, y, right, bottom] = values;
  if (x < right && y < bottom) return {x, y, right, bottom};
}

function sectionName(section) {
  return [section.number, section.title].filter(Boolean).join(" ");
}

function renderContents(sections, paperId) {
  const details = el("details", "full-reader-contents");
  details.open = window.matchMedia("(min-width: 1051px)").matches;
  details.append(el("summary", null, "全文目录"));
  const list = el("ol", "full-reader-contents-list");
  const headingLinks = new Map();
  for (const section of sections) {
    const item = el("li");
    item.style.setProperty("--heading-indent", Math.max(0, (section.level || 1) - 1));
    const target = section.id ? {section: section.id} : {page: section.page};
    const anchor = link("", readingRoute(paperId, target));
    anchor.lang = "en";
    anchor.append(el("span", null, sectionName(section)), el("small", null, section.page));
    item.append(anchor);
    list.append(item);
    headingLinks.set(section, anchor);
  }
  details.append(list);
  return {details, list, headingLinks};
}

function pager(paperId, page, pageCount, display, withJump) {
  const group = el("div", "full-reader-pager");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "PDF 页码");
  const pageLink = (text, destination) => {
    if (destination < 1 || destination > pageCount) {
      const disabled = button(text, "full-reader-turn");
      disabled.disabled = true;
      return disabled;
    }
    const params = display === "text" ? {page: destination, display} : {page: destination};
    return link(text, readingRoute(paperId, params), "full-reader-turn");
  };
  group.append(pageLink("上一页", page - 1));
  if (withJump) {
    const form = el("form", "full-reader-jump-form");
    const input = el("input");
    input.type = "number";
    input.min = 1;
    input.max = pageCount;
    input.required = true;
    input.value = page;
    input.setAttribute("aria-label", "跳转到 PDF 页码");
    const go = el("button", "full-reader-turn", "跳转");
    go.type = "submit";
    form.onsubmit = event => {
      event.preventDefault();
      const params = display === "text" ? {page: input.value, display} : {page: input.value};
      location.hash = readingRoute(paperId, params);
    };
    form.append(input, el("span", null, "/ " + pageCount), go);
    group.append(form);
  } else {
    group.append(el("span", "full-reader-page-position", page + " / " + pageCount));
  }
  group.append(pageLink("下一页", page + 1));
  return group;
}

function pageImage(page, section, cropOptions, box) {
  const figure = el("figure", "full-reader-original");
  if (!cropOptions) figure.dataset.sourceImage = "";
  const anchor = pdfLink("", page.image_url);
  anchor.className = "reader-zoom full-reader-image-link";
  anchor.setAttribute("aria-label", "放大 PDF 第 " + page.page + " 页原图");
  const image = el("img", "full-reader-image");
  image.alt = "论文原版，第 " + page.page + " 页";
  image.width = page.width;
  image.height = page.height;
  image.decoding = "async";
  image.src = page.image_url;
  anchor.append(image);
  if (box) {
    const marker = el("span", "full-reader-position");
    marker.style.inset = [box.y, 1 - box.right, 1 - box.bottom, box.x].map(n => n * 100 + "%").join(" ");
    marker.setAttribute("aria-hidden", "true");
    anchor.append(marker);
  } else if (Number.isFinite(section?.offset) && section.offset >= 0 && section.offset <= 1) {
    const marker = el("span", "full-reader-section-marker");
    marker.style.top = "clamp(0%, " + section.offset * 100 + "%, calc(100% - 22px))";
    marker.setAttribute("aria-hidden", "true");
    anchor.append(marker);
  }
  const error = el("div", "full-reader-image-error", "页面图像加载失败。");
  error.hidden = true;
  const retry = button("重试", "reader-link-button");
  retry.onclick = () => { error.hidden = true; anchor.hidden = false; image.src = page.image_url; };
  error.append(retry);
  image.onerror = () => { anchor.hidden = true; error.hidden = false; };
  if (cropOptions) {
    const canvas = el("div", "full-reader-image-link figure-crop-canvas");
    canvas.append(image);
    enableFigureCrop({...cropOptions, page: page.page, image, canvas});
    figure.append(canvas, error);
    image.onerror = () => { canvas.hidden = true; error.hidden = false; };
    retry.onclick = () => { error.hidden = true; canvas.hidden = false; image.src = page.image_url; };
  } else {
    figure.append(anchor, error);
  }
  return figure;
}

function pageText(page, {methods, documentId}) {
  const wrapper = el("div", "full-reader-text-view");
  const text = el("pre", "full-reader-text", page.text || "这一页没有可提取的文字，可切换到原版页面查看。");
  text.lang = page.text ? "en" : "zh-CN";
  const sourceStatus = el("div", "reading-method-source-status");
  sourceStatus.setAttribute("role", "status");
  let selectionAction;
  if (page.text) {
    const controls = el("div", "full-reader-copy-row");
    const status = el("span", "reader-status");
    status.setAttribute("role", "status");
    const copy = button("复制本页原文", "reader-action");
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(page.text);
        status.textContent = "已复制";
      } catch {
        const range = document.createRange();
        range.selectNodeContents(text);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        status.textContent = "已选中原文，可手动复制。";
      }
    };
    controls.append(copy, status);
    wrapper.append(controls);
    selectionAction = methods.attachSelection({page, documentId, text, controls});
  }
  wrapper.append(sourceStatus, text);
  return {wrapper, text, sourceStatus, selectionAction};
}

function mountBasicReader(root, paper) {
  const titleArea = el("div", "reader-title-area");
  const slot = el("div", "reader-state-slot");
  slot.dataset.paperStatus = paper.paper_id;
  titleArea.append(el("div", "reader-breadcrumb"), el("h1"), el("p", "reader-paper-title"), slot);
  root.replaceChildren(titleArea, el("div", "reader-paper"));
}

export async function mountFullReader(root, catalogPaper, {mountQuestions, api = request} = {}) {
  root.textContent = "正在载入论文全文…";
  const paper = {
    paper_id: catalogPaper.id, paper_name: catalogPaper.short_name || catalogPaper.title,
    title: catalogPaper.title, sections: [],
  };
  mountBasicReader(root, paper);
  root.classList.add("paper-reader", "full-reader");

  const paperId = paper.paper_id;
  const heading = root.querySelector("h1");
  const titleArea = root.querySelector(".reader-title-area");
  const breadcrumb = titleArea.querySelector(".reader-breadcrumb");
  const venue = el("span", "full-reader-venue", catalogPaper.venue || "");
  const back = link("← 返回论文详情", "#source?" + new URLSearchParams({mode:"reading", paper:paperId}), "full-reader-back");
  const context = el("div", "full-reader-context");
  const position = el("span", "full-reader-context-page");
  position.setAttribute("role", "status");
  const jumpToMark = button("回到精读标记", "reader-link-button");
  jumpToMark.hidden = true;
  context.append(back, position, jumpToMark);
  root.prepend(context);
  breadcrumb.replaceChildren(venue);
  heading.textContent = paper.title;
  heading.lang = "en";
  const overview = titleArea.querySelector(".reader-paper-title");
  overview.className = "full-reader-overview";
  overview.lang = "zh-CN";
  overview.textContent = "";
  const authors = el("p", "full-reader-authors");
  authors.lang = "en";
  heading.after(authors);
  const meta = el("div", "full-reader-meta");
  meta.append(titleArea.querySelector("[data-paper-status]"));
  titleArea.append(meta);

  const content = root.querySelector(".reader-paper");
  const components = el("section", "full-reader-components");
  components.setAttribute("aria-label", "论文可复用组件");
  const componentArea = el("div");
  componentArea.append(components);
  const toolActions = new Map();
  const use = (tool, label, text, action) => {
    toolActions.set(tool, action);
    action.classList.add("full-reader-component");
    action.setAttribute("aria-label", label);
    action.append(el("strong", null, label), el("span", null, text));
    if (action.hash) action.onclick = event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || action.hash !== location.hash) return;
      event.preventDefault();
      void show(new URLSearchParams(action.hash.split("?")[1]));
    };
    components.append(action);
  };
  const useOutline = (type, label, text) => {
    const action = button("");
    action.dataset.collectOutline = type;
    action.setAttribute("aria-expanded", "false");
    use(type, label, text, action);
  };
  useOutline("outline", "用这个结构开篇", "查看引言写作步骤及出处");
  useOutline("paper_outline", "按全文结构建提纲", "逐节查看全文写作提纲");
  use("figures", "套用此图版式", "浏览本论文插图，选择一张图提取",
    link("", readingRoute(paperId, {figures: 1})));
  const methodTrigger = button("");
  methodTrigger.setAttribute("aria-haspopup", "dialog");
  use("methods", "提取方法组件", "选取候选方法或从原文划选", methodTrigger);

  let detachOutlines;
  if (components.querySelector("[data-collect-outline]")) {
    const outlineSlot = el("div", "reader-paper-outline-slot");
    outlineSlot.dataset.outlineSlot = "";
    componentArea.append(outlineSlot);
    detachOutlines = attachMaterialCollector(componentArea, paper, api);
  }

  const documentView = el("section", "full-reader-document");
  documentView.setAttribute("aria-label", "论文全文");
  const documentPage = el("article", "full-reader-page");
  const documentStatus = el("div", "full-reader-status");
  documentStatus.setAttribute("role", "status");
  documentView.append(documentStatus, documentPage);
  const galleryView = el("section", "figure-gallery");
  galleryView.hidden = true;
  galleryView.setAttribute("aria-label", "论文图集");
  content.prepend(componentArea);
  content.append(documentView, galleryView);

  let loadManifest;
  let manifest;
  let contents;
  let sectionsById;
  let detachPage;
  let currentPage = 1;
  let viewVersion = 0;
  let originMark;
  const centerMark = marker => marker.scrollIntoView({block:"center", behavior:"instant"});
  jumpToMark.onclick = () => {
    const marker = documentPage.querySelector(".full-reader-position");
    if (marker) centerMark(marker);
    else if (originMark) location.hash = "#source?" + originMark;
  };
  const methods = mountReadingComponents({api, paperId, trigger: methodTrigger, root: componentArea,
    route: params => readingRoute(paperId, params), repeatSource: show,
    openText() {
      const next = {page: currentPage, display: "text", select: "1"};
      const hash = readingRoute(paperId, next);
      if (location.hash === hash) void show(new URLSearchParams(next));
      else location.hash = hash;
    },
  });

  function load() {
    if (!loadManifest) {
      loadManifest = api("/api/library/papers/" + encodeURIComponent(paperId) + "/fulltext").then(data => {
        if (!data.pages?.length) throw Error("暂无论文原页。");
        const sections = data.sections || [];
        manifest = data;
        sectionsById = new Map(sections.flatMap(section => {
          const id = section.id || (section.number && "section-" + section.number);
          return id ? [[id, section]] : [];
        }));
        heading.textContent = data.title || paper.title;
        venue.textContent = data.venue || venue.textContent;
        overview.textContent = data.summary_zh || "";
        authors.textContent = (data.authors || []).join(" · ");
        if (data.pdf_url) meta.append(pdfLink("查看原始 PDF ↗", data.pdf_url));
        if (data.source?.url) meta.append(pdfLink("查看论文来源 ↗", data.source.url));
        if (data.source?.kind === "upload" && data.source.filename) {
          meta.append(el("span", "full-reader-import-source", "本地导入 · " + data.source.filename));
        }
        if (sections.length) {
          contents = renderContents(sections, paperId);
          documentView.insertBefore(contents.details, documentPage);
        }
      }).catch(error => { loadManifest = null; throw error; });
    }
    return loadManifest;
  }

  function renderPage(params, isCurrent) {
    const fromDetail = params.get("from") === "detail";
    const changed = fromDetail && params.has("edition") && params.get("edition") !== manifest.document_id;
    if (changed) {
      // Drop a stale bookmark once. All page controls must now use the new PDF.
      for (const key of ["at", "rect", "page", "section", "resume"]) params.delete(key);
      params.set("edition", manifest.document_id);
      history.replaceState(null, "", "#source?" + params);
    }
    const section = sectionsById.get(params.get("section"));
    const scope = params.get("resume");
    const memoryKey = fromDetail && !changed && /^[0-9a-f]{64}$/.test(scope || "") && "yanxi.pdf.v1." + scope;
    let requested = changed ? null : params.get("page");
    if (!requested && !section && memoryKey) {
      try { requested = localStorage.getItem(memoryKey); } catch { /* Private browsing. */ }
    }
    const requestedPage = section?.page ?? (/^\d+$/.test(requested || "") ? Number(requested) : 1);
    const boundedPage = Math.min(manifest.page_count, Math.max(1, requestedPage));
    const page = manifest.pages.find(entry => entry.page === boundedPage) || manifest.pages[0];
    currentPage = page.page;
    if (memoryKey) {
      try { localStorage.setItem(memoryKey, String(page.page)); } catch { /* Page navigation still works. */ }
    }
    const box = !changed && !section && locationBox(params, page.page);
    if (box) originMark = params.toString();
    if (!fromDetail || changed) originMark = null;
    if (!originMark && fromDetail && history.state?.fulltextMark) {
      const saved = new URLSearchParams(history.state.fulltextMark);
      if (saved.get("paper") === paperId && saved.get("edition") === manifest.document_id &&
          saved.get("mode") === "original" && locationBox(saved, Number(saved.get("page")))) {
        originMark = saved.toString();
      }
    }
    if (originMark && originMark !== history.state?.fulltextMark) {
      history.replaceState({...history.state, fulltextMark:originMark}, "");
    }
    jumpToMark.hidden = !originMark;
    position.textContent = (changed ? "全文版本已更新 · " : "") + "第 " + currentPage + " / " + manifest.page_count + " 页";
    const crop = params.get("crop") === "1";
    const display = !crop && params.get("display") === "text" ? "text" : "image";
    const target = section?.id ? {section: section.id} : {page: page.page};
    const title = el("h2", "full-reader-page-heading", section ? sectionName(section) : "第 " + page.page + " 页");
    title.tabIndex = -1;
    if (section) title.lang = "en";
    const blockId = "page-" + page.page;
    const head = el("div", "full-reader-page-head");
    const actions = el("div", "full-reader-page-actions");
    const toggle = (label, mode) => {
      const destination = mode === "text" ? {...target, display: "text"} : target;
      const action = link(label, readingRoute(paperId, destination), "full-reader-mode");
      if (display === mode) action.setAttribute("aria-current", "page");
      return action;
    };
    const modes = el("div", "full-reader-modes");
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "原文显示方式");
    modes.append(toggle("原版页面", "image"), toggle("可复制原文", "text"));
    const sectionAction = button("收藏本页原文", "reader-action");
    sectionAction.dataset.collectBlock = blockId;
    sectionAction.setAttribute("aria-expanded", "false");
    const pageTools = el("div", "full-reader-page-tools");
    if (!crop) pageTools.append(link("框选本页图片", readingRoute(paperId, {page: page.page, crop: 1}), "reader-action"));
    pageTools.append(sectionAction);
    actions.append(modes, pageTools);
    head.append(title, pager(paperId, page.page, manifest.page_count, display, true), actions);

    const original = el("div", "full-reader-page-body");
    original.dataset.sourceBlock = blockId;
    const slot = el("div", "reader-collection-slot");
    slot.dataset.collectionSlot = "";
    original.append(head, slot);
    let cropOptions;
    if (crop) {
      const toolbar = el("div", "figure-crop-toolbar");
      original.append(toolbar);
      cropOptions = {api, paperId, toolbar, isCurrent, route: destination => readingRoute(paperId, destination)};
    }
    const copyable = display === "text" ? pageText(page, {methods, documentId: manifest.document_id}) : null;
    original.append(copyable?.wrapper || pageImage(page, section, cropOptions, box));
    const footer = el("div", "full-reader-page-footer");
    footer.append(pager(paperId, page.page, manifest.page_count, display, false));
    detachPage?.();
    documentPage.replaceChildren(original, footer);
    const sourceUrl = page.source_url || (manifest.pdf_url && manifest.pdf_url + "#page=" + page.page);
    const block = {block_id: blockId, page: page.page, kind: "text", title: "原版页面", source_url: sourceUrl};
    detachPage = attachMaterialCollector(documentPage, {...paper, sections: [{id: "original", blocks: [block]}]}, api);

    if (contents) {
      const selected = section || manifest.sections.find(entry => entry.page === page.page);
      for (const [entry, anchor] of contents.headingLinks) {
        if (entry === selected) anchor.setAttribute("aria-current", "location");
        else anchor.removeAttribute("aria-current");
      }
      const active = contents.headingLinks.get(selected);
      if (active && contents.details.open) {
        const list = contents.list;
        list.scrollTop += active.getBoundingClientRect().top - list.getBoundingClientRect().top - list.clientHeight / 3;
      }
    }

    return {title, page, requestedPage, copyable, marker:original.querySelector(".full-reader-position")};
  }

  async function show(params) {
    const version = ++viewVersion;
    const isCurrent = () => viewVersion === version;
    const fromDetail = params.get("from") === "detail";
    const catalog = !fromDetail && catalogPaper.status === "unread";
    back.href = catalog ? "#papers?" + new URLSearchParams({paper:paperId}) :
      mountQuestions ? "#source?" + new URLSearchParams({mode:"reading", paper:paperId}) : "#source";
    back.textContent = catalog ? "← 返回论文库" : mountQuestions ? "← 返回论文详情" : "← 阅读工作台";
    root.classList.toggle("from-detail", fromDetail);
    position.textContent = "";
    jumpToMark.hidden = true;
    const gallery = params.has("figures") || params.has("figure");
    documentView.hidden = gallery;
    galleryView.hidden = !gallery;
    if (gallery) {
      if (!manifest) galleryView.textContent = "正在载入论文图集…";
      await load().catch(() => {});
      if (!isCurrent()) return;
      const pages = new Map((manifest?.pages || []).map(page => [page.page, page]));
      await showFigureGallery(galleryView, {api, paperId, params, isCurrent,
        route: destination => readingRoute(paperId, destination), pages});
      if (isCurrent() && manifest) recordPaperActivity(paperId, "查看图集");
      return;
    }
    if (!manifest) documentStatus.textContent = "正在载入论文全文…";
    try {
      await load();
      if (viewVersion !== version) return;
      documentStatus.replaceChildren();
      const {title, page, requestedPage, copyable, marker} = renderPage(params, isCurrent);
      recordPaperActivity(paperId, "阅读原文");
      const tool = toolActions.get(params.get("tool"));
      if (tool) {
        tool.focus({preventScroll: true});
        tool.scrollIntoView({block: "nearest"});
        if (tool.getAttribute("aria-expanded") !== "true") tool.click();
        return;
      }
      const componentId = params.get("component");
      const focusTarget = params.has("select") ? copyable?.selectionAction || title : title;
      if (marker) {
        title.focus({preventScroll:true});
        centerMark(marker);
        requestAnimationFrame(() => { if (isCurrent() && marker.isConnected) centerMark(marker); });
      } else if (params.has("page") || params.has("section") || componentId || fromDetail) {
        focusTarget.focus({preventScroll: true});
        focusTarget.scrollIntoView({block: "start"});
      } else {
        window.scrollTo({top: 0});
      }
      if (componentId && copyable) void locateComponentExcerpt({api, paperId, componentId, documentId: manifest.document_id,
        page, requestedPage, text: copyable.text, status: copyable.sourceStatus, isCurrent});
    } catch (error) {
      if (viewVersion !== version) return;
      const retry = button("重新加载", "reader-link-button");
      retry.onclick = () => show(params);
      documentStatus.replaceChildren(el("p", "reader-error", error.message), retry);
    }
  }

  return {
    paper,
    get documentId() { return manifest?.document_id; },
    hasBlock: () => false,
    show,
    suspend() { ++viewVersion; methods.close(); },
    destroy() { ++viewVersion; methods.close(); detachPage?.(); detachOutlines?.(); },
  };
}
