import {api,element,safeLink} from "./library.js";
import {localFetch} from "./local-api.js";
import {addButton,paperUrl} from "./discovery.js";
import {researchBar, researchPanel, currentInsight} from "/reading/research.js";

const tabs=["本期精选","新增","为你推荐","已发表","预印本","研究灵感"];
function button(label,handler,cls=""){
  const el=element("button",label,cls);
  el.type="button";el.onclick=handler;
  return el;
}
function link(label,href){
  const el=element("a",label);el.href=href;
  return el;
}
function statusLine(paper,focus=false,added=false){
  const line=element("div",undefined,"fr-kicker");
  if(focus)line.append(element("strong","本期焦点"));
  if(added)line.append(element("span","新入选","fr-new"));
  line.append(element("span",paper.impact||"论文"),element("span",paper.topic),
    element("span",[paper.date,paper.date_label].filter(Boolean).join(" ")));
  return line;
}
function sources(item) {
  const box=element("div",undefined,"fr-sources");
  const signal=safeLink(item.signal+" ↗",item.signal_url);
  const original=safeLink("论文来源 ↗",item.source_url);
  if(signal)box.append(signal);
  if(original)box.append(original);
  return box;
}
function titleLine(item){
  const title=element("p",item.title,"fr-title");
  title.hidden=item.headline===item.title;
  return title;
}

function waveCover() {
  const ns="http://www.w3.org/2000/svg";
  const art=document.createElementNS(ns,"svg");
  art.setAttribute("viewBox","0 0 480 286");
  art.setAttribute("role","img");
  art.setAttribute("aria-label","由墨色与朱红色曲线叠成的波形");
  const offset=6;
  function path(d,color,opacity,width=1.05){
    const p=document.createElementNS(ns,"path");
    p.setAttribute("d",d);p.setAttribute("fill","none");p.setAttribute("stroke",color);
    p.setAttribute("stroke-width",width);p.setAttribute("opacity",opacity);
    art.append(p);
  }
  for(let i=0;i<=68;i++){
    const t=i/68;
    let d="";
    for(let j=0;j<=164;j++){
      const u=j/164, x=5+u*470,amp=Math.sin(Math.PI*u)**1.3;
      const y=137+(t-.5)*70*amp + amp*(82*Math.sin((u*2.6+t*.66)*Math.PI+offset*.28)+20*Math.sin(14*u-6*t));
      d+=(j?"L":"M")+x.toFixed(1)+" "+y.toFixed(1);
    }
    path(d,i<41?"var(--text)":"var(--accent)",i<41?.64:.8);
  }
  for(let i=0;i<2;i++){
    const x=i?439:41,y=i?222:43;
    path("M"+(x-5)+" "+y+"h10 M"+x+" "+(y-5)+"v10","var(--muted)",.6,1);
  }
  return art;
}

export function mountFrontier(root) {
  root.innerHTML=[
    '<div class="fr-cover">',
    '  <time class="fr-date" hidden></time>',
    '  <div class="fr-name"><h1>科研前沿</h1><span lang="en" aria-hidden="true">Research Frontiers</span></div>',
    '  <button type="button" class="fr-cover-story" hidden><span>本期焦点</span><strong></strong><i aria-hidden="true">↓</i></button>',
    '</div>',
    '<div class="fr-search"><label for="fr-terms">研究关键词</label><input id="fr-terms" type="search" placeholder="多个词用逗号分隔，留空浏览各学科" maxlength="1000" aria-describedby="fr-search-info"><button type="button" class="fr-reset">恢复设置</button></div>',
    '<p id="fr-search-info">更新时向 OpenAlex、Crossref 和 arXiv 发送检索词，个人论文和笔记留在本机。</p>',
    '<div class="fr-masthead"><div class="fr-tools"><label class="fr-codex" hidden><input type="checkbox"> 用 Codex 导读新论文</label><button class="fr-refresh" type="button" aria-describedby="fr-result"><span aria-hidden="true">↻</span><span>更新前沿</span></button></div></div>',
    '<div class="fr-notice" id="fr-result" role="status" aria-atomic="true"></div>',
    '<div class="fr-hero" hidden></div>',
    '<div class="fr-tabs" role="group" aria-label="筛选前沿论文"></div>',
    '<div class="fr-list"></div><div class="fr-notes"></div>',
    '<dialog class="fr-dialog" aria-label="论文导读"><div class="fr-dialog-bar"><span></span><button aria-label="关闭导读">×</button></div>',
    '<article></article></dialog>'
  ].join("");
  const $=selector=>root.querySelector(selector);
  const modal=$(".fr-dialog"),body=$(".fr-dialog article"),list=$(".fr-list"),hero=$(".fr-hero");
  $(".fr-masthead").prepend(researchBar());
  const coverStory=$(".fr-cover-story");
  coverStory.onclick=()=>{
    if(tab!==tabs[0]){tab=tabs[0];render();}
    hero.querySelector("h2 button")?.focus({preventScroll:true});
    $(".fr-masthead").scrollIntoView({block:"start"});
  };
  const refresh=$(".fr-refresh"),notice=$(".fr-notice");
  const briefs=$(".fr-codex input"), query=$("#fr-terms");
  const defaults=()=> (window.YanXiProfile?.keywords || []).join("，");
  query.value=defaults();
  $(".fr-reset").onclick=()=>{query.value=defaults();query.focus();};
  query.addEventListener("keydown",event=>{
    if(event.key==="Enter" && !event.isComposing){event.preventDefault();load(true);}
  });
  let data=null, ideas=[], current=null, variant="", tab=tabs[0], added=new Set(), lastRead=0;
  const buttons=tabs.map(name=>button(name,()=>{tab=name;render();}));
  $(".fr-tabs").append(...buttons);
  $(".fr-dialog-bar button").onclick=()=>modal.close();
  modal.addEventListener("click",e=>{if(e.target.closest('a[href^="#"]'))modal.close();});
  modal.onclose=()=>{current=null;};

  function paperAction(item){
    if(!item.personal_id)return addButton(item,"frontier");
    const label=item.has_fulltext===false?"查看题录":item.has_fulltext?"阅读原文":"打开论文";
    return link(label,paperUrl(item.personal_id,item.has_fulltext));
  }
  function actions(item,focus=false){
    const row=element("div",undefined,focus?"fr-buttons":"fr-tail");
    if(focus)row.append(button("查看导读 →",()=>detail(item),"primary"));
    row.append(button("与我的研究关联",()=>detail(item,"idea")));
    row.append(paperAction(item));
    return row;
  }
  function heroView(item) {
    hero.replaceChildren();
    hero.hidden=!item;
    if(!item)return;
    const info=element("div",undefined,"fr-lead");
    const title=element("h2");
    title.append(button(item.headline,()=>detail(item)));
    const meta=statusLine(item,true,added.has(item.id));
    meta.append(sources(item));
    info.append(meta,title,titleLine(item));
    if(item.contribution)info.append(element("p",item.contribution,"fr-lede"));
    info.append(actions(item,true));
    hero.append(info,researchPanel(item,{kind:"frontier",hero:true}));
  }
  function row(item,index){
    const article=element("article",undefined,"fr-entry");
    const main=element("div",undefined,"fr-main");
    const title=element("h3");
    title.append(button(item.headline,()=>detail(item,tab==="研究灵感"?"idea":"brief")));
    const meta=statusLine(item,false,tab!=="研究灵感" && added.has(item.id));
    meta.prepend(element("span",String(index+1).padStart(2,"0"),"fr-number"));
    meta.append(sources(item));
    main.append(meta,title,titleLine(item));
    if(tab==="研究灵感"&&item.question&&item.question!==item.inspiration){
      main.append(element("p",item.question,"fr-match"));
    }
    if(tab==="为你推荐"&&item.matches.length){
      const m=item.matches[0];
      main.append(element("p","关联阅读 · "+m.name+"  /  "+m.terms.join("、"),"fr-match"));
    }
    main.append(actions(item));
    article.append(main,researchPanel(item,{kind:"frontier"}));
    return article;
  }
  function render(){
    if(!data)return;
    if(tab==="新增"&&!added.size)tab=tabs[0];
    const lead=data.items.find(p=>p.id===data.lead_id)||data.items[0];
    coverStory.hidden=!lead;
    coverStory.querySelector("strong").textContent=lead?.topic||"";
    heroView(tab===tabs[0]?lead:null);
    buttons.forEach((b,i)=>{
      b.setAttribute("aria-pressed",String(tabs[i]===tab));
      if(tabs[i]==="新增"){
        b.hidden=!added.size;
        b.textContent="新增 "+added.size;
      }
      if(i===tabs.length-1)b.textContent="研究灵感"+(ideas.length?" "+ideas.length:"");
    });
    let items=data.items;
    let empty="本期暂无符合条件的论文。";
    if(tab==="本期精选")items=items.filter(item=>item!==lead);
    else if(tab==="新增")items=items.filter(item=>added.has(item.id));
    else if(tab==="研究灵感"){items=ideas;empty="在「与我的研究关联」中收藏灵感，留住启发和来源。";}
    else if(tab==="为你推荐"){
      items=items.filter(x=>x.matches.length).sort((a,b)=>b.matches[0].score-a.matches[0].score);
      empty="当前没有足够的匹配依据。在论文库标记「略读」或「精读」后再来看看。";
    } else items=items.filter(x=>x.impact===tab);
    list.replaceChildren(...items.map(row));
    if(!items.length && tab!==tabs[0])list.append(element("p",empty,"empty"));
    const note=element("details");
    note.append(element("summary","选文与推荐依据"),
      element("p","从 OpenAlex 和 Crossref 查找近 90 天的论文。填写关键词后也会检索 arXiv，保留标题或摘要命中任一关键词的结果，并优先显示关注的刊物或会议。“新增”表示相对上期首次出现。切换检索词后重新计数。"),
      element("p","「为你推荐」根据个人阅读标记，在本地比较已标记为「略读」「精读」的论文标题和摘要，优先展示与精读论文相关的研究。研究灵感只供探索。"));
    $(".fr-notes").replaceChildren(note);
  }

  async function save(item,btn) {
    btn.disabled=true;
    try{
      const base="/api/library/frontier/ideas";
      if(item.saved){
        const res=await localFetch(base+"/"+encodeURIComponent(item.id),{method:"DELETE"});
        if(!res.ok)throw Error("取消收藏失败，请重试。");
      } else await api(base,{id:item.id});
      item.saved=!item.saved;
      for(const article of data.items)if(article.id===item.id)article.saved=item.saved;
      ideas=(await api(base)).items;
      if(current===item)detail(item,"idea");
      render();
    }catch(error){btn.textContent=error.message;}
    finally{btn.disabled=false;}
  }
  function detail(item,view="brief"){
    current=item;
    const idea=view==="idea";
    $(".fr-dialog-bar span").textContent=idea?"与我的研究关联":item.brief_source||"论文导读";
    body.replaceChildren(statusLine(item),element("h2",item.headline),element("p",item.title,"fr-title"));
    if(idea){
      const section=element("section",undefined,"fr-question");
      const insight=currentInsight(item);
      section.append(element("h3","值得追问"),element("p",item.question),
        element("p",insight.why),element("p",insight.idea));
      body.append(section,element("h3","相关的已读论文"));
      if(!item.matches.length)body.append(element("p","暂未发现可靠匹配，收藏后可从原文继续探索。"));
      for(const m of item.matches){
        const line=element("div",undefined,"fr-related");
        const text=element("div");
        const related=link(m.name,paperUrl(m.id,m.has_fulltext));related.title=m.title;
        text.append(related,element("p",m.topic+" · "+(m.proof?"相关概念 ":"共同词汇 ")+m.terms.join("、")));
        if(m.proof)text.append(element("p",m.proof,"fr-proof"));
        line.append(text,link("查看图谱 →","#papers?scope=all&focus="+encodeURIComponent(m.id)));
        body.append(line);
      }
      body.append(element("small","本地分析了 "+item.read_count+" 篇已读论文。关联依据来自标题和摘要，左侧是新论文用词，右侧是已读论文用词。"));
    } else {
      const authors=(item.authors||[]).join("、");
      if(authors)body.append(element("p",authors,"fr-authors"));
      for(const [name,key] of [["研究问题","problem"],["核心工作","contribution"],["结果与局限","impact_note"],["选读理由","reason"]]){
        if(item[key])body.append(element("h3",name),element("p",item[key]));
      }
      body.append(element("h3","研究启发"),element("p",currentInsight(item).idea));
      if(item.abstract){
        const more=element("details");
        more.append(element("summary","原文摘要"),element("p",item.abstract));body.append(more);
      }
    }
    if(item.preprint_month)body.append(element("small","预印本首发于 "+item.preprint_month+"，引用数为累计值。"));
    body.append(sources(item));
    const controls=element("div",undefined,"fr-buttons fr-actions");
    const toggle=button(idea?"查看导读":"与我的研究关联",()=>detail(item,idea?"brief":"idea"));
    if(idea)controls.append(button(item.saved?"取消收藏":"收藏研究灵感",e=>save(item,e.currentTarget),"primary"));
    controls.append(toggle,paperAction(item));
    body.append(controls);
    if(!modal.open)modal.showModal();
    modal.scrollTop=0;
  }
  window.addEventListener("paper-added",({detail:event})=>{
    if(!data)return;
    for(const item of [...data.items,...ideas])if(item.id===event.item.id){
      item.personal_id=event.paper.id;
      item.has_fulltext=event.paper.has_fulltext??false;
    }
    if(modal.open && current?.id===event.item.id){
      body.querySelector(".fr-actions .discover-action")?.replaceWith(paperAction(current));
    }
    render();
  });
  function report(feed,update,date){
    const state=feed.refresh_status;
    const stamp=date?.toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",month:"2-digit",day:"2-digit",
      hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
    let summary="";
    if(state==="cached"){
      summary="刚刚已更新，"+feed.retry_after+" 秒后可重新联网检查";
    }else if(state==="busy"||state==="empty"||state==="failed"){
      summary=state==="failed"?"更新失败":state==="empty"?"本次未取得新数据":"";
    }else if(feed.source!=="empty"){
      const fields=[update?(state==="partial"?"部分更新":"更新完成"):"上次更新",stamp];
      if(feed.added_ids)fields.push(added.size?"新增 "+added.size+" 篇":"暂无新增");
      if(feed.metrics_changed)fields.push(feed.metrics_changed+" 篇指标有变化");
      fields.push("共 "+feed.items.length+" 篇");
      summary=fields.filter(Boolean).join(" · ");
    }
    notice.dataset.state=state||"";
    const scope=feed.items.length ? "当前结果 · "+(feed.keywords?.join("、") || "全部学科") : "";
    notice.textContent=[scope,summary,feed.notice].filter(Boolean).join("　");
  }

  async function load(update=false, focusId=null){
    if(refresh.disabled)return;
    const keywords=query.value.split(/[,，;；、]/).map(x=>x.trim()).filter(Boolean);
    if(update && (keywords.length>12 || keywords.some(k=>k.length>80))){
      notice.dataset.state="failed";
      notice.textContent="最多填写 12 个关键词，每个关键词不超过 80 字。";
      return;
    }
    const generate=update && !$(".fr-codex").hidden && briefs.checked;
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),generate?145000:25000);
    refresh.disabled=briefs.disabled=true;
    query.disabled=$(".fr-reset").disabled=update;
    refresh.setAttribute("aria-busy",String(update));
    refresh.lastElementChild.textContent=update?"更新中…":"更新前沿";
    notice.dataset.state="loading";
    notice.textContent=update?"正在检索近期论文，可继续阅读。":"正在整理本期论文…";
    const slow=setTimeout(()=>{
      if(update)notice.textContent=generate?"正在核对论文并生成导读，请稍候。":"还在等待论文来源响应，暂时无法连接的来源会保留上期内容。";
    },7000);
    try{
      const path="/api/library/frontier";
      const {signal}=controller;
      const [feed,kept]=await Promise.all([
        update?api(path+"/refresh",{manual:true,generate_briefs:generate,keywords},signal):api(path,undefined,signal),
        update && data?{items:ideas}:api(path+"/ideas",undefined,signal).catch(()=>null)
      ]);
      $(".fr-codex").hidden=!feed.codex_briefs;
      data=feed;
      if(update)tab=tabs[0];
      if(kept)ideas=kept.items;
      added=new Set(data.added_ids||[]);
      lastRead=Date.now();
      const stamp=$(".fr-date"),date=data.fetched_at && new Date(data.fetched_at);
      stamp.hidden=!date||!Number.isFinite(date.getTime());
      if(!stamp.hidden){
        const format={timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit"};
        stamp.dateTime=date.toISOString();
        stamp.textContent=date.toLocaleDateString("zh-CN",format).replaceAll("/",".");
        stamp.title="更新于 "+date.toLocaleString("zh-CN",{...format,hour:"2-digit",minute:"2-digit"});
        stamp.setAttribute("aria-label",stamp.title);
      }
      render();
      report(feed,update,stamp.hidden?null:date);
      if(!kept)notice.append("　暂时无法读取收藏的灵感。");
      if(focusId && !root.hidden && new URLSearchParams(location.hash.split("?")[1]).get("paper")===focusId){
        const match=feed.items.find(item=>item.id===focusId);
        if(match)detail(match);
        else notice.append("　推荐列表已更新，这篇论文已不在本期。");
      }
    }catch(error){
      notice.dataset.state="failed";
      const reason=controller.signal.aborted?"请求超时，请稍后重试。":
        error instanceof SyntaxError?"本地服务返回异常，请稍后重试。":error.message;
      notice.textContent=(update?"更新失败":"加载失败")+(data?"，已保留当前内容。":"。")+reason;
    }finally{
      clearTimeout(timeout);
      clearTimeout(slow);
      refresh.disabled=briefs.disabled=query.disabled=$(".fr-reset").disabled=false;
      refresh.setAttribute("aria-busy","false");
      refresh.lastElementChild.textContent="更新前沿";
    }
  }
  refresh.onclick=()=>load(true);
  // Pick up a scheduled edition when returning to the cover, without interrupting reading.
  document.addEventListener("visibilitychange",()=>{
    if(!document.hidden&&!root.hidden&&!modal.open&&window.scrollY<100&&Date.now()-lastRead>300000)load();
  });
  return {
    open(focusId){
      if(!$(".fr-cover svg")) $(".fr-cover").append(waveCover());
      window.scrollTo(0,0);
      load(false,focusId);
    },
    close(){if(modal.open)modal.close();},
  };
}
