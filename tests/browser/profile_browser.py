"""Run with python tests/browser/profile_browser.py. Uses temporary data and offline Chrome."""
import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reading_browser import browser, local_workbench, prepare_library
from backend.shared import profile
from backend.library import init_catalog, components
from writer_browser import page, field, new_draft, saved


def capture(tab, name):
    folder = os.environ.get("YANXI_SCREENSHOTS")
    if folder:
        tab.eval("window.scrollTo(0,0)")
        result = tab.cmd("Page.captureScreenshot",format="webp",quality=90)
        Path(folder, name+".webp").write_bytes(base64.b64decode(result["data"]))


def main():
    with TemporaryDirectory() as tmp, patch.object(profile,"CONFIG",Path(tmp)):
        root = Path(tmp)
        db = root/"work.sqlite3"
        (root/"default.json").write_text("{}",encoding="utf-8")
        with patch.object(init_catalog,"SEED_CSV",root/"none.csv"), local_workbench(db) as base, browser(base,root/"out") as b:
            page(b,base,"#profile")
            b.when("""q('#profile-form') && q('header nav a[href="#profile"][aria-current=page]')""")
            assert b.eval("q('header .brand').textContent.trim()") == "研析 ｜ 通用研究"
            field(b,'[name=name]',"城市与社区研究")
            field(b,'[name=keywords]',"城市公共空间\noral history\ncommunity garden")
            field(b,'[name=component_tags]',"半结构化访谈\n参与式观察")
            field(b,'[name=glossary]',"field notes = 田野笔记\nplace attachment = 地方依恋")
            field(b,'[name=venues]',"城市研究年会")
            b.click("#profile-add")
            field(b,'#profile-dates label:nth-of-type(1) input',"摘要提交")
            field(b,'#profile-dates label:nth-of-type(2) input',"2030-01-10")
            b.click('#profile-form [type=submit]')
            b.when("""window.YanXiProfile?.name==='城市与社区研究'
                    && document.querySelector('#profile-status')?.textContent==='已保存到本机'
                    && document.querySelector('header .brand')?.textContent.trim()==='研析 ｜ 城市与社区研究'""")
            assert profile.get_profile()["glossary"]["field notes"]=="田野笔记"
            capture(b,"settings")
            page(b,base,"#frontier")
            b.when("q('#fr-terms')?.value.includes('oral history') && !q('#startup-error:not([hidden])')")
            capture(b,"frontier")
            assert not init_catalog.list_papers(db)
            prepare_library(db)
            paper, = init_catalog.list_papers(db)
            assert paper["status"] == "unread"
            pid=paper["id"]
            page(b,base,"#papers")
            b.click("#paper-results .paper-access button","加入阅读工作台")
            b.when("q('#paper-results .paper-status select')?.value==='to_read'")
            assert init_catalog.get_paper(db, pid)["status"] == "to_read"
            page(b,base,"#source")
            b.when("q('#deep-reader iframe')?.contentDocument?.querySelector('#paper-list .paper-link')")
            b.eval("document.querySelector('#deep-reader iframe').contentDocument.querySelector('.paper-link').click()")
            b.when("q('#deep-reader iframe')?.contentDocument?.querySelector('#saved-fulltext:not([hidden])')")
            b.eval("document.querySelector('#deep-reader iframe').contentDocument.querySelector('#read-original').click()")
            b.when("q('.full-reader-page-body img')?.naturalWidth")
            b.click("#paper-reader button","收藏本页原文")
            b.when("q('.reader-collection-slot')?.innerText.includes('原文摘录')")
            page(b,base,"#papers")
            b.when("q('#paper-results .catalog-row .paper-availability')?.innerText.includes('本机全文')")
            components.save(db,dict(id="field-study",name="口述史访谈",canonical="口述史访谈",procedure="按街区整理访谈资料，并对照档案记录。",
                                    paper_id=pid,tags=["半结构化访谈"],sources=[],origin="extracted"))
            page(b,base,"#components")
            b.click('.component-card input[type=checkbox][aria-label="选择 口述史访谈"]')
            field(b,".component-form textarea","比较不同街区的社区记忆")
            b.click(".component-form button[type=submit]")
            b.when("q('[data-proposal-status]').textContent.includes('已复制')")
            assert "按街区整理" in b.eval("navigator.clipboard.readText()")
            b.eval("document.activeElement.blur()")
            capture(b,"components")
            page(b,base,"#write")
            b.when("q('.deadline-card h3')?.textContent.includes('摘要提交') && q('#draft-venues option')?.value==='城市研究年会'")
            new_draft(b,base,"社区花园中的公共空间与地方记忆")
            assert saved(b)["title"]=="社区花园中的公共空间与地方记忆"
            b.click("#toggle-experiments")
            b.when("q('#experiments-panel')?.innerText.includes('导入研究数据')")
            page(b,base,"#experiments")
            b.when("q('#experiment-results .exp-title')?.innerText.includes('对比分析')")
            assert not b.errors, b.errors
            assert not b.bad_assets, b.bad_assets
            print("Profile, frontier, PDF, components, deadline, draft and data views passed.")


if __name__ == "__main__":
    main()
