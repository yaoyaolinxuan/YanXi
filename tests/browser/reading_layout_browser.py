"""Pointer & keyboard layout checks with the real embedded reader, no personal papers."""
from pathlib import Path
from tempfile import TemporaryDirectory

from reading_position_browser import set_size, add_paper, browser, local_workbench, open_paper, reader, screenshot, store


def resize(tab, width, height=950):
    tab.cmd("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)


def grip_position(tab, selector):
    # Allow the nested reader and its sticky progress bar to complete resize
    # and restore the paragraph before measuring pointer coordinates.
    tab.eval("new Promise(done=>rw().requestAnimationFrame(()=>rw().requestAnimationFrame(()=>done(true))))")
    return tab.eval(f"""(() => {{
        const frame = frameEl().getBoundingClientRect(), handle = rd('{selector}').getBoundingClientRect();
        return [frame.x + handle.x + handle.width / 2, frame.y + handle.y + Math.min(30,handle.height/2)];
    }})()""")


def drag(tab, selector, offset):
    x, y = grip_position(tab, selector)
    for action, delta in [("mousePressed", 0), ("mouseMoved", offset // 2),
                          ("mouseMoved", offset), ("mouseReleased", offset)]:
        tab.cmd("Input.dispatchMouseEvent", type=action, x=x + delta, y=y, button="left",
                buttons=0 if action == "mouseReleased" else 1, clickCount=1)


def check_card_width(tab, base):
    resize(tab, 1640, 1050)
    paper = add_paper(2)
    rows = store.get_blocks(paper)
    row = next(r for r in rows if r["id"] == "p1-b2")
    row["zh"] = ("为了比较不同预测长度下的模型表现，我们保持训练集与测试集的划分不变，在每个预测长度下独立运行实验。"
                 "每一次运行都使用相同的输入窗口，只改变预测区间。汇总时，先按预测长度分组，再计算各组误差的均值和标准差。"
                 "这样可以在相同的数据条件下观察误差随预测长度的变化，并区分不同随机种子带来的波动。")
    row["notes"] = [dict(type="key", title="比较时保持输入窗口一致",
                         body="训练和测试区间固定后，仍要核对每次运行的输入长度、预测区间和评价指标。"
                              "如果同一组实验使用了多个随机种子，应同时记录各次运行的结果与汇总统计。")]
    store.replace_blocks(paper, rows)
    open_paper(tab, base, paper, block="p1-b2")
    grip = "#p1-b2 .image-resize"
    tab.when("rd('#p1-b2 img')?.naturalWidth && rd('#p1-b2 .note p')")
    for delta, name in ((800, "04-整行译文"), (-1200, "04-宽栏译文")):
        drag(tab, grip, delta)
        sizes = tab.eval("""['.translation','.note'].map(selector => {
            const box=rd('#p1-b2 '+selector), p=box.querySelector('p'), css=rw().getComputedStyle(box);
            return [p.offsetWidth, box.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight)];
        })""")
        screenshot(tab, name)
        assert all(available>640 and abs(width-available)<=1 for width,available in sizes), (name, sizes)
        assert tab.eval("rd('#reading-progress').dataset.block==='p1-b2' && rd('html').scrollWidth<=rw().innerWidth+1")
    tab.eval("rd('#layout-reset').click()")
    tab.click("header .nav-options summary")
    set_size(tab, 17)
    tab.when("rw().getComputedStyle(rd('#p1-b2 .translation p')).fontSize==='17px'")
    screenshot(tab, "字号-17")
    set_size(tab, 15)
    tab.when("rw().getComputedStyle(rd('#p1-b2 .translation p')).fontSize==='15px'")
    assert tab.eval("rw().getComputedStyle(rd('#p1-b2 .note p')).fontSize==='13px'")
    assert tab.eval("rd('#reading-progress').dataset.block==='p1-b2' && location.hash.includes('block=p1-b2')")
    screenshot(tab, "字号-15")
    set_size(tab, 13)
    tab.when("rw().getComputedStyle(rd('#p1-b2 .translation p')).fontSize==='13px'")
    screenshot(tab, "字号-13")
    set_size(tab, 19)
    tab.click("header .nav-options summary")


def check_comparison(tab, base):
    resize(tab, 1490)
    paper = add_paper(4)
    open_paper(tab, base, paper, block="p2-b3")
    grip = "#p2-b3 .image-resize"

    def widths():
        return tab.eval("""['.original img','.translation','.comparison'].map(
            selector=>rd('#p2-b3 '+selector).getBoundingClientRect().width)""")

    def check_anchor():
        tab.when("rd('#reading-progress').dataset.block==='p2-b3' && location.hash.includes('block=p2-b3')")
        assert tab.eval("""(() => {
            const img=rd('#p2-b3 img'), box=img.getBoundingClientRect();
            return Math.abs((box.width-2)*img.naturalHeight/img.naturalWidth-(box.height-2))<2
                && box.top<rw().innerHeight && box.bottom>rd('#reading-progress').offsetHeight
                && rd('html').scrollWidth<=rw().innerWidth+1;
        })()""")

    tab.when("rd('#p2-b3 img')?.naturalWidth && rd('#pdf-map [aria-current=page]')?.dataset.page==='2'")
    assert tab.eval(f"rd('{grip}')?.offsetWidth>=16")
    start, _, total = widths()
    drag(tab, grip, round(total*.38-start))
    small, wide, _ = widths()
    assert abs(small - total*.38)<2, (small, total)
    check_anchor()
    screenshot(tab, "04-译文加宽")
    drag(tab, grip, round(total*.64-small))
    large, narrow, _ = widths()
    assert large>small+100 and abs((large-small)-(wide-narrow))<2, (small, large, wide, narrow)
    assert tab.eval("Math.abs(rd('#p2-b2 img').width-rd('#p2-b3 img').width)<=1")
    check_anchor()
    screenshot(tab, "04-原文放大")
    tab.eval("rd('#toc-list a[href*=page-3]').click()")
    tab.when("rd('#p3-b3 img')?.naturalWidth")
    assert abs(tab.eval("rd('#p3-b3 img').width")-large)<2
    tab.eval("rd('#toc-list a[href*=page-2]').click();rd('#p2-b3 .block-id').click()")
    check_anchor()
    tab.cmd("Page.reload")
    reader(tab, paper)
    tab.when("rd('#p2-b3 img')?.naturalWidth && rd('#pdf-map [aria-current=page]')?.dataset.page==='2'")
    assert abs(widths()[0]-large)<2
    tab.eval(f"rd('{grip}').focus();rd('{grip}').dispatchEvent(new KeyboardEvent('keydown',{{key:'ArrowLeft'}}))")
    assert abs(widths()[0]-large+16)<2
    tab.eval("rd('#qa-open').click(); rd('#question').value='调整截图时保留提问'")
    tab.when("rd('#qa').offsetWidth>0 && rd('#p2-b3 .image-resize').offsetWidth>0")
    drag(tab, grip, -48)
    assert tab.eval("rd('#question').value==='调整截图时保留提问'")
    tab.eval("rd('#qa-close').click()")
    tab.when("rd('#pdf-map [aria-current=page]')?.dataset.page==='2'")
    check_anchor()
    x, y = grip_position(tab, grip)
    for count in (1, 2):
        for action in ("mousePressed", "mouseReleased"):
            tab.cmd("Input.dispatchMouseEvent", type=action, x=x, y=y, button="left",
                    buttons=int(action=="mousePressed"), clickCount=count)
    tab.when("rd('#layout-reset').hidden")
    assert abs(widths()[0]-start)<2
    resize(tab, 500, 940)
    tab.when("rw().innerWidth<=500 && rd('#p2-b3 .image-resize').offsetWidth>0")
    tab.eval("rd('#p2-b3 .block-id').click()")
    width, _, total = widths()
    drag(tab, grip, round(total*.48-width))
    tab.when("Math.abs(rd('#p2-b3 img').getBoundingClientRect().top-rd('#p2-b3 .translation').getBoundingClientRect().top)<2")
    check_anchor()
    screenshot(tab, "04-窄窗对照")
    for theme in ("paper", "green", "gray", "night", "sepia"):
        tab.eval(f"rd('html').dataset.theme='{theme}'")
        assert tab.eval("rd('#p2-b3 .translation').scrollWidth<=rd('#p2-b3 .translation').clientWidth+1")
        check_anchor()
    resize(tab, 390, 844)
    tab.when("!rd('#p2-b3 .image-resize').offsetWidth && rd('#toc-toggle').offsetWidth")
    assert tab.eval("rd('#p2-b3 .translation').getBoundingClientRect().top>=rd('#p2-b3 img').getBoundingClientRect().bottom")
    resize(tab, 500, 940)
    tab.when("rd('#p2-b3 .image-resize').offsetWidth>0")
    assert abs(widths()[0]-total*.48)<2
    check_anchor()
    drag(tab, grip, 290)
    tab.when("rd('#p2-b3 .translation').getBoundingClientRect().top>=rd('#p2-b3 img').getBoundingClientRect().bottom")
    check_anchor()
    tab.eval("rd('#layout-reset').click()")
    resize(tab, 1490)
    tab.when("rw().innerWidth>1300 && rd('#layout-reset').hidden")
    assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)


def check(tab, base):
    resize(tab, 1490)
    pid = add_paper(3)
    open_paper(tab, base, pid, block="p2-b3")
    tab.when("rd('#toc-resize')?.offsetWidth>0 && rd('#p2-b3.highlight') && rd('#pdf-map [aria-current=page]')")
    before = tab.eval("rd('.toc').offsetWidth")
    drag(tab, "#toc-resize", 75)
    tab.when(f"rd('.toc').offsetWidth==={before+75} && rd('#reading-progress').dataset.block==='p2-b3'")
    tab.when("rd('#pdf-map [aria-current=page]').dataset.page==='2' && rd('#pdf-map [aria-current=page] .map-mark').offsetWidth")
    tab.eval("rd('#toc-resize').focus();rd('#toc-resize').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft'}))")
    tab.when(f"rd('.toc').offsetWidth==={before+59}")
    tab.eval("rd('#qa-open').click();rd('#question').value='请保留这段未发送的问题'")
    tab.when("rd('#qa-resize').offsetWidth>0 && rd('#toc-resize').offsetWidth>0 && rd('#qa').offsetWidth===400")
    drag(tab, "#qa-resize", -90)
    tab.when("rd('#qa').offsetWidth===490 && rd('#reading-progress').dataset.block==='p2-b3'")
    tab.when("rd('#question').value.includes('未发送') && rd('.manuscript').offsetWidth>=410 && rd('#toc-list a[aria-current]').offsetWidth>0")
    tab.eval("""rd('#qa-resize').focus();rd('#qa-resize').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight'}))""")
    tab.when("rd('#qa').offsetWidth===474")
    tab.eval("rd('#qa-resize').blur()")
    set_size(tab, 21)
    tab.when("rd('#p2-b3').getBoundingClientRect().top>=rd('#reading-progress').offsetHeight-1 && rd('#p2-b3').getBoundingClientRect().top<rw().innerHeight")
    tab.when("rd('#toc-list a[aria-current]').offsetWidth && rd('#reading-progress').dataset.block==='p2-b3'")
    screenshot(tab, "04-分栏与问答")
    tab.eval("rd('#qa-close').click()")
    tab.when("rd('#map-pages').offsetWidth>0 && rd('#pdf-map [aria-current=page]').dataset.page==='2'")
    # Native text selection, floating block action, and saving a clip must all survive resizing.
    tab.eval("""(() => {
        const r = rw().document.createRange();
        r.selectNodeContents(rd('#p2-b3 .translation p'));
        rw().getSelection().removeAllRanges(); rw().getSelection().addRange(r);
    })()""")
    assert "预测" in tab.eval("rw().getSelection().toString()")
    tab.eval("rd('#p2-b3 .more').click();rd('#material-menu').click()")
    tab.when("rd('#p2-b3 a.saved-material')")
    tab.cmd("Page.reload")
    reader(tab, pid)
    tab.when(f"rd('.toc').offsetWidth==={before+59} && rd('#reading-progress').dataset.block==='p2-b3'")
    tab.eval("rd('#qa-open').click()")
    tab.when("rd('#qa').offsetWidth===474")
    tab.eval("rd('#qa-resize').dispatchEvent(new KeyboardEvent('keydown',{key:'Home'}))")
    tab.when("rd('.manuscript').offsetWidth>=410 && rd('#qa').offsetWidth>474")
    resize(tab, 1060)
    tab.when("rw().innerWidth<1060 && rd('.manuscript').offsetWidth>=410 && rd('#qa').offsetWidth>=270 && rd('#toc-list').offsetWidth>0")
    assert tab.eval("rd('html').scrollWidth <= rw().innerWidth + 1")
    resize(tab, 1490)
    tab.when("rw().innerWidth>1300")
    tab.eval("rd('#layout-reset').click()")
    tab.when(f"rd('.toc').offsetWidth==={before} && rd('#qa').offsetWidth===400")
    tab.eval("rd('#qa-close').click();rd('#map-pages [data-page=\"3\"]').click()")
    tab.when("rd('#p3-b1.highlight') && rd('#pdf-map [aria-current=page]').dataset.page==='3'")
    resize(tab, 390, 844)
    tab.when("rw().innerWidth<=390 && !rd('#toc-resize').offsetWidth && rd('#toc-toggle').offsetWidth && rd('#map-pages').hidden")
    tab.eval("rd('#toc-toggle').click()")
    tab.when("rd('#toc-list').offsetWidth>0")
    tab.eval("rd('#toc-list a[href=\"#sec-page-2\"]').click()")
    tab.when("rd('#reading-progress').dataset.block==='p2-b1' && rd('#toc-toggle').ariaExpanded==='false'")
    assert tab.eval("rd('html').scrollWidth<=rw().innerWidth+1")
    screenshot(tab, "04-手机折叠")
    tab.eval("rd('#qa-open').click()")
    tab.when("rd('.reader-content').inert && !rd('#qa-resize').offsetWidth && rd('#qa').offsetWidth===rw().innerWidth")
    resize(tab, 1500)
    long = add_paper(14)
    blocks = store.get_blocks(long)
    for row in blocks:
        if row["id"] in ("p1-b1", "p1-b2", "p14-b5"):
            row["kind"] = "title"
        else:
            row["zh"] *= 3
    store.replace_blocks(long, blocks)
    open_paper(tab, base, long, block="p12-b4")
    tab.when("rd('#p12-b4.highlight') && rd('#reading-progress').dataset.block==='p12-b4'")
    for px in (13, 14, 16, 18, 20, 21, 13, 21):
        set_size(tab, px)
        tab.when(f"rw().getComputedStyle(rd('#p12-b4 .translation p')).fontSize==='{px}px'")
        tab.eval("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
        assert tab.eval("rd('#reading-progress').dataset.block==='p12-b4' && location.hash.includes('p12-b4')"), px
        assert tab.eval("rd('#p12-b4').getBoundingClientRect().top<rw().innerHeight && rd('#p12-b4').getBoundingClientRect().bottom>rd('#reading-progress').offsetHeight"), px
    for width in (1024, 1490, 1024, 1490):
        resize(tab, width)
        tab.eval("new Promise(resolve => setTimeout(resolve, 450))")
        assert tab.eval("rd('#reading-progress').dataset.block==='p12-b4' && location.hash.includes('p12-b4')")
        tab.when("rd('#pdf-map [aria-current=page]')?.dataset.page==='12'")
        assert tab.eval("rd('#p12-b4').getBoundingClientRect().top<rw().innerHeight && rd('#p12-b4').getBoundingClientRect().bottom>0")
    tab.eval("rd('#qa-open').click();rd('#question').value='仍未发送';rd('#reading-open-page').click()")
    tab.when("document.querySelector('#deep-reader').hidden && document.querySelector('.full-reader-page-heading')")
    tab.eval("new Promise(resolve => setTimeout(resolve, 250))")
    assert tab.eval("rd('#reading-progress').dataset.block==='p12-b4'")
    tab.eval("history.back()")
    tab.when("!document.querySelector('#deep-reader').hidden && rd('#question').value==='仍未发送'")
    tab.eval("rd('#qa-close').click(); rd('#map-pages [data-page=\"1\"]').click()")
    tab.when("rd('#reading-progress').dataset.block==='p1-b2' && rd('#p1-b2.highlight')")
    tab.eval("rd('#p2-b2 .block-id').click();location.hash='#library'")
    tab.when("!document.querySelector('#library').hidden && location.hash==='#library'")
    cold = add_paper(5)
    blocks = store.get_blocks(cold)
    for index, title in [(0, "Main title"), (1, "1 Introduction"), (-1, "2 Conclusion")]:
        blocks[index].update(kind="title", en=title)
    store.replace_blocks(cold, blocks)
    open_paper(tab, base, cold, block="p5-b4")
    tab.when("rd('#p5-b4.highlight img')?.naturalWidth")
    tab.eval("new Promise(resolve => setTimeout(resolve, 500))")
    assert tab.eval("rd('#reading-progress').dataset.block==='p5-b4' && location.hash.includes('p5-b4')")
    tab.eval("rd('#toc-list [href*=summary]').click();rw().watchJob()")
    assert tab.eval("!rd('.summary').hidden && rd('#reading-progress').dataset.block==='p5-b4'")
    open_paper(tab, base, pid)
    resize(tab, 390, 844)
    open_paper(tab, base, cold)
    tab.when("rd('#p5-b4.highlight img')?.naturalWidth && rd('#reading-progress').dataset.block==='p5-b4'")
    tab.eval("new Promise(resolve => setTimeout(resolve, 500))")
    assert tab.eval("rd('#p5-b4').getBoundingClientRect().top<rw().innerHeight && rd('#p5-b4').getBoundingClientRect().bottom>rd('#reading-progress').offsetHeight")
    assert tab.eval("rd('html').scrollWidth<=rw().innerWidth+1 && location.hash.includes('block=p5-b4')")
    screenshot(tab, "03-窄屏自动返回")
    assert not tab.errors and not tab.bad_assets, (tab.errors, tab.bad_assets)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, local_workbench(Path(tmp) / "db.sqlite3") as base:
        with browser(base, Path(tmp) / "downloads") as tab:
            check_card_width(tab, base)
            check_comparison(tab, base)
            check(tab, base)
    print("Reading layout browser check passed.")
