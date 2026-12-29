// Load before the stylesheets so a saved night theme also applies to the first paint.
(() => {
  const key = "yanxi.appearance.v1";
  const root = document.documentElement;
  const oldSizes = {xs:15, s:17, m:19, l:21};
  const validSize = value => Number.isInteger(value) && value >= 13 && value <= 21;
  function preferences() {
    let saved;
    try { saved = JSON.parse(localStorage.getItem(key)); } catch { /* Storage can be disabled. */ }
    // Keep the physical size of an existing preset without rewriting it on page load.
    const size = typeof saved?.size === "string" ? oldSizes[saved.size] : saved?.size;
    return {
      theme: ["sepia", "paper", "green", "gray", "night"].includes(saved?.theme) ? saved.theme : "sepia",
      size: validSize(size) ? size : 17,
      lines: saved?.lines === "off" ? "off" : "on",
    };
  }

  function paint(html, {theme, size, lines}) {
    html.dataset.theme = theme;
    html.dataset.lines = lines;
    if (html.dataset.size !== String(size)) {
      html.style.setProperty("--body", size + "px");
      html.dataset.size = size;
    }
  }

  // Embedded readers inherit the live settings even without local storage.
  const parentPage = window.frameElement?.closest("#deep-reader")?.ownerDocument;
  if (parentPage) {
    const {theme, size, lines} = parentPage.documentElement.dataset;
    paint(root, {theme, size:Number(size), lines});
    return;
  }

  function apply(settings) {
    paint(root, settings);
    for (const frame of document.querySelectorAll("#deep-reader iframe")) {
      const html = frame.contentDocument?.documentElement;
      if (html) paint(html, settings);
    }
    const slider = document.getElementById("font-size");
    if (slider) {
      slider.value = settings.size;
      slider.setAttribute("aria-valuetext", settings.size + " 像素");
      document.getElementById("font-value").value = settings.size + " px";
    }
    for (const button of document.querySelectorAll("#appearance button")) {
      const {color} = button.dataset;
      const pressed = color ? color === settings.theme : settings.lines === "on";
      button.setAttribute("aria-pressed", String(pressed));
    }
  }

  function save(settings) {
    try { localStorage.setItem(key, JSON.stringify(settings)); } catch { /* Keep this tab usable. */ }
  }

  apply(preferences());
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) apply(preferences());
  });
  document.addEventListener("DOMContentLoaded", () => {
    const controls = document.getElementById("appearance");
    if (!controls) return;
    apply(preferences());
    const slider = document.getElementById("font-size");
    const current = () => ({theme:root.dataset.theme, size:slider.valueAsNumber, lines:root.dataset.lines});
    slider.addEventListener("input", () => apply(current()));
    slider.addEventListener("change", () => save(current()));
    controls.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      const next = current();
      if (button.dataset.color) next.theme = button.dataset.color;
      else if (button.id === "toggle-lines") next.lines = next.lines === "on" ? "off" : "on";
      apply(next);
      save(next);
    });
  });
})();
