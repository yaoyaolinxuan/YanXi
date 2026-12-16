import {button, el, pdfLink} from "./reader.js";
import {taskProgress, waitForTask} from "./paper-import.js";

function sourceLink(text, href) {
  const link = el("a", null, text);
  link.href = href;
  return link;
}

function openWriting(card) {
  const apply = () => window.dispatchEvent(new CustomEvent("apply-writing-material", {detail: card}));
  if (location.hash === "#write") apply();
  else {
    window.addEventListener("hashchange", apply, {once: true});
    location.hash = "#write";
  }
}

function readyMode(figure) {
  const types = {
    vector: "矢量图 · 图形和文字可编辑",
    hybrid: "混合图 · 矢量对象和位图图层可调整",
    raster: "位图 · 可移动整张图层",
    empty: "原图参考",
  };
  return types[figure.content_kind] || (figure.editable ? "矢量对象可编辑" : "原图参考");
}

function figurePreview(figure, page, pageLink, title) {
  if (figure.status === "ready" && (figure.image_url || figure.svg_url)) {
    const link = pdfLink("", figure.image_url || figure.svg_url);
    link.className = "figure-gallery-preview";
    link.setAttribute("aria-label", "查看原图 · " + title);
    const image = el("img", "figure-gallery-asset");
    image.src = link.href;
    image.alt = title;
    image.loading = "lazy";
    image.decoding = "async";
    link.append(image);
    return link;
  }
  const link = sourceLink("", pageLink);
  link.className = "figure-gallery-preview";
  link.setAttribute("aria-label", "查看原版页面 · " + title);
  const [left, top, right, bottom] = figure.bbox || [];
  const width = right - left;
  const height = bottom - top;
  if (!page?.image_url || !page.width || !page.height || !(width > 0 && height > 0)) {
    link.textContent = "查看原版页面";
    return link;
  }
  const box = el("span", "figure-gallery-preview-box");
  box.style.setProperty("--figure-aspect", (width * page.width) / (height * page.height));
  const image = el("img");
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.src = page.image_url;
  image.style.width = 100 / width + "%";
  image.style.height = 100 / height + "%";
  image.style.left = -left * 100 / width + "%";
  image.style.top = -top * 100 / height + "%";
  box.append(image);
  link.append(box);
  return link;
}

function figureCard(figure, {api, paperId, route, isCurrent, endpoint, page}) {
  const title = figure.label || "第 " + figure.page + " 页选图";
  const card = el("article", "figure-gallery-card");
  card.dataset.figureId = figure.id;
  card.tabIndex = -1;
  const pageLink = route({page: figure.page});
  const preview = el("div");
  const body = el("div", "figure-gallery-card-body");
  const header = el("div", "figure-gallery-card-head");
  const mode = el("span", "figure-gallery-mode");
  header.append(el("h4", null, title), mode);
  body.append(header);
  if (figure.caption) body.append(el("p", "figure-gallery-caption", figure.caption));
  const actions = el("div", "figure-gallery-actions");
  const openPage = sourceLink("查看所在页", pageLink);
  const extract = button("提取这张图", "reader-action");
  const save = button("收藏此图", "reader-action");
  const write = button("在写作台使用", "reader-action");
  const savedLink = sourceLink("查看收藏", "#library");
  savedLink.hidden = true;
  const status = el("div", "reader-status");
  status.setAttribute("role", "status");
  const progress = taskProgress();
  let saved;

  function showReady(result) {
    card.dataset.figureStatus = "ready";
    mode.textContent = readyMode(result);
    preview.replaceChildren(figurePreview(result, page, pageLink, title));
    actions.replaceChildren(openPage, save, write, savedLink);
    progress.hide();
  }

  async function extractFigure(existingTask) {
    const restoreFocus = document.activeElement === extract;
    extract.disabled = true;
    card.dataset.figureStatus = "extracting";
    extract.textContent = "正在提取…";
    mode.textContent = "提取中";
    progress.update("正在准备提取这张图…");
    try {
      const response = existingTask || await api(endpoint + "/" + encodeURIComponent(figure.id) + "/extract", {});
      if (!isCurrent()) return;
      const result = response.figure ? response : await waitForTask(response, progress.update, isCurrent);
      if (!isCurrent()) return;
      const updated = result?.figure || (await api(endpoint)).figures.find(item => item.id === figure.id);
      if (!isCurrent()) return;
      if (updated?.status !== "ready") throw new Error("未找到提取结果，请重试。");
      showReady(updated);
      status.textContent = "提取完成。";
      if (restoreFocus && document.activeElement === document.body) save.focus({preventScroll: true});
    } catch (error) {
      if (!isCurrent()) return;
      card.dataset.figureStatus = "error";
      mode.textContent = "提取失败";
      progress.error(error);
      extract.textContent = "重试提取";
      extract.disabled = false;
      if (restoreFocus && document.activeElement === document.body) extract.focus({preventScroll: true});
    }
  }

  async function collect(apply) {
    save.disabled = true;
    write.disabled = true;
    status.textContent = "";
    try {
      if (!saved) {
        saved = await api("/api/library/materials", {
          paper_id: paperId, type: "figure_layout", block_id: figure.id,
        });
        if (!saved?.id) {
          saved = undefined;
          throw new Error("素材库未返回收藏编号，请重试。");
        }
        window.dispatchEvent(new CustomEvent("material-collected", {detail: saved}));
      }
      if (!isCurrent()) return;
      save.textContent = "已收藏";
      savedLink.href = "#library?" + new URLSearchParams({saved: saved.id});
      savedLink.hidden = false;
      status.textContent = "已存入素材库。";
      if (apply) openWriting(saved);
    } catch (error) {
      if (isCurrent()) status.textContent = error.message;
    } finally {
      save.disabled = !!saved;
      write.disabled = false;
    }
  }

  extract.onclick = () => extractFigure();
  save.onclick = () => collect(false);
  write.onclick = () => collect(true);
  body.append(actions, progress.root, status);
  card.append(preview, body);
  if (figure.status === "ready") showReady(figure);
  else {
    card.dataset.figureStatus = figure.status || "available";
    mode.textContent = "待提取";
    preview.replaceChildren(figurePreview(figure, page, pageLink, title));
    actions.append(openPage, extract);
    if (figure.status === "extracting" && figure.task_id) void extractFigure(figure);
    if (figure.status === "error") {
      mode.textContent = "提取失败";
      extract.textContent = "重试提取";
      progress.error(new Error(figure.error || "无法提取这张图，请重试。"));
    }
  }
  return card;
}

export async function showFigureGallery(root, {
  api, paperId, route, params, isCurrent, pages,
}) {
  if (!isCurrent()) return;
  const page = /^\d+$/.test(params.get("page") || "") ? Number(params.get("page")) : 1;
  const selectedId = params.get("figure");
  const header = el("div", "figure-gallery-header");
  const title = el("h2", null, "论文图集");
  title.tabIndex = -1;
  const actions = el("div", "figure-gallery-actions");
  actions.append(sourceLink("← 返回全文", route({page})),
    sourceLink("在第 " + page + " 页框选", route({page, crop: 1})));
  header.append(title, actions);
  const progress = taskProgress();
  const content = el("div", "figure-gallery-pages");
  root.replaceChildren(header, progress.root, content);
  title.focus({preventScroll: true});
  title.scrollIntoView({block: "start"});
  const endpoint = "/api/library/papers/" + encodeURIComponent(paperId) + "/figures";
  const listEndpoint = selectedId ? endpoint + "?" + new URLSearchParams({figure_id: selectedId}) : endpoint;

  try {
    progress.update("正在加载论文图集…");
    let data = await api(listEndpoint);
    if (!isCurrent()) return;
    if (data.ready === false || data.status === "pending") {
      progress.update("正在定位论文中的插图…");
      if (!data.task_id) data = await api(endpoint, {});
      if (!isCurrent()) return;
      if (data.task_id) {
        await waitForTask(data, progress.update, isCurrent);
        if (!isCurrent()) return;
        data = await api(listEndpoint);
      }
    }
    if (!isCurrent()) return;
    progress.hide();
    const byPage = new Map();
    for (const figure of data.figures || []) {
      if (!byPage.has(figure.page)) byPage.set(figure.page, []);
      byPage.get(figure.page).push(figure);
    }
    if (!byPage.size) {
      content.append(el("p", "hint", "未自动识别到插图。可以回到原版页面框选需要的区域。"));
      return;
    }
    const pageNav = el("nav", "figure-gallery-page-nav");
    pageNav.setAttribute("aria-label", "图集页码");
    content.append(pageNav);
    let selected;
    for (const [number, figures] of [...byPage].sort(([a], [b]) => a - b)) {
      const group = el("section", "figure-gallery-page");
      const groupHead = el("div", "figure-gallery-page-head");
      const heading = el("h3", null, "第 " + number + " 页");
      heading.tabIndex = -1;
      const jump = button("第 " + number + " 页");
      jump.onclick = () => {
        heading.focus({preventScroll: true});
        heading.scrollIntoView({block: "start"});
      };
      pageNav.append(jump);
      groupHead.append(heading, sourceLink("框选本页图片", route({page: number, crop: 1})));
      const grid = el("div", "figure-gallery-grid");
      for (const figure of figures) {
        const card = figureCard(figure, {api, paperId, route, isCurrent, endpoint, page: pages.get(number)});
        if (figure.id === selectedId) selected = card;
        grid.append(card);
      }
      group.append(groupHead, grid);
      content.append(group);
    }
    if (selected) {
      selected.classList.add("figure-gallery-selected");
      selected.focus({preventScroll: true});
      selected.scrollIntoView({block: "start"});
    } else if (selectedId) {
      content.prepend(el("p", "hint", "图集中没有找到此图，可从所在页重新框选。"));
    }
  } catch (error) {
    if (!isCurrent()) return;
    progress.error(error);
    const retry = button("重新加载图集", "reader-action");
    retry.onclick = () => showFigureGallery(root, {api, paperId, route, params, isCurrent, pages});
    content.replaceChildren(retry);
  }
}

export function enableFigureCrop({api, paperId, page, image, canvas, toolbar, route, isCurrent}) {
  const overlay = el("div", "figure-crop-overlay");
  const box = el("div", "figure-crop-box");
  overlay.setAttribute("aria-hidden", "true");
  overlay.append(box);
  canvas.append(overlay);
  const hint = el("span", null, "在原版页面上拖动，框住要提取的图片。");
  const submit = button("提取选区", "reader-action");
  submit.disabled = true;
  const status = el("span", "reader-status");
  status.setAttribute("role", "status");
  toolbar.append(hint, submit, sourceLink("取消框选", route({page})), status);
  let start;
  let bbox;
  let busy = false;

  function position(event) {
    const rect = image.getBoundingClientRect();
    const clamp = value => Math.max(0, Math.min(1, value));
    return [clamp((event.clientX - rect.left) / rect.width), clamp((event.clientY - rect.top) / rect.height)];
  }

  function draw(event) {
    const [x, y] = position(event);
    bbox = [Math.min(start[0], x), Math.min(start[1], y), Math.max(start[0], x), Math.max(start[1], y)];
    box.style.left = bbox[0] * 100 + "%";
    box.style.top = bbox[1] * 100 + "%";
    box.style.width = (bbox[2] - bbox[0]) * 100 + "%";
    box.style.height = (bbox[3] - bbox[1]) * 100 + "%";
  }

  overlay.onpointerdown = event => {
    if (event.button !== 0 || !event.isPrimary || busy || !image.naturalWidth) return;
    overlay.setPointerCapture(event.pointerId);
    start = position(event);
    submit.disabled = true;
    status.textContent = "";
    draw(event);
  };
  overlay.onpointermove = event => { if (start && event.isPrimary) draw(event); };
  overlay.onpointerup = event => {
    if (!start || !event.isPrimary) return;
    draw(event);
    start = undefined;
    const largeEnough = bbox[2] - bbox[0] >= .01 && bbox[3] - bbox[1] >= .01;
    submit.disabled = !largeEnough;
    if (!largeEnough) status.textContent = "选区太小，请重新框选。";
  };
  overlay.onpointercancel = () => { start = undefined; };
  submit.onclick = async () => {
    if (busy || !bbox) return;
    busy = true;
    submit.disabled = true;
    status.textContent = "正在提取选区…";
    try {
      const figure = await api("/api/library/papers/" + encodeURIComponent(paperId) + "/figures/crop", {page, bbox});
      if (isCurrent()) location.hash = route({figures: 1, figure: figure.id, page});
    } catch (error) {
      if (isCurrent()) status.textContent = error.message;
    } finally {
      busy = false;
      submit.disabled = false;
    }
  };
}
