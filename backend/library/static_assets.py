"""Map public workbench URLs to local files without exposing whole directories."""
from .init_catalog import ROOT


FRONTEND = ROOT / "frontend"
LIBRARY = FRONTEND / "library"
KATEX = FRONTEND / "vendor" / "katex"
JS = "text/javascript; charset=utf-8"
CSS = "text/css; charset=utf-8"

# JS modules use relative imports. Keep their public URLs at the same level.
MODULES = (
    "ai-writing", "bibliography", "components", "deadlines", "discovery",
    "draft-export", "draft-library", "draft-serialize", "experiment-review", "experiment-comparison",
    "experiments", "figure-editor", "figure-gallery", "formula", "frontier",
    "full-reader", "graph-canvas", "library", "local-api", "material-tools",
    "model-settings", "multi-search", "overview", "paper-access", "paper-graph", "paper-import", "paper-intake", "paper-membership", "paper-map", "profile",
    "project-skills", "reference-manager", "reader", "reading-components", "reading-home", "vector-editor", "workspace",
    "writer", "writing-body",
)
STYLES = (
    "bibliography", "components", "deadlines", "draft-library", "experiments",
    "frontier", "full-reader", "material-tools", "model-settings", "overview", "paper-graph",
    "paper-intake", "profile", "reference-manager", "reader", "reading-home", "style", "vector-editor", "writer",
    "writing-body",
)

FILES = {
    "/": (LIBRARY / "index.html", "text/html; charset=utf-8"),
    "/project-skills.json": (LIBRARY / "project-skills.json", "application/json; charset=utf-8"),
    "/appearance.js": (FRONTEND / "shared" / "appearance.js", JS),
    "/katex/katex.mjs": (KATEX / "katex.mjs", JS),
    "/katex/katex.min.css": (KATEX / "katex.min.css", CSS),
}
for name in MODULES:
    FILES[f"/{name}.js"] = (LIBRARY / "js" / f"{name}.js", JS)
for name in STYLES:
    FILES[f"/{name}.css"] = (LIBRARY / "css" / f"{name}.css", CSS)
for font in (KATEX / "fonts").glob("KaTeX_*.woff2"):
    FILES["/katex/fonts/" + font.name] = (font, "font/woff2")

# The standalone library also displays research cards from the reader.
for name in ("research.js", "research-data.js", "research-topics.js", "research.css"):
    FILES["/reading/" + name] = (FRONTEND / "reading" / name, JS if name.endswith(".js") else CSS)
