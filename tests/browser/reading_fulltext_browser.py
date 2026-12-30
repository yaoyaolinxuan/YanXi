"""Exercise the reading detail and full PDF round trip with a disposable local library."""
from pathlib import Path
from tempfile import TemporaryDirectory

from reading_position_browser import add_paper, browser, local_workbench, open_paper, reader, screenshot
from writer_browser import field


def click_mark(tab):
    tab.when("rd('.map-page[aria-current] .map-mark:not([hidden])')?.getBoundingClientRect().height>0")
    tab.when("rd('.map-page[aria-current]').dataset.page===rd('#reading-progress').dataset.block.match(/^p(\\d+)/)[1]")
    tab.eval("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
    coords = tab.eval("""(() => {
        const mark=rd('.map-page[aria-current] .map-mark');
        const frame=document.querySelector('#deep-reader iframe').getBoundingClientRect();
        const r=mark.getBoundingClientRect();
        const x=r.x+r.width/2,y=r.y+r.height/2;
        return [frame.x+x,frame.y+y,mark===mark.ownerDocument.elementFromPoint(x,y) &&
            document.elementFromPoint(frame.x+x,frame.y+y)===document.querySelector('#deep-reader iframe')];
    })()""")
    x, y, visible = coords
    assert visible, coords
    for phase in ('mousePressed', 'mouseReleased'):
        tab.cmd('Input.dispatchMouseEvent', type=phase, x=x, y=y, button='left',
                buttons=int(phase == 'mousePressed'), clickCount=1)


def check(tab, base):
    pid, raw = add_paper(4), add_paper(3, prepare=False)
    open_paper(tab, base, pid, block="p2-b3")
    tab.eval("window.q=s=>document.querySelector(s);true")
    def page(n):
        tab.when(f"q('.full-reader-context-page')?.innerText.includes('第 {n} /') && q('.full-reader-image')?.naturalWidth")
    def marked():
        page(2)
        tab.when("q('.full-reader-position')?.getBoundingClientRect().top>=0 && q('.full-reader-position').getBoundingClientRect().bottom<innerHeight")
        assert tab.eval("location.hash.includes('at=p2-b3')")
        rendered = tab.eval("['left','top','right','bottom'].map(k=>parseFloat(q('.full-reader-position').style[k]))")
        assert all(abs(a-b)<.01 for a,b in zip(rendered, box)), (rendered,box)
    def back():
        tab.click(".full-reader-back")
        tab.when("!q('#deep-reader').hidden")
        reader(tab,pid)
        tab.when("rd('#reading-progress').dataset.block==='p2-b3' && rd('#question').value==='keep this question'")
    tab.when("rd('#reading-progress').dataset.block==='p2-b3' && rd('#reading-open-page:not([hidden])')?.href.includes('rect=')")
    tab.eval("rd('#question').value='keep this question'")
    box = tab.eval("['left','top','right','bottom'].map(k=>parseFloat(rd('.map-page[aria-current] .map-mark').style[k]))")
    tab.eval("rd('#reading-open-page').click()")
    marked()
    screenshot(tab, "全文-定位")
    tab.click(".full-reader-page-head a", "下一页")
    page(3)
    assert tab.eval("!q('.full-reader-position')")
    field(tab, ".full-reader-jump-form input", "4")
    tab.click(".full-reader-jump-form button")
    page(4)
    tab.when("q('.full-reader-page-head button.full-reader-turn:disabled')")
    tab.click(".full-reader-page-head a", "上一页")
    page(3)
    tab.click(".full-reader-mode", "可复制原文")
    tab.click(".full-reader-copy-row button", "复制本页原文")
    tab.when("q('.full-reader-copy-row .reader-status')?.innerText.includes('已')")
    tab.click(".full-reader-mode", "原版页面")
    page(3)
    tab.click(".full-reader-context button", "回到精读标记")
    marked()
    back()
    click_mark(tab)
    marked()
    tab.click(".full-reader-page-tools [data-collect-block]")
    tab.click(".reader-save-row button", "收起")
    tab.click(".full-reader-page-tools [data-collect-block]")
    tab.click(".reader-collection-note summary")
    field(tab, ".reader-collection-note input", "page 2")
    tab.click(".reader-save-row button.primary")
    tab.when("q('.reader-saved')")
    tab.click(".full-reader-page-tools a", "框选本页图片")
    tab.click(".figure-crop-toolbar a", "取消框选")
    tab.click(".full-reader-page-tools a", "框选本页图片")
    tab.when("q('.figure-crop-overlay') && q('.full-reader-image')?.naturalWidth")
    tab.drag(".figure-crop-overlay")
    tab.click(".figure-crop-toolbar button", "提取选区")
    tab.click(".figure-gallery-card button", "收藏此图")
    tab.when("q('.figure-gallery-actions a[href^=\"#library\"]:not([hidden])')")
    screenshot(tab, "全文-框选收藏")
    tab.click(".figure-gallery-card a", "查看所在页")
    page(2)
    back()
    tab.cmd("Page.reload")
    reader(tab,pid)
    tab.eval("window.q=s=>document.querySelector(s);true")
    tab.when("rd('#reading-progress').dataset.block==='p2-b3' && rd('#read-original').href.includes('rect=')")
    tab.eval("rd('#read-original').click()")
    marked()
    tab.click(".full-reader-page-head a", "下一页")
    page(3)
    tab.cmd("Page.reload")
    tab.when("document.querySelector('.full-reader-image')?.naturalWidth")
    tab.eval("window.q=s=>document.querySelector(s);true")
    tab.click(".full-reader-context button", "回到精读标记")
    marked()
    # A link from a different PDF edition must discard the rectangle once,
    # and then allow paging in the new document.
    tab.eval("location.hash=location.hash.replace(/edition=[^&]+/,'edition=obsolete')")
    page(1)
    assert tab.eval("!q('.full-reader-position') && !location.hash.includes('obsolete')")
    tab.click(".full-reader-page-head a", "下一页")
    page(2)
    open_paper(tab, base, raw)
    tab.when("rd('#read-original')?.href.includes('resume=')")
    tab.eval("rd('#read-original').click()")
    page(1)
    tab.click(".full-reader-page-head a", "下一页")
    page(2)
    tab.click(".full-reader-back")
    reader(tab,raw)
    tab.when("!q('#deep-reader').hidden")
    tab.eval("rd('#read-original').click()")
    page(2)
    assert not tab.errors and not tab.bad_assets, (tab.errors,tab.bad_assets)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, local_workbench(Path(tmp)/"test.db") as base, browser(base,Path(tmp)/"downloads") as tab:
        check(tab,base)
    print("Full PDF, marker, page controls, draft, text, crop and reading memory passed.")
