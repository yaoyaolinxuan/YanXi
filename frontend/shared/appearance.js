// Load before the stylesheets so a saved night theme also applies to the first paint.
(() => {
  const key = "yanxi.appearance.v1";
  const root = document.documentElement;
  function preferences() {
    let saved;
    try { saved = JSON.parse(localStorage.getItem(key)); } catch { /* Storage can be disabled. */ }
    return {
      theme: ["sepia", "paper", "green", "gray", "night"].includes(saved?.theme) ? saved.theme : "sepia",
      size: ["s", "m", "l"].includes(saved?.size) ? saved.size : "m",
      lines: saved?.lines === "off" ? "off" : "on",
    };
  }

  // Embedded readers inherit the live settings even without local storage.
  const parentPage = window.frameElement?.closest("#deep-reader")?.ownerDocument;
  if (parentPage) {
    const {theme, size, lines} = parentPage.documentElement.dataset;
    Object.assign(root.dataset, {theme, size, lines});
    return;
  }

  function apply(settings) {
    Object.assign(root.dataset, settings);
    for (const frame of document.querySelectorAll("#deep-reader iframe iframe")) {
      const html = frame.contentDocument?.documentElement;
      if (html) Object.assign(html.dataset, settings);
    }
    for (const button of document.querySelectorAll("#appearance button")) {
      const {fontSize, color} = button.dataset;
      const pressed = fontSize ? fontSize === settings.size :
        color ? color === settings.theme : settings.lines === "on";
      button.setAttribute("aria-pressed", String(pressed));
    }
  }

  apply(preferences());
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) apply(preferences());
  });
  document.addEventListener("DOMContentLoaded", () => {
    const controls = document.getElementById("appearance");
    if (!controls) return;
    apply(preferences());
    controls.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      const {theme, size, lines} = root.dataset;
      const next = {theme, size, lines};
      if (button.dataset.fontSize) next.size = button.dataset.fontSize;
      else if (button.dataset.color) next.theme = button.dataset.color;
      else if (button.id === "toggle-lines") next.lines = lines === "on" ? "off" : "on";
      apply(next);
      try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* Keep this tab usable. */ }
    });
  });
})();
