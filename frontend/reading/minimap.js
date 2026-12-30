"use strict";

// PDF 坐标以点为单位。早期的普通页面按 160 dpi 保存，超大页面可能经过限幅。
function mapBox(page, bbox) {
  if (!bbox || bbox.length !== 4) return null;
  const scaled = Math.max(page.width, page.height) >= 2400;
  const w = page.pdf_width || (!scaled && page.width * 72 / 160);
  const h = page.pdf_height || (!scaled && page.height * 72 / 160);
  if (!w || !h) return null;
  const [x, y, right, bottom] = bbox.map((v, i) => Math.min(1, Math.max(0, v / (i % 2 ? h : w))));
  return right > x && bottom > y ? { x, y, right, bottom } : null;
}

function createReadingMinimap(paperId, onJump, onPosition, onOpen) {
  const root = document.querySelector("#pdf-map");
  const toggle = document.querySelector("#map-toggle");
  const count = document.querySelector("#map-count");
  const list = document.querySelector("#map-pages");
  const preview = document.querySelector("#map-preview");
  const compact = matchMedia("(max-width: 980px)");
  const pages = new Map();
  const regions = new Map();
  let current, pinned, frame, loading, enabled = false;
  let lastAnchor, edition = 0;
  let reading = [], blocks = [];

  // 仅请求视窗附近的原页，远离视窗后释放大图。
  const images = new IntersectionObserver(entries => {
    for (const entry of entries) {
      const img = entry.target;
      if (entry.isIntersecting) img.src = img.dataset.src;
      else img.removeAttribute("src");
    }
  }, { root: list, rootMargin: "180px 0px" });

  function drawBox(node, box) {
    node.hidden = !box;
    if (!box) return;
    node.style.inset = [box.y, 1 - box.right, 1 - box.bottom, box.x].map(n => n * 100 + "%").join(" ");
  }

  function center(page) {
    if (list.clientHeight && page) {
      list.scrollTop = page.button.offsetTop + (page.button.offsetHeight - list.clientHeight) / 2;
    }
  }

  function show(region) {
    if (current === region) return;
    const previous = current?.page;
    const page = region?.page;
    current = region;
    if (previous !== page) {
      previous?.button.removeAttribute("aria-current");
      if (previous) previous.mark.hidden = true;
      if (page) page.button.setAttribute("aria-current", "page");
      count.textContent = page ? page.number + " / " + pages.size : pages.size + " 页";
      center(page || pages.get(1));
    }
    if (page) drawBox(page.mark, region.box);
  }

  function sync() {
    frame = null;
    // Reading position also works when the PDF rail is collapsed or unavailable.
    if (!innerHeight || !innerWidth || (window.frameElement && !window.frameElement.getClientRects().length)) return;
    // 在侧栏浏览别页后继续读正文，重新把当前位置带回视野。
    const thumb = current?.page.button;
    if (thumb && list.clientHeight) {
      const top = thumb.offsetTop - list.scrollTop;
      if (top >= list.clientHeight || top + thumb.offsetHeight <= 0) center(current.page);
    }
    // 点击出处时保留精确选择，包括滚动已到底、无法顶格显示的短段落。
    const heightShift = pinned && Math.abs(pinned.height - document.documentElement.scrollHeight);
    if (heightShift && !pinned.userScroll && Math.abs(scrollY - pinned.y) <= heightShift + 1) {
      // Late image/font layout can move a short final paragraph even at the scroll limit.
      const rect = document.getElementById(pinned.id)?.getBoundingClientRect();
      if (rect && rect.top < innerHeight && rect.bottom > 0) restoreAnchor();
    }
    if (pinned && Math.abs(scrollY - pinned.y) <= 1) {
      track(pinned.id);
      show(regions.get(pinned.id));
      return;
    }
    pinned = null;
    const line = innerHeight * 0.32;
    let lo = 0, hi = reading.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (reading[mid].node.getBoundingClientRect().top <= line) lo = mid + 1;
      else hi = mid;
    }
    const last = reading.at(-1);
    const atEnd = scrollY > 0 && scrollY + innerHeight >= document.documentElement.scrollHeight - 2;
    const hit = atEnd ? last : reading[Math.max(0, lo - 1)];
    track(hit?.id);
    show(regions.get(hit?.id));
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(sync);
  }

  function setOpen(open) {
    list.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.title = open ? "收起原文缩略图" : "展开原文缩略图";
    preview.hidden = true;
    if (open) center(current?.page);
  }

  function track(id) {
    const node = id && document.getElementById(id);
    lastAnchor = node ? {id, top:node.getBoundingClientRect().top} : null;
    onPosition(id, pages.size);
  }

  function pin(id) {
    pinned = { id, y: scrollY, height: document.documentElement.scrollHeight };
    track(id);
    // A citation may jump across several pages before the next animation frame.
    // Keep the clickable marker on the same block as the progress bar.
    show(regions.get(id));
    schedule();
  }

  function restoreAnchor() {
    if (!lastAnchor || !innerWidth || !innerHeight) return;
    const {id, top} = lastAnchor;
    const node = document.getElementById(id);
    if (!node || !node.offsetHeight) return;
    const target = Math.max(64 - node.offsetHeight, Math.min(top, innerHeight * .5));
    window.scrollBy(0, node.getBoundingClientRect().top - target);
    pin(id);
  }

  function reset() {
    ++edition;
    images.disconnect();
    list.replaceChildren();
    pages.clear();
    regions.clear();
    count.textContent = "";
    reading = blocks = [];
    current = pinned = lastAnchor = null;
    loading = enabled = false;
    preview.hidden = root.hidden = true;
  }

  function closest(page, event) {
    const bounds = page.image.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width;
    const y = (event.clientY - bounds.top) / bounds.height;
    let best = page.regions[0], distance = Infinity;
    for (const item of page.regions) {
      const b = item.box;
      if (!b) continue;
      // 同时比较横纵距离，使双栏、图题和留白也能选中最近的原文块。
      const dx = Math.max(b.x - x, x - b.right, 0) * bounds.width;
      const dy = Math.max(b.y - y, y - b.bottom, 0) * bounds.height;
      const d = dx * dx + dy * dy;
      if (d < distance) {
        best = item;
        distance = d;
      }
    }
    return best;
  }

  function makePage(meta) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "map-page";
    button.dataset.page = meta.page;
    const image = new Image(meta.width, meta.height);
    image.alt = "";
    image.dataset.src = meta.image_url;
    image.decoding = "async";
    const mark = document.createElement("span");
    mark.className = "map-mark";
    mark.title = "从标记处阅读全文";
    mark.hidden = true;
    button.append(image, mark);
    list.append(button);
    const { page: number, width, height, pdf_width, pdf_height } = meta;
    const page = { number, width, height, pdf_width, pdf_height, button, image, mark, regions: [] };
    pages.set(meta.page, page);
    images.observe(image);
    button.addEventListener("click", event => {
      preview.hidden = true;
      if (event.target === mark && current?.page === page && !mark.hidden) {
        onOpen(number, current.id);
        return;
      }
      if (!page.regions.length) {
        onOpen(number);
        return;
      }
      const target = event.detail ? closest(page, event) : page.regions[0];
      if (compact.matches) setOpen(false);
      onJump(target.id);
    });
    button.addEventListener("pointermove", event => {
      if (event.pointerType !== "mouse" || compact.matches || !image.naturalWidth) return;
      const enlarged = preview.querySelector("img");
      if (enlarged.src !== image.src) enlarged.src = image.src;
      if (preview.hidden) preview.style.top = innerHeight / 2 - root.getBoundingClientRect().top + "px";
      drawBox(preview.querySelector(".map-mark"), closest(page, event)?.box);
      preview.hidden = false;
    });
    button.addEventListener("pointerleave", () => { preview.hidden = true; });
  }

  function indexBlocks() {
    regions.clear();
    for (const page of pages.values()) page.regions = [];
    for (const block of blocks) {
      const page = pages.get(block.page);
      if (!page) continue;
      const region = { id: block.id, page, box: mapBox(page, block.bbox) };
      regions.set(block.id, region);
      page.regions.push(region);
    }
    for (const page of pages.values()) {
      const label = page.regions.length ? "定位到第 " : "查看原文第 ";
      page.button.setAttribute("aria-label", label + page.number + " 页");
    }
    schedule();
  }

  async function update(paper, nextBlocks) {
    blocks = nextBlocks;
    enabled = Boolean(paper?.has_fulltext && blocks.length);
    if (!enabled || loading) return;
    if (pages.size) return indexBlocks();
    const pendingEdition = edition;
    loading = true;
    try {
      const result = await fetch("/api/library/papers/" + encodeURIComponent(paperId) + "/fulltext");
      if (!result.ok) throw new Error("原页暂不可用");
      const data = await result.json();
      if (pendingEdition !== edition) return;
      if (!data.pages?.length) throw new Error("暂无原页");
      for (const page of data.pages) makePage(page);
      count.textContent = pages.size + " 页";
      indexBlocks();
    } catch {
      if (pendingEdition !== edition) return;
      // 原页不可用时，不阻断精读、目录、引文跳转和问答。
      enabled = false;
      root.hidden = true;
    } finally {
      if (pendingEdition === edition) loading = false;
    }
  }

  function section(visible, review) {
    root.hidden = !enabled || review;
    preview.hidden = true;
    if (!visible.some(block => block.id === pinned?.id)) pinned = null;
    if (!visible.some(block => block.id === lastAnchor?.id)) lastAnchor = null;
    reading = visible.map(({ id }) => ({ id, node: document.getElementById(id) })).filter(item => item.node);
    schedule();
  }

  toggle.addEventListener("click", () => setOpen(list.hidden));
  compact.addEventListener("change", () => setOpen(!compact.matches));
  setOpen(!compact.matches);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    preview.hidden = true;
    if (compact.matches && !list.hidden) setOpen(false);
  });
  document.addEventListener("pointerdown", event => {
    if (compact.matches && !list.hidden && !root.contains(event.target)) setOpen(false);
  });
  list.addEventListener("scroll", () => { preview.hidden = true; });
  function intendScroll() { if (pinned) pinned.userScroll = true; }
  for (const type of ["wheel", "touchmove"]) window.addEventListener(type, intendScroll, {passive:true});
  document.addEventListener("keydown", event => {
    if (["PageDown", "PageUp", "ArrowDown", "ArrowUp", "Home", "End", " "].includes(event.key)) intendScroll();
  });
  window.addEventListener("scroll", () => {
    preview.hidden = true;
    schedule();
  }, { passive: true });
  new ResizeObserver(schedule).observe(document.querySelector("#pages"));
  new ResizeObserver(() => center(current?.page)).observe(list);
  return { update, section, pin, reset, restoreAnchor, boxFor: id => regions.get(id)?.box };
}
