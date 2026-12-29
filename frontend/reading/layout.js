"use strict";

function createReadingLayout(minimap, arrangeBlocks) {
  const root = document.querySelector("#reader");
  const reset = document.querySelector("#layout-reset");
  const desktop = matchMedia("(min-width: 981px)");
  const handles = {toc: document.querySelector("#toc-resize"), qa: document.querySelector("#qa-resize")};
  const key = "yanxi.reading-layout.v1";
  const preference = {};
  const limits = {};
  const clamp = (value, min, max) => Math.max(min, Math.min(max, Math.round(value)));
  try {
    const stored = JSON.parse(localStorage.getItem(key));
    for (const field of Object.keys(handles)) {
      if (Number.isFinite(stored?.[field])) preference[field] = stored[field];
    }
    if (Number.isFinite(stored?.image) && stored.image >= .25 && stored.image <= 1) {
      preference.image = stored.image;
    }
  } catch { /* The layout remains adjustable without storage. */ }

  function persist() {
    try {
      if (Object.keys(preference).length) localStorage.setItem(key, JSON.stringify(preference));
      else localStorage.removeItem(key);
    } catch { /* Keep this tab's layout. */ }
  }

  function keepPosition(change) {
    // Anchor the currently read block through column reflow, including delayed
    // image/text rearrangement. Do not move the viewport on the summary or review.
    const id = document.querySelector("#reading-progress").dataset.block;
    const node = id && document.getElementById(id);
    const rect = node?.getBoundingClientRect?.();
    change();
    if (rect && rect.bottom > 0 && rect.top < innerHeight && node.isConnected && node.offsetHeight) {
      const now = node.getBoundingClientRect();
      const top = Math.max(rect.top, document.querySelector("#reading-progress").offsetHeight + 24 - now.height);
      window.scrollBy(0, now.top - top);
      minimap.pin(id);
    }
  }

  function describe(node, {width, min, max}) {
    node.setAttribute("aria-valuemin", min);
    node.setAttribute("aria-valuemax", max);
    node.setAttribute("aria-valuenow", width);
    node.setAttribute("aria-valuetext", width + " 像素");
  }

  function setWidth(field, value, min, max) {
    const width = clamp(value, min, max);
    limits[field] = {width, min, max};
    root.style.setProperty("--" + field + "-width", width + "px");
    describe(handles[field], limits[field]);
    return width;
  }

  function applyImage() {
    root.classList.toggle("custom-image", Boolean(preference.image));
    if (preference.image) root.style.setProperty("--image-share", preference.image);
    else root.style.removeProperty("--image-share");
    reset.hidden = !preference.image && (!desktop.matches || !Object.keys(preference).length);
  }

  function apply() {
    applyImage();
    if (!desktop.matches) {
      root.style.removeProperty("--qa-width");
      root.style.removeProperty("--toc-width");
      return;
    }
    const total = root.clientWidth;
    if (!total) return;
    const opened = root.classList.contains("qa-open");
    const rail = !opened && !document.querySelector("#pdf-map").hidden && !document.querySelector("#map-pages").hidden;
    const gap = clamp(total * .026, 18, 36);
    const railWidth = rail ? clamp(total * .106, 124, 148) : 0;
    root.style.setProperty("--column-gap", gap + "px");
    root.style.setProperty("--rail-width", railWidth + "px");
    const spare = total - 416 - gap - (opened ? 24 : rail ? gap + railWidth : 0);
    // A narrower window temporarily clamps both columns without overwriting
    // the saved desktop preference. Reserve reading space before allocating either.
    const qa = opened ? clamp(preference.qa ?? 400, 276, Math.min(660, spare - 154)) : 0;
    const toc = setWidth("toc", preference.toc ?? clamp(total * .17, 180, 232), 154, Math.min(370, spare - qa));
    if (opened) setWidth("qa", qa, 276, Math.min(660, spare - toc));
  }

  function restore(imageOnly = false) {
    if (!imageOnly) {
      delete preference.qa;
      delete preference.toc;
    }
    const hadImage = Boolean(preference.image);
    delete preference.image;
    keepPosition(() => {
      apply();
      if (hadImage) arrangeBlocks();
    });
    persist();
  }
  reset.onclick = () => restore();

  function bind(handle, measure, change, resetWidth, direction = 1) {
    handle.ondblclick = resetWidth;
    handle.onkeydown = event => {
      if (!handle.offsetWidth) return;
      const bounds = measure();
      const {width, min, max} = bounds;
      const step = direction * (event.shiftKey ? 48 : 16);
      const moves = {ArrowLeft:width - step, ArrowRight:width + step,
        Home:direction > 0 ? min : max, End:direction > 0 ? max : min};
      if (event.key === "Enter") resetWidth();
      else if (Object.hasOwn(moves, event.key)) {
        change(moves[event.key], bounds);
        persist();
      } else return;
      event.preventDefault();
    };
    let drag;
    handle.onpointerdown = event => {
      if (!handle.offsetWidth || !event.isPrimary || event.button !== 0) return;
      event.preventDefault();
      handle.setPointerCapture(event.pointerId);
      drag = {id:event.pointerId, x:event.clientX, bounds:measure()};
      root.classList.add("resizing");
    };
    handle.onpointermove = event => {
      if (drag?.id === event.pointerId && handle.offsetWidth) {
        change(drag.bounds.width + direction * (event.clientX - drag.x), drag.bounds);
      }
    };
    handle.onlostpointercapture = () => {
      drag = null;
      root.classList.remove("resizing");
      persist();
    };
  }

  for (const [field, handle] of Object.entries(handles)) {
    handle.title = "拖动或按左右键调整宽度，双击或按回车重置分栏";
    bind(handle, () => limits[field], (size, {min, max}) => {
      preference[field] = clamp(size, min, max);
      keepPosition(apply);
    }, () => restore(), field === "toc" ? 1 : -1);
  }

  function bindImage(handle) {
    const original = handle.parentElement;
    handle.title = "向左拖给译文留出空间，向右拖放大原文，双击恢复自动排版";
    function measure() {
      const gap = parseFloat(getComputedStyle(original).getPropertyValue("--image-space"));
      const max = original.parentElement.clientWidth - gap;
      return {width:original.offsetWidth, min:Math.max(156, Math.ceil(max / 4)), max};
    }
    // Only the ratio is shared across paragraphs. Re-measure after changes to the
    // question drawer, TOC or PDF rail instead of remembering an absolute width.
    handle.onfocus = () => describe(handle, measure());
    bind(handle, measure, (size, {min, max}) => {
      const width = clamp(size, min, max);
      preference.image = width / max;
      keepPosition(applyImage);
      describe(handle, {width, min, max});
    }, () => {
      restore(true);
      describe(handle, measure());
    });
  }
  // The browser may have already reflowed a long chapter when resize fires.
  // Restore the last measured source block before the next scroll sample.
  window.addEventListener("resize", () => {
    apply();
    minimap.restoreAnchor();
  });
  new ResizeObserver(apply).observe(root, {box:"border-box"});
  const railChanges = new MutationObserver(() => keepPosition(apply));
  for (const node of document.querySelectorAll("#pdf-map, #map-pages")) {
    railChanges.observe(node, {attributeFilter:["hidden"]});
  }
  // A slider step can move a long chapter's active paragraph outside the viewport.
  new MutationObserver(() => minimap.restoreAnchor())
    .observe(document.documentElement, {attributeFilter:["data-size"]});
  desktop.addEventListener("change", apply);
  apply();
  return {apply, keepPosition, bindImage};
}
