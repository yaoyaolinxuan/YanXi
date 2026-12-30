"""Run python -X utf8 tests/reading_component_controls.py to verify the offline component queue."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.parse import quote

from reading_browser import browser, offline_workbench as local_workbench
from reading_position_browser import add_paper, open_paper, reader, screenshot
from writer_browser import field
from backend.reading import components, team


def check(tab, base):
    # A historical full read has no extraction record. Fail the first model
    # call and hold the retry open until the list shows the independent job.
    pid = add_paper(1, "Reading component queue test")
    started, release = Event(), Event()
    attempts = []

    def model(prompt, schema):
        attempts.append(1)
        if len(attempts) == 1:
            raise ValueError("离线测试，首次提取失败")
        started.set()
        assert release.wait(30)
        return {"components": [
            dict(id=slug, name=name, canonical=name, tags=["评价与验证"], sources=["p1-b2"],
                 **dict.fromkeys(components.CARD_FIELDS, "离线样例"))
            for slug, name in (("activation", "GELU"), ("mask", "Stochastic Regularizer"))
        ]}

    with patch.object(components, "call_json", model):
        open_paper(tab, base, pid)
        tab.when("rd('#component-retry:enabled')?.innerText==='补提取'")
        tab.eval("rd('#component-retry').click()")
        tab.when("rd('#component-progress')?.dataset.state==='failed' && rd('#component-retry:enabled')?.innerText==='重试提取'")
        assert tab.eval("rd('#component-error').innerText.includes('首次提取失败') && rd('#job-errors').hidden")
        screenshot(tab, "组件-独立失败")
        tab.eval("rd('#component-retry').click()")
        try:
            assert started.wait(8)
            tab.when("rd('#component-progress')?.dataset.state==='running' && rd('#component-retry').hidden")
            assert tab.eval("rd('#statuses [aria-pressed=true]').value==='to_read'")
            screenshot(tab, "组件-独立提取中")
            tab.eval("rd('#library-link').click()")
            link = f"rd('.paper-link[href*=\"{quote(pid, safe='')}\"]')"
            status = link + "?.querySelector('.component-progress')"
            tab.when(status + "?.dataset.state==='running'")
        finally:
            release.set()
        tab.when(status + "?.dataset.state==='done' && " + status + ".innerText.includes('新增 2 个')")
        tab.when(link + "?.closest('.paper-row')?.innerText.includes('Stochastic Regularizer')")
        screenshot(tab, "组件-列表自动更新")
        tab.eval(link + ".click()")
        reader(tab, pid)
        tab.when("rd('#component-progress')?.dataset.state==='done' && rd('#component-retry').hidden")
        assert tab.eval("rd('#component-error').hidden && rd('#statuses [aria-pressed=true]').value==='to_read'")
    assert len(attempts) == 2
    assert team.paper(pid)["status"] == "to_read"
    tab.click("nav a", "组件库")
    tab.eval("window.q = s => document.querySelector(s);true")
    select = "#components .component-filters select:not([data-origin])"
    tab.when("q('#components:not([hidden]) option[value=正则化]')")
    for tag, label in [("激活函数", "激活函数"), ("正则化", "正则化")]:
        field(tab, select, tag, "change")
        tab.when("q('#components .component-results:not([aria-busy]) .component-tags')?.innerText.includes('" + label + "')")
    field(tab, select, "", "change")
    tab.when("q('#components .component-results:not([aria-busy])')?.innerText.includes('GELU')")
    assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)


def main():
    with TemporaryDirectory() as tmp, local_workbench(Path(tmp) / "db.sqlite3") as base:
        with browser(base, Path(tmp) / "downloads") as tab:
            check(tab, base)
    print("Reading component browser check passed.")


if __name__ == "__main__":
    main()
