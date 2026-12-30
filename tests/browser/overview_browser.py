"""Exercise the overview, top navigation and old deep links in an isolated browser."""
import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reading_browser import browser, local_workbench
from writer_browser import field, page
from backend.library import discovery, drafts, experiments, frontier, init_catalog, server
from backend.shared import profile
from backend.shared.codex_models import CodexCLI
from tests.library.test_paper_store import example_pdf
from tests.library.test_frontier import sample_paper


def capture(tab, name):
    directory = os.getenv("OVERVIEW_SCREENSHOTS")
    if directory:
        path = Path(directory)
        path.mkdir(exist_ok=True, parents=True)
        tab.eval("window.scrollTo(0,0)")
        size = tab.cmd("Page.getLayoutMetrics")["cssContentSize"]
        data = tab.cmd("Page.captureScreenshot", format="png", captureBeyondViewport=True,
                       clip={**size, "scale": 1})["data"]
        (path / (name + ".png")).write_bytes(base64.b64decode(data))


def header_click(tab, selector):
    """Use the visible control, opening its menu if needed."""
    target = json.dumps(selector)
    tab.when(f"q({target})")
    tab.eval(f"""(() => {{
        const menu = q({target}).closest('details:not([open])');
        menu?.querySelector('summary').click();
        q({target}).scrollIntoView({{block:'nearest', inline:'nearest'}});
    }})()""")
    tab.when(f"q({target}).getClientRects().length")
    tab.click(selector)


def active(tab, view):
    tab.when(f"qa('main > section:not([hidden])').map(n => n.id).join() === '{view}'")
    tab.when(f"q('header nav a[href=\"#{view}\"][aria-current=page]')")
    assert tab.eval("q('#startup-error').hidden")


def navigate(tab, view):
    header_click(tab, f'header nav a[href="#{view}"]')
    active(tab, view)


def count(tab, name, value):
    tab.when(f"q('#overview [data-count={name}]')?.textContent.trim() === '{value}'")


def check_graph(tab):
    mini = "#overview-graph .pg-widget > .pg-map"
    tab.when(f"qa('{mini} .pg-point').length === 2")
    for mode in ("topic", "group"):
        control = f"#overview-graph .pg-widget > .pg-toolbar [data-mode={mode}]"
        tab.click(control)
        tab.when(f"q('{control}').getAttribute('aria-pressed') === 'true'")
    tab.when("q('#overview-graph .pg-keys [data-group=deep_read] b')?.textContent === '1'")
    tab.when("q('#overview-graph .pg-keys [data-group=unread] b')?.textContent === '1'")
    tab.click("#overview-graph .pg-open")
    tab.when("q('#overview-graph dialog[open] .pg-panel')?.innerText.includes('2 篇论文')")
    # The graph uses focusable SVG groups. Exercise its accessible node handler.
    node = "#overview-graph dialog[open] .pg-point[data-node=\"arxiv:1502.99995\"]"
    tab.when(f"q('{node}')")
    tab.eval(f"q('{node}').dispatchEvent(new KeyboardEvent('keydown', {{key:'Enter', bubbles:true}}))")
    tab.when("q('#overview-graph .pg-identity h3')?.innerText === 'Wind'")
    tab.click("#overview-graph .pg-identity summary")
    tab.when("q('#overview-graph .pg-identity[open]')?.innerText.includes('Forecasting wind & power')")
    tab.click("#overview-graph .pg-close")
    tab.when("!q('#overview-graph dialog[open]') && q('#overview-graph .pg-foot').innerText.includes('Wind')")
    tab.click("#overview .ov-stats [data-store=papers]")
    active(tab, "papers")
    tab.when("qa('#paper-graph .pg-widget > .pg-map .pg-point').length === 2")
    assert tab.eval("((ids) => ids.length === new Set(ids).size)(qa('.pg-svg [id]').map(n=>n.id))")
    tab.when("!q('#paper-availability').value && qa('#paper-results .catalog-row').length === 2 && !q('#paper-results .graph-choice')")
    tab.click("#paper-graph .pg-keys [data-group=unread]")
    tab.when("qa('#paper-results .catalog-row').length === 1 && q('#paper-results .paper-status select')?.value === 'unread'")
    # A single match opens its graph details in place of the group keys.
    tab.click("#paper-group", "未读")
    tab.when("q('#paper-group').hidden && qa('#paper-results .catalog-row').length === 2")
    navigate(tab, "overview")
    tab.when(f"qa('{mini} .pg-point').length === 2 && !q('dialog[open]')")


def check_themes(tab):
    # Compare the rendered page and the original workspace palette after transitions settle.
    tab.eval("""window.palette = selector => {
        const style = getComputedStyle(q(selector));
        return ['--bg','--text'].map(key => style.getPropertyValue(key).trim());
    }""")
    palettes = set()
    for theme in ("sepia", "paper", "green", "gray", "night"):
        header_click(tab, f"#appearance [data-color={theme}]")
        tab.when(f"document.documentElement.dataset.theme === '{theme}'")
        tab.click("#overview-search input")
        tab.when("!q('header details[open]')")
        tab.when("""getComputedStyle(document.body).backgroundColor === getComputedStyle(q('html')).backgroundColor
                    && getComputedStyle(q('#overview')).color === getComputedStyle(q('html')).color""")
        colors = tab.eval("palette('html')")
        assert all(colors)
        palettes.add(tuple(colors))
        for selector in ("header", "#overview", "#overview-graph", "#papers"):
            assert tab.eval(f"palette('{selector}')") == colors, (theme, selector)
        assert tab.eval("""['#overview', '#overview h1', '#papers h1'].every(selector =>
            getComputedStyle(q(selector)).fontFamily.split(',').at(-1).trim() === 'serif')""")
    assert len(palettes) == 5


def check(tab, base, root, db):
    page(tab, base, "")
    active(tab, "overview")
    count(tab, "papers", 0)
    assert tab.eval("q('header .brand').textContent.trim()") == "研析 ｜ 时间序列与因果发现"
    assert tab.eval("q('#profile [name=name]').value") == "时间序列与因果发现"
    assert tab.eval("!q('#deep-reader iframe')")
    assert tab.eval("document.documentElement.scrollWidth <= innerWidth")
    capture(tab, "empty")

    assert tab.eval("!q('#overview [data-intake],#overview [data-multi-search]')")
    tab.click("#overview .ov-search-actions a")
    active(tab, "papers")
    tab.click("#papers [data-intake=arxiv]")
    tab.when("q('#arxiv-dialog').open")
    tab.click("#arxiv-dialog [data-close]")
    tab.click("#papers [data-intake=batch]")
    pdf = root / "report.pdf"
    pdf.write_bytes(example_pdf())
    tab.attach("#batch-files", pdf)
    tab.click("#batch-start")
    tab.when("q('#batch-list [data-status=imported]')")
    tab.click("#batch-dialog [data-close]")
    navigate(tab, "overview")
    count(tab, "papers", 1)
    count(tab, "unread", 1)
    count(tab, "desk", 0)
    tab.when("""q('#ov-recent .ov-list a[href*="mode=original"] small')?.innerText.includes('阅读原文')""")

    # Changes made in another view must be reflected when returning to the overview.
    navigate(tab, "write")
    _, draft = drafts.route(db, "POST", [], {}, {"title": "时序预测研究综述"})
    _, experiment = experiments.route(db, "POST", [], {}, {
        "name": "预测误差对比", "type": "main",
        "files": [{"name": "data.csv", "content": "dataset,model,MSE\nWind,Base,0.31"}],
    })
    _, paper = init_catalog.upsert_paper(db, dict(arxiv_id="1502.99995", title="Forecasting wind & power",
                                                  short_name="Wind", year=2015, venue="ICML"))
    navigate(tab, "overview")
    count(tab, "papers", 2)
    count(tab, "drafts", 1)
    count(tab, "experiments", 1)
    count(tab, "unread", 2)
    init_catalog.set_paper_status(db, paper["id"], "deep_read")
    tab.click("#overview-refresh")
    count(tab, "deep_read", 1)
    count(tab, "ai_full", 0)
    count(tab, "unread", 1)
    count(tab, "desk", 1)
    tab.when("q('#ov-recent').innerText.includes('Forecasting wind & power')")
    tab.when("qa('#overview-graph .pg-widget > .pg-map .pg-point').length === 2")
    capture(tab, "populated")

    check_graph(tab)
    tab.click("#overview .ov-stats [data-status=deep_read]")
    active(tab, "papers")
    tab.when("""q('#paper-status-filter').value === 'deep_read' && !q('#paper-ai-filter').value
              && qa('#paper-results .catalog-row').length === 1 && q('#paper-results').innerText.includes('Wind')""")
    navigate(tab, "overview")
    tab.click("#overview .ov-stats [data-ai=full]")
    active(tab, "papers")
    tab.when("""q('#paper-availability').value === 'fulltext' && q('#paper-ai-filter').value === 'full'
              && !q('#paper-status-filter').value && q('#paper-results .empty')""")
    navigate(tab, "overview")
    for feed, title in [("experiments", "预测误差对比"), ("drafts", "时序预测研究综述")]:
        tab.click(f"#overview [data-feed={feed}]")
        tab.when("q('#ov-recent').innerText.includes(" + json.dumps(title) + ")")
    tab.click("#overview [data-feed=papers]")
    field(tab, "#overview-search input", "wind & power")
    tab.eval("q('#overview-search').requestSubmit()")
    active(tab, "papers")
    tab.when("q('#paper-query').value === 'wind & power' && qa('#paper-results .catalog-row').length === 1")
    assert tab.eval("q('#paper-results').innerText.includes('Wind')")
    tab.eval("history.back()")
    active(tab, "overview")
    tab.eval("history.forward()")
    active(tab, "papers")
    header_click(tab, "header .brand")
    active(tab, "overview")
    tab.click("#overview .ov-stats [data-store=papers]")
    active(tab, "papers")
    tab.when("!q('#paper-query').value && !q('#paper-availability').value && qa('#paper-results .catalog-row').length === 2")

    for view in ("frontier", "components", "library", "experiments", "profile", "settings", "source"):
        navigate(tab, view)
    tab.when("q('#deep-reader iframe')?.contentDocument?.querySelector('#paper-list .paper-link')")
    page(tab, base, "#source?mode=original&groupBy=topic")
    tab.when("q('.reading-home__card')")
    page(tab, base, "#write?draft=" + draft["id"])
    tab.when("q('#draft-editor:not([hidden])') && q('#draft-title').value === '时序预测研究综述'")
    navigate(tab, "overview")
    count(tab, "papers", 2)
    check_themes(tab)
    capture(tab, "night")
    tab.cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    tab.when("document.documentElement.scrollWidth <= innerWidth")
    capture(tab, "mobile")
    navigate(tab, "papers")
    navigate(tab, "overview")
    count(tab, "papers", 2)
    assert tab.eval("q('#overview-error').hidden")
    assert len(init_catalog.list_papers(db)) == 2
    assert drafts.route(db, "GET", [draft["id"]], {}, {})[1] == draft
    assert experiments.get(db, experiment["id"]) == experiment

    # Compact viewports must keep both the title and long, unbroken venue names reachable.
    init_catalog.update_paper(db, paper["id"], {"venue": "Journal" + "x" * 119})
    header_click(tab, "#appearance #font-size")
    field(tab, "#font-size", "21")
    field(tab, "#font-size", "21", "change")
    tab.when("document.documentElement.dataset.size === '21' && q('#font-value').value === '21 px'")
    tab.click("#overview-refresh")
    tab.when("q('#ov-recent').textContent.includes('Journalxxx')")
    for width in (390, 631, 820, 1024):
        tab.cmd("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=False)
        assert tab.eval("q('header .brand').innerText.includes('时间序列与因果发现')")
        assert tab.eval("document.documentElement.scrollWidth <= innerWidth"), width
        assert tab.eval("q('#ov-recent .ov-list a span').offsetWidth > 0"), width

    # Follow recent-item links without creating a draft or refreshing any external sources.
    tab.click("#overview [data-feed=drafts]")
    tab.click("#ov-recent .ov-list a")
    tab.when("q('#draft-editor:not([hidden])') && q('#draft-title').value === '时序预测研究综述'")
    field(tab, "#draft-title", "首页返回前的最后一次编辑")
    navigate(tab, "overview")
    tab.when("q('#ov-recent').textContent.includes('首页返回前的最后一次编辑')")
    tab.click("#overview [data-feed=experiments]")
    tab.click("#ov-recent .ov-list a")
    active(tab, "experiments")
    tab.when("q('#experiment-results').innerText.includes('预测误差对比')")
    row = sample_paper()
    with patch.object(frontier, "_fetch", side_effect=lambda name, now, terms: [row] if name == frontier.CROSSREF else []):
        frontier.get_feed(db, refresh=True)
    navigate(tab, "overview")
    tab.click("#overview [data-feed=frontier]")
    tab.when("q('#ov-recent').textContent.includes('An oral history of rural towns')")
    tab.click("#ov-recent .ov-list a")
    active(tab, "frontier")
    tab.when("q('.fr-dialog[open]')?.textContent.includes('An oral history of rural towns')")
    tab.click(".fr-dialog-bar button")
    assert len(init_catalog.list_papers(db)) == 2
    assert len(drafts.route(db, "GET", [], {}, {})[1]) == 1
    assert not tab.errors, tab.errors
    assert not tab.bad_assets, tab.bad_assets


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "work.sqlite3"
        (root / "default.json").write_text('{"name":"时间序列与因果发现"}', encoding="utf-8")
        with (patch.object(profile, "CONFIG", root),
              patch.object(init_catalog, "SEED_CSV", root / "papers.csv"),
              patch.object(init_catalog, "load_cache", return_value={}),
              patch.object(discovery, "RECOMMENDATIONS", root / "recommendations.json"),
              patch.object(CodexCLI, "status", return_value=(None, False)),
              patch.object(server.Handler, "log_request"),
              local_workbench(db) as base, browser(base, root / "downloads") as tab):
            check(tab, base, root, db)
    print("Overview, graph, data refresh, navigation, deep links, five themes and mobile checks passed.")


if __name__ == "__main__":
    main()
