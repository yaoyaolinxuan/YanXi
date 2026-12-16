"""Actual multi-tab, offline, IME, migration and mocked writer checks. No personal database or external model."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from writer_browser import browser, page, new_draft, server, field, saved, load_doc, heading, wait


def legacy(b,base):
    ev,w,click=b.eval,b.when,b.click
    page(b,base,"#library")
    source={"title":"旧稿素材","page":8,"paper_id":"arxiv:2301.00001","reader_url":"#source?paper=arxiv%3A2301.00001&page=8",
            "source_url":"/sources/sample/paper.pdf#page=8","block_id":"p8-b1"}
    blocks=[{"kind":"text","text":"旧稿正文"}]
    for kind,content in [
        ("outline",{"steps":[{"heading":"问题","prompt":"作者亲笔改过的第一段。"},{"heading":"方法","prompt":"提示内容"}]}),
        ("paper_outline",{"steps":[{"level":1,"heading":"结果","prompt":"作者写过的第二段。"}]}),
        ("experiment_idea",{"question":"旧实验问题","comparisons":[],"controls":[],"metrics":[],"results":"历史结果"}),
        ("reference",{"text":"旧摘录"})]:
        blocks.extend([{"kind":kind,"content":content,"card":dict(source,type=kind)},{"kind":"text","text":"下一段"}])
    old={"title":"历史草稿","blocks":blocks}
    key="yanxi/draft-v1"
    ev(f"localStorage.setItem('{key}',JSON.stringify({json.dumps(old)}))")
    b.cmd("Page.navigate",url=base+"/")
    w("location.hash!=='#library' && document.readyState==='complete'")
    b.cmd("Page.reload",ignoreCache=True)
    w("document.readyState==='complete' && !!document.querySelector('#draft-home')")
    page(b,base,"#write")
    w("q('.draft-link')")
    assert ev("qa('.draft-link').length")==1
    click(".draft-operations button","复制")
    w("qa('.draft-link').length===2")
    click(".draft-link","副本")
    w("qa('.draft-material').length===4")
    assert load_doc(b)['blocks']==blocks
    click(".draft-material button","转为可编辑章节")
    click("#draft-dialog-body button","取消")
    assert load_doc(b)["blocks"]==blocks
    click(".draft-material button","转为可编辑章节")
    ev("qa('.conversion-preview select')[1].value='hint'")
    click("#draft-dialog-body button","保存副本并转换")
    w("qa('.writing-heading').length===2")
    result=saved(b)
    assert result["blocks"][2]["text"]=="作者亲笔改过的第一段。"
    assert result["blocks"][3]["hint"]=="提示内容" and result["blocks"][4]["text"]=="下一段"
    assert ev("q('.section-origin a').href.includes('page=8')")
    click(".draft-material button","转为可编辑章节")
    click("#draft-dialog-body button","保存副本并转换")
    w("qa('.writing-heading').length===3")
    result=saved(b)
    assert "作者写过的第二段。" in result["blocks"][6]["text"]
    assert result["blocks"][-4:]==blocks[-4:]
    click(".heading-tools button","删除")
    click("#draft-dialog-body button","仅删除标题")
    assert "作者亲笔改过的第一段。" in saved(b)["blocks"][0]["text"]
    click("#draft-undo")
    assert saved(b)["blocks"]==result["blocks"]
    ev(f"localStorage.removeItem('{key}/imported')")
    b.cmd("Page.reload",ignoreCache=True)
    w("document.readyState==='complete' && document.querySelector('.writing-heading')")
    page(b,base,"#write")
    w("qa('.draft-link').length===4")
    docs=ev("fetch('/api/library/drafts').then(r=>r.json())")
    assert len(docs)==4 and sum("转换前备份" in d["title"] for d in docs)==2
    for d in [d for d in docs if d["title"]=="历史草稿" or d["title"].endswith("备份")]:
        actual=ev("fetch('/api/library/drafts/"+d["id"]+"').then(r=>r.json())")
        if d["title"]=="历史草稿" or actual["blocks"][1]["kind"]=="outline":
            assert actual["blocks"]==blocks
    print("PASS 04 浏览器迁移幂等、旧稿副本、取消与转换、提示与正文、回跳、删除及撤回",flush=True)


def offline(b,enabled):
    b.cmd("Network.emulateNetworkConditions",offline=enabled,latency=0,downloadThroughput=-1,uploadThroughput=-1)


def conflict(b,base):
    route=new_draft(b,base,"并发写作")
    doc=saved(b)
    other=b.new_tab()
    page(other,base,route)
    other.when("q('.paragraph')")
    field(b,"#draft-title","第一页已保存")
    assert saved(b)["title"]=="第一页已保存"
    offline(other,True)
    field(other,"#draft-title","第二页断网时编辑")
    other.when("q('#save-state').innerText.includes('重试保存')")
    assert other.eval("Object.keys(sessionStorage).some(k=>k.includes('pending-draft/'))")
    offline(other,False)
    other.click("#save-state button","重试保存")
    other.when("q('#save-state').innerText.includes('另存副本') && !q('#save-state').innerText.includes('重试保存')")
    other.click("#save-state button","另存副本")
    other.when("!location.hash.includes('"+doc["id"]+"')")
    copy=saved(other)
    assert copy["id"]!=doc["id"] and copy["title"]=="第二页断网时编辑"
    assert load_doc(b)["title"]=="第一页已保存"
    page(other,base,route)
    other.when("q('#draft-title').value==='第一页已保存'")
    field(b,"#draft-title","更新后的原稿")
    saved(b)
    field(other,"#draft-title","旧修订")
    other.when("q('#save-state').innerText.includes('重新载入')")
    other.confirm=True
    other.click("#save-state button","重新载入")
    other.when("q('#draft-title').value==='更新后的原稿'")
    before=load_doc(b)
    payload={"revision":before["revision"],"blocks":[{"kind":"heading","title":"非法","level":4}]}
    assert b.eval("fetch('/api/library/drafts/"+doc["id"]+"',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify("+json.dumps(payload)+")}).then(r=>r.status)")==422
    assert before==load_doc(b)
    assert not other.errors and not other.bad_assets
    other.cmd("Page.close")
    b.cmd("Page.bringToFront")
    print("PASS 05 真双标签、断网重试、409 另存与重载、422 原稿不变",flush=True)



def recovered_draft(b,base,scenario):
    route=new_draft(b,base,"恢复测试")
    copy=saved(b)
    copy["blocks"]=[{"kind":"text","text":"乙的旧正文"},
                    {"kind":"outline","card":{"type":"outline","title":"旧提纲"},
                     "content":{"steps":[{"heading":"方法","prompt":"待转换"}]}},
                    {"kind":"text","text":""}]
    other=b.new_tab()
    other.confirm=True

    def refresh():
        other.cmd("Page.reload",ignoreCache=True)
        other.when("!window.q && document.readyState==='complete' && document.querySelector('.draft-material')")
        other.eval("window.q=s=>document.querySelector(s);true")
        assert other.eval("q('.paragraph').innerText")=="乙的旧正文"

    try:
        page(other,base,route)
        other.when("q('.paragraph')")
        if scenario!="auto":
            b.eval("q('.paragraph').focus()")
            b.cmd("Input.insertText",text="甲的新版正文")
            latest=saved(b)
            assert latest["blocks"][0]["text"]=="甲的新版正文"
        key="yanxi/pending-draft/"+copy["id"]
        other.eval(f"sessionStorage.setItem('{key}',JSON.stringify({json.dumps(copy)}))")
        refresh()
        if scenario=="auto":
            assert saved(other)["blocks"]==copy["blocks"]
            assert other.eval(f"sessionStorage.getItem('{key}')") is None
        else:
            other.when("q('#save-state').innerText.includes('数据库版本已变化')")
            if scenario=="reload":
                field(other,"#draft-title","乙再次编辑")
                refresh()
                other.when("q('#save-state').innerText.includes('另存副本') || q('#save-state').innerText==='已保存'")
                assert other.eval("q('#draft-title').value")=="乙再次编辑"
            else:
                other.click(".draft-material button","转为可编辑章节")
                other.click("#draft-dialog-body button","保存副本并转换")
                other.when("q('#draft-dialog-error').textContent || q('.writing-heading')")
            actual=load_doc(b)
            assert actual==latest,(scenario,actual["revision"],actual["blocks"])
            assert other.eval("q('#save-state').innerText.includes('另存副本')")
            if scenario=="convert":
                assert "请先解决保存冲突" in other.eval("q('#draft-dialog-error').textContent")
        assert not other.errors and not other.bad_assets
    finally:
        other.cmd("Page.close")
        b.cmd("Page.bringToFront")
    print("PASS 恢复备份",scenario,flush=True)


class SimulatedWriter(BaseHTTPRequestHandler):
    requests=[]
    mode="ok"
    arrived=threading.Event()
    release=threading.Event()

    def log_message(self,*args):
        pass

    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append(data)
        selected=data["messages"][1]["content"]
        output=selected.replace("本实验对比了","实验比较了")
        if self.mode=="number":
            output=output.replace("0.351","0.352")
        if self.mode=="swap":
            output=output.replace("0.351","TEMP").replace("0.382","0.351").replace("TEMP","0.382")
        if self.mode=="delay":
            self.arrived.set()
            self.release.wait(10)
        data={"choices":[{"message":{"content":output}}]}
        if self.mode=="invalid":
            data={"choices":[]}
        payload=json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def select(b,a,z):
    b.eval(f"""(()=>{{const p=q('.paragraph');p.focus();
        getSelection().setBaseAndExtent(p.firstChild,{a},p.firstChild,{z});
        p.dispatchEvent(new MouseEvent('mouseup',{{bubbles:true}}));}})()""")
    b.when("!q('#draft-ai').hidden")


def key(b,name,code,ctrl=False):
    for event in ["rawKeyDown","keyUp"]:
        b.cmd("Input.dispatchKeyEvent",type=event,key=name,code=name,modifiers=2 if ctrl else 0,
              windowsVirtualKeyCode=code)


def assistant(b,base):
    ev,w,click=b.eval,b.when,b.click
    destination=new_draft(b,base,"切换目标")
    saved(b)
    route=new_draft(b,base,"不允许发送整篇论文")
    selected="本实验对比了 SiteA MSE，Ours 0.351，Base 0.382。"
    original="前文保密。"+selected+"后文保密。"
    ev("q('.paragraph').focus()")
    b.cmd("Input.insertText",text=original)
    saved(b)
    def open_panel():
        select(b,5,5+len(selected))
        click("#draft-ai")
        w("q('.writing-assistant[open]')")
    def close_panel():
        click(".writing-assistant button","保留原文")
        w("!q('.writing-assistant')")
    with patch.dict(os.environ,{"RESEARCH_WRITER_URL":"","RESEARCH_WRITER_MODEL":""}):
        open_panel()
        w("q('.writing-assistant').innerText.includes('未配置')")
        close_panel()
    mock=ThreadingHTTPServer(("127.0.0.1",0),SimulatedWriter)
    threading.Thread(target=mock.serve_forever,daemon=True).start()
    cfg={"RESEARCH_WRITER_URL":f"http://127.0.0.1:{mock.server_port}/test",
         "RESEARCH_WRITER_MODEL":"Mock-Writer","RESEARCH_WRITER_KEY":"local-fake-key"}
    try:
        with patch.dict(os.environ,cfg):
            for mode in ["cancel","number","invalid","swap","ok","delay"]:
                before=len(SimulatedWriter.requests)
                SimulatedWriter.mode=mode
                open_panel()
                w("q('.writing-assistant').innerText.includes('Mock-Writer')")
                assert "127.0.0.1" in ev("q('.writing-assistant').innerText")
                assert len(SimulatedWriter.requests)==before
                assert ev("q('.rewrite-grid p').textContent")==selected
                if mode=="cancel":
                    close_panel()
                    continue
                if mode=="ok":
                    field(b,".writing-assistant select","shorten","change")
                click(".writing-assistant button","确认发送")
                if mode=="delay":
                    assert SimulatedWriter.arrived.wait(4)
                    ev("location.hash="+json.dumps(destination))
                    w("q('#draft-title').value==='切换目标'")
                    SimulatedWriter.release.set()
                    w("q('.writing-assistant').innerText.includes('不会被覆盖')")
                    assert ev("q('.writing-assistant .primary').disabled")
                elif mode=="invalid":
                    w("q('.writing-assistant').innerText.includes('未返回可用段落')")
                elif mode=="number":
                    w("q('.writing-assistant').innerText.includes('已拦截')")
                elif mode=="swap":
                    w("q('.writing-assistant').innerText.includes('对应关系可能')")
                else:
                    w("q('.writing-assistant mark')")
                    click(".writing-assistant button","采用建议")
                    assert "实验比较了" in saved(b)["blocks"][0]["text"]
                    click("#draft-undo")
                    assert saved(b)["blocks"][0]["text"]==original
                if mode!="ok":
                    close_panel()
                data=SimulatedWriter.requests[-1]
                assert data["messages"][1]=={"role":"user","content":selected}
                assert data["model"]=="Mock-Writer"
                assert ("尽量缩短" in data["messages"][0]["content"])==(mode=="ok")
                assert "保密" not in str(data) and "local-fake-key" not in str(data)
                assert saved(b)["blocks"][0]["text"]==("" if mode=="delay" else original)
    finally:
        SimulatedWriter.release.set()
        mock.shutdown()
        mock.server_close()
    page(b,base,route)
    w("q('.paragraph')?.innerText.includes('前文保密')")
    assert saved(b)["blocks"][0]["text"]==original
    print("PASS 11 本地模拟服务、发送范围、数字变化、交换对象、异常、取消、采用撤回和切稿",flush=True)


def boundaries(b,base):
    ev,w,click=b.eval,b.when,b.click
    new_draft(b,base,"输入测试")
    ev("q('.paragraph').focus()")
    b.cmd("Input.imeSetComposition",text="zhong",selectionStart=5,selectionEnd=5)
    b.cmd("Input.insertText",text="中文输入")
    assert saved(b)["blocks"][0]["text"]=="中文输入"
    key(b,"ArrowLeft",37)
    click("#draft-formula")
    field(b,".formula-dialog textarea","x_i^2")
    click(".formula-dialog [data-save]")
    w("q('.math-token .katex')")
    parts=saved(b)["blocks"]
    assert [parts[0]["text"],parts[2]["text"]]==["中文输","入"],parts
    key(b,"Backspace",8)
    assert saved(b)["blocks"]==[{"kind":"text","text":"中文输入"}]
    key(b,"z",90,True)
    assert saved(b)["blocks"]==parts
    ev("""(()=>{const p=q('.paragraph');p.focus();getSelection().setBaseAndExtent(p.firstChild,1,p.lastChild,1);
        p.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));})()""")
    click("#draft-copy")
    click("#draft-dialog-body button","复制 LaTeX")
    w("!q('#draft-dialog[open]') || q('#copy-text-dialog[open]')")
    if ev("!!q('#copy-text-dialog[open]')"):
        assert "$x_i^2$" in ev("q('#copy-text-dialog textarea').value")
        click("#copy-text-dialog button","关闭")
        click("#draft-dialog form button","关闭")
    else:
        assert "$x_i^2$" in ev("navigator.clipboard.readText()")
    ev("""(()=>{const p=q('.paragraph');p.focus();getSelection().setBaseAndExtent(p.firstChild,1,p.lastChild,1);
        p.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));})()""")
    click("#draft-ai")
    w("q('#draft-dialog[open]')?.innerText.includes('连续纯文本')")
    click("#draft-dialog form button","关闭")
    assert saved(b)["blocks"]==parts
    ev("""(()=>{const p=q('.paragraph');p.focus();getSelection().setBaseAndExtent(p.firstChild,1,p.lastChild,1)})()""")
    b.cmd("Input.insertText",text="替换")
    assert saved(b)["blocks"]==[{"kind":"text","text":"中替换"}]
    click("#draft-undo")
    assert saved(b)["blocks"]==parts
    print("PASS 输入法合成、方向键、跨片段选择、阻止跨对象发送、原子删除与撤销",flush=True)


def experiment_ranking(b,base):
    page(b,base,"#library")
    results=b.eval("""(async()=>{
        const {mountExperiments}=await import('/experiments.js');
        const draft={id:'draft',experiment_ids:['trial'],blocks:[]};
        const item={id:'trial',name:'Trial',version:1,status:'completed',source:'import'};
        const sidebar=document.createElement('div'), inserted=[];
        const ui=mountExperiments({sidebar,getDraft:()=>draft,insertBlock:block=>inserted.push(block)});
        async function check(rows, metric='MSE', direction='lower') {
            const fetchOriginal=window.fetch;
            window.fetch=(url,...args)=>url==='/api/library/experiments'
                ? Promise.resolve(Response.json([{...item,rows}])) : fetchOriginal(url,...args);
            try {await ui.refreshSidebar();} finally {window.fetch=fetchOriginal;}
            const card=sidebar.querySelector('.exp-side-card');
            const [score,order]=card.querySelectorAll('select');
            score.value=metric;score.onchange();
            order.value=direction;order.onchange();
            const message=()=>card.querySelector('[role=status]').textContent;
            const warning=message();
            const click=name=>[...card.querySelectorAll('button')].find(n=>n.textContent===name).click();
            click('插入表格');click('插入结果分析');
            const [block,note]=inserted.splice(0);
            const saved=JSON.stringify(block), table=ui.renderBlock(block);
            if (JSON.stringify(block)!==saved) throw Error('Rendering changed the snapshot');
            const marks=selector=>[...table.querySelectorAll(selector)].map(cell=>
                [cell.parentElement.cells[1].textContent,block.columns[cell.cellIndex]]);
            if (metric==='MAE') click('绘制花瓣图');
            return {best:marks('.exp-first'),second:marks('.exp-second'),text:note.text,warning,feedback:message()};
        }
        const a={model:'A',dataset:'D',metrics:{MSE:0.1}};
        const b={model:'B',dataset:'D',metrics:{MSE:0.2,MAE:0.3}};
        const c={model:'C',dataset:'D',metrics:{MSE:0.3,MAE:0.4}};
        return {
            mse:await check([a,b,c]), mae:await check([a,b,c],'MAE'),
            tie:await check([a,b,c,{...c,model:'E'}],'MSE','higher'),
            single:await check([a,b],'MAE'), duplicate:await check([a,b,b,c]),
            conditions:await check([a,b,{...c,config:{year:2024}}]),
            unnamed:await check([a,b,{...c,model:''}]), ungrouped:await check([a,b,{...c,dataset:''}]),
            unordered:await check([a,b,c],'MSE','')
        };
    })()""")
    mse,mae=results["mse"],results["mae"]
    assert mse["best"]==[["A","MSE"]] and mse["second"]==[["B","MSE"]],mse
    assert "A 的 MSE 为 0.1" in mse["text"] and "比 B" in mse["text"],mse
    assert mae["best"]==[["B","MAE"]] and mae["second"]==[["C","MAE"]],mae
    assert "B 的 MAE 为 0.3" in mae["text"] and "比 C" in mae["text"] and "A 未报告 MAE" in mae["text"],mae
    assert "不参与排名" in mae["warning"] and "补齐" in mae["feedback"],mae
    tie=results["tie"]
    assert tie["best"]==[["C","MSE"],["E","MSE"]] and tie["second"]==[["B","MSE"]],tie
    assert "C、E" in tie["text"] and "比 B" in tie["text"],tie
    for name in ("single","duplicate","conditions","unnamed","ungrouped","unordered"):
        result=results[name]
        assert not result["best"] and not result["second"] and "比 " not in result["text"],(name,result)
    assert "A 未报告 MAE" in results["single"]["text"]
    print("PASS 实验指标缺值、表格和分析排名、并列、不可比条件与绘图拦截",flush=True)


def main():
    with tempfile.TemporaryDirectory(prefix="writer-recovery-") as tmp:
        root=Path(tmp)
        http=server.make_server(0,root/"db.sqlite3")
        base="http://127.0.0.1:"+str(http.server_port)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        try:
            with browser(base,root/"downloads") as b:
                legacy(b,base)
                conflict(b,base)
                for scenario in ("reload","convert","auto"):
                    recovered_draft(b,base,scenario)
                assistant(b,base)
                boundaries(b,base)
                experiment_ranking(b,base)
                assert not b.errors,b.errors
                assert not b.bad_assets,b.bad_assets
        finally:
            http.shutdown()
            http.server_close()


if __name__=="__main__":
    main()
