"use strict";

// Persist only the stable source location. The server binds the opaque scope to
// workspace + paper + PDF edition. No text, reading status or scroll offset is stored.
function createReadingPosition(onJump, onAnchor) {
  const bar = document.querySelector("#reading-progress");
  const label = document.querySelector("#reading-location");
  const meter = document.querySelector("#reading-meter");
  const start = document.querySelector("#reading-start");
  let scope, key, saved, visible, totalPages = 0;
  let entries = new Map();
  function draw() {
    const item = entries.get(saved?.id);
    bar.hidden = !entries.size;
    if (bar.hidden) return;
    const prefix = visible ? "阅读位置" : "上次读到";
    const page = item ? (totalPages ? `第 ${item.page} / ${totalPages} 页` : `第 ${item.page} 页`) : "";
    bar.dataset.block = item?.id || "";
    label.textContent = item ? `${prefix} · ${page}` : "阅读位置 · 未开始";
    meter.max = entries.size;
    meter.value = item?.index || 0;
    meter.title = item ? `${item.id} · 第 ${item.index} / ${entries.size} 块` : "按已载入的原文块定位";
    meter.setAttribute("aria-valuetext", label.textContent + " " + meter.title);
    start.textContent = item ? "回到开头" : "开始阅读";
  }
  function update(nextScope, blocks) {
    entries = new Map(blocks.map(({id, page}, index) => [id, {id, page, index:index + 1}]));
    if (nextScope !== scope) {
      scope = nextScope;
      key = scope && "yanxi.reading.v1." + scope;
      saved = null;
      totalPages = 0;
      try { if (key) saved = JSON.parse(localStorage.getItem(key)); } catch { /* Private browsing. */ }
    }
    if (saved && entries.get(saved.id)?.page !== saved.page) {
      saved = blocks.find(item => item.page === saved.page);
    }
    draw();
    return entries.get(saved?.id)?.id;
  }
  function section(inText) {
    visible = inText;
    draw();
  }
  function track(id, pages) {
    const item = entries.get(id);
    const pagesChanged = totalPages !== pages;
    totalPages = pages;
    if (visible && item && saved?.id !== id) {
      saved = {id, page:item.page};
      try { if (key) localStorage.setItem(key, JSON.stringify(saved)); } catch { /* Keep in memory. */ }
      onAnchor(id);
    } else if (!pagesChanged) return;
    draw();
  }
  start.onclick = () => { if (entries.size) onJump(entries.keys().next().value); };
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--reading-offset", ((bar.offsetHeight || 44) + 12) + "px");
  }).observe(bar);
  return {update, section, track, get scope() { return scope; },
    get current() { return entries.get(saved?.id); }};
}
