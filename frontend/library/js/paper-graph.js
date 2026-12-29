import {api,element,safeLink} from "./library.js";
import {addButton,paperLink,matchesPaper} from "./discovery.js";
import {readingStates as statuses} from "/reading/research.js";
import {groupPapers} from "./paper-map.js";
import {makeCanvas} from "./graph-canvas.js";

const modes = '<div class="pg-modes" role="group" aria-label="图谱分组"><button data-mode="group" title="按个人阅读标记分组">个人标记</button><button data-mode="topic">论文主题</button></div>';
const title = '<h2><svg aria-hidden="true" viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M6 7l12 5-11 6z"/><circle cx="6" cy="6" r="3"/><circle cx="18" cy="12" r="3"/><circle cx="7" cy="18" r="2.5"/></svg><span>知识图谱</span></h2>';
const markup = [
  '<div class="pg-toolbar">',title,modes,
  '<button class="pg-open" aria-label="展开图谱"><svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M2 7V2h5m4 0h5v5M2 11v5h5m4 0h5v-5"/></svg>展开</button></div>',
  '<div class="pg-map"></div><div class="pg-keys" aria-label="分组筛选"></div><div class="pg-foot"><span></span><button>查看关联 ↗</button></div>',
  '<dialog class="pg-dialog" aria-label="论文知识图谱">',
  '<div class="pg-toolbar">',title,modes,'<button class="pg-trace" hidden>引用脉络</button><button class="pg-back">← 返回全图</button><button class="pg-close" aria-label="关闭图谱">×</button></div>',
  '<section class="pg-path" aria-label="引用脉络" hidden></section>',
  '<div class="pg-body"><div class="pg-frame"><div class="pg-map"></div><div class="pg-controls">',
  '<div class="pg-legend"><span>引用</span><span>文本相似</span><span>共享组件</span></div>',
  '<div><button aria-label="缩小">−</button><output>100%</output><button aria-label="放大">＋</button><button>复位</button></div></div></div>',
  '<aside class="pg-info"><input type="search" placeholder="查找论文名称或编号" aria-label="图谱中查找论文"><div class="pg-panel"></div></aside></div></dialog>'
].join("");

const names={cites:"引用",similar:"文本相似",shares_component:"共享组件"};
const markLabel = n => "个人标记「" + statuses[n.status] + "」";
const other=(e,id)=>e.source===id?e.target:e.source;
const asTitle=node=>node.short_name||node.title;

function button(text,action,cls){
  const node=element("button",text,cls);
  node.onclick=action;
  return node;
}
const directions={out:"本文引用",in:"引用本文",similar:"文本相似",shares_component:"共享组件"};
const category=(e,id)=>e.type==="cites"?(e.source===id?"out":"in"):e.type;

export function mountPaperGraph(root,changeList,scope){
  function readLink(node, label) {
    const action = node.is_public ? "查看来源 ↗" : node.has_fulltext ? "阅读原文" : "查看题录";
    const link = paperLink(node, label || action);
    if (label) link.title = action;
    return link;
  }
  const placeholder=root.firstElementChild;
  const box=element("div",undefined,"pg-widget");
  box.innerHTML=markup;
  box.hidden=true;
  root.append(box);
  const $=s=>box.querySelector(s);
  const dialog=$("dialog"),panel=$(".pg-panel"),search=$(".pg-info input");
  const foot=$(".pg-foot"),back=$(".pg-back");
  let version=0, nodes=[], byId=new Map(), edges=[], connections=new Map(), groups=[];
  let mode="group",filter=null,selected=null,hover=null,center=null,edge=null,kind="";
  let matches=new Set(),visible=null;
  let evidenceReturn=null;
  const path=$(".pg-path"),trace=$(".pg-trace");
  let trail=null;
  const activeCanvas=()=>dialog.open ? full : mini;
  // Classic papers have a distinct map color but still belong to a personal reading group.
  function belongs(node, key) {
    if (mode === "group" && (key === "read" || key === "unread")) {
      return !node.is_public && (node.status === "to_read" ? "unread" : "read") === key;
    }
    return node[mode] === key;
  }
  function rebuildGroups() {
    groups = groupPapers(nodes, mode);
    for (const group of groups) {
      group.members = mode === "group" ? nodes.filter(n => belongs(n, group.key)) : group.items;
      if (mode === "group" && group.key === "classic") group.name = "其中经典";
    }
  }
  const groupName=()=>groups.find(g=>g.key===filter)?.name;
  const currentMatches=()=>new Set(nodes.filter(n=>(!visible || visible.has(n.id))&&(!filter||belongs(n,filter))).map(n=>n.id));
  const visibleLinks=id=>(connections.get(id)||[]).filter(e=>matches.has(other(e,id)));
  const neighbors=id=>visibleLinks(id).filter(e=>!kind||category(e,id)===kind);
  const byName=(a,b)=>asTitle(a).localeCompare(asTitle(b),"zh");
  // Use the same three distinct peers in the preview and on the group map.
  function featuredLinks(id) {
    const list=neighbors(id),result=[],seen=new Set();
    const add=e=>{
      if(e && !seen.has(other(e,id)) && result.length<3){result.push(e);seen.add(other(e,id));}
    };
    for(const key of Object.keys(directions))add(list.find(e=>category(e,id)===key&&!seen.has(other(e,id))));
    list.forEach(add);
    return result;
  }
  const events={
    state(){
      const featured=matches.size<nodes.length;
      const active=selected || hover || (featured&&matches.size===1?[...matches][0]:null);
      return {active,hover,match:matches,featured,filter,selectedEdge:edge,links:edge?[edge]:active?(center?neighbors(active):featuredLinks(active)):[]};
    },
    hover(id){
      hover=id;
      activeCanvas().highlight();
      updateFooter();
    },
    select(id){
      if(id===null && center){return showAll();}
      hover=null;
      if(!id || selected!==id)kind="";
      edge=null;selected=id;
      if(center && center!==id)center=id;
      search.value="";
      if(id && filter && !belongs(byId.get(id),filter))filter=null;
      sync(!!center);
    },
    filter(key){
      filter=filter===key ? null : key;
      selected=hover=center=edge=null;
      search.value=kind="";
      sync(true);
    },
    focus(id){expand(id,true);},
    edge(item,id){
      if(id!==selected)kind="";
      selected=id;
      edge=item;
      if(!dialog.open) expand(id,false,item);
      else {search.value="";sync(false);}
    },
    zoomed(value){$("output").textContent=value+"%";}
  };
  const mini=makeCanvas($(".pg-map"),false,events);
  const full=makeCanvas($("dialog .pg-map"),true,events);

  function updateFooter(){
    const id=selected||hover||(matches.size===1?[...matches][0]:null);
    const paper=byId.get(id);
    $(".pg-keys").hidden=!!paper;
    foot.hidden=!paper;
    for(const key of box.querySelectorAll(".pg-keys button"))key.setAttribute("aria-pressed",String(filter===key.dataset.group));
    foot.querySelector("span").textContent=paper ?
      [asTitle(paper),paper.topic,connections.get(id).length+" 条关联"].join(" · ") :
      "";
    foot.querySelector("button").hidden=!selected && matches.size!==1;
  }
  function draw(){
    const peers=center ? [...new Set(neighbors(center).map(e=>other(e,center)))].map(id=>byId.get(id)) : [];
    const keys=$(".pg-keys");
    const scroll=keys.scrollLeft;
    keys.replaceChildren();
    const more=element("select");
    more.setAttribute("aria-label","选择论文主题");
    more.append(new Option("全部主题",""));
    for(const g of groups){
      more.append(new Option(g.name+" · "+g.members.length,g.key));
      const key=button(g.name,()=>events.filter(g.key));
      key.dataset.group=g.key;
      key.style.setProperty("--dot",g.color);
      key.append(element("b",g.members.length));
      keys.append(key);
    }
    if(mode==="topic"){
      more.value=filter||"";
      more.onchange=()=>events.filter(more.value||null);
      keys.append(more);
    }
    keys.scrollLeft=scroll;
    activeCanvas().draw({groups,center:byId.get(center),peers,topics:mode==="topic",edges});
  }
  function sync(redraw){
    matches=currentMatches();
    changeList();
    if(redraw)draw();else activeCanvas().highlight();
    updateFooter();
    if(dialog.open)renderPanel();
  }
  function switchMode(next, keepFilter=false){
    mode=next;
    root.dataset.mode=mode;
    for(const b of box.querySelectorAll("[data-mode]")) b.setAttribute("aria-pressed",String(b.dataset.mode===mode));
    rebuildGroups();
    if(!keepFilter || !groups.some(g=>g.key===filter))filter=null;
    if(selected && filter && !belongs(byId.get(selected),filter))selected=null;
    hover=edge=center=null;
    kind=search.value="";
    sync(true);
  }
  function showAll(){
    center=selected=hover=edge=filter=null;
    kind=search.value="";
    sync(true);
  }
  function expand(id,focus=false,relation=null){
    hover=null;
    selected=id;
    center=focus ? id : null;
    edge=relation;
    search.value=kind="";
    if(!dialog.open)dialog.showModal();
    sync(true);
  }

  function dates(paper,peer=null,incoming=false){
    const row=element("div",undefined,"pg-dates");
    const info=paper.timeline;
    if(!info?.dates.length){
      row.append(element("small",info?"发表时间未知":"时间更新失败，请刷新"));
      return row;
    }
    for(const date of info.dates){
      const line=element("span");
      const when=element("time",date.value);
      when.dateTime=date.value;
      line.append(when," ",date.url && safeLink(date.source+" ↗",date.url)||element("small",date.source));
      row.append(line);
    }
    const anchor=peer?.timeline;
    let note="";
    if(info.conflict)note="时间不一致，请核对预印本与正式出版时间";
    else if(anchor?.year && !anchor.conflict){
      if(anchor.year===info.year)note="同年，不推断先后";
      else if(incoming ? info.year<anchor.year : info.year>anchor.year)note="年份与引用顺序不符，请核对版本";
    }
    if(note)row.append(element("small",note,"pg-date-note"));
    return row;
  }

  function relationRow(n,e,preview=false){
    const to=byId.get(other(e,n.id)),direction=category(e,n.id);
    const inspect=()=>{
      evidenceReturn={id:n.id,peer:to.id,direction,preview,scroll:panel.scrollTop};
      events.edge(e,n.id);
      panel.querySelector(".pg-return")?.focus({preventScroll:true});
    };
    const item=element("div",undefined,"pg-peer");
    item.dataset.peer=to.id;
    item.dataset.kind=direction;
    if(preview || e.type!=="cites"){
      const btn=button(undefined,inspect,"pg-line");
      btn.append(element("span",asTitle(to)),element("small",directions[direction]+" ›"));
      btn.title=to.title;
      item.append(btn);
    }else{
      item.classList.add("pg-time-item");
      item.dataset.paper=to.id;
      const link=readLink(to,asTitle(to)+" ↗");
      link.title=to.title;
      const flag=dateFlag(to,n,direction);
      const year=element("small",[to.timeline?.year,flag].filter(Boolean).join(" · "));
      if(flag)year.className="pg-date-note";
      const check=button("证据 ›",inspect,"pg-check");
      check.setAttribute("aria-label","核对"+asTitle(byId.get(e.source))+"引用"+asTitle(byId.get(e.target))+"的证据");
      item.append(link,year,check);
    }
    return item;
  }
  function filterRelations(type){
    kind=kind===type?"":type;
    sync(!!center);
    panel.querySelector(".pg-types [data-kind="+type+"]")?.focus({preventScroll:true});
  }
  function timeline(n,refs){
    const hidden=connections.get(n.id).length-refs.length;
    if(!refs.length)return element("p",hidden?"当前筛选隐藏了 "+hidden+" 条关联。":"当前图谱暂无记录","pg-timeline pg-muted");
    const box=element("details",undefined,"pg-timeline");
    const summary=element("summary");
    summary.append(element("span","全部关联 · "+refs.length),element("span","收起关联"));
    box.open=Boolean(kind);
    if(kind)summary.onclick=event=>{event.preventDefault();filterRelations(kind);};
    box.append(summary);
    if(!kind && !refs.some(e=>e.type==="cites"))box.append(element("small","引用关系 · 当前图谱暂无记录"));
    for(const [key,label] of Object.entries(directions)){
      if(kind && key!==kind)continue;
      const items=refs.filter(e=>category(e,n.id)===key);
      if(!items.length)continue;
      const section=element("section");
      section.dataset.direction=key;
      if(key==="out"||key==="in"){
        const peer=e=>byId.get(other(e,n.id));
        items.sort((a,b)=>(peer(a).timeline?.year??Infinity)-(peer(b).timeline?.year??Infinity)||byName(peer(a),peer(b)));
        if(!kind)section.append(element("h4",label+" · "+items.length));
      }
      for(const e of items)section.append(relationRow(n,e));
      box.append(section);
    }
    if(hidden)box.append(element("p","当前筛选隐藏了 "+hidden+" 条关联。","pg-muted"));
    return box;
  }

  function paperButton(n){
    const btn=button(asTitle(n),()=>events.select(n.id),"pg-line");
    btn.append(element("small",n.venue || (n.is_public ? "平台推荐" : markLabel(n))));
    btn.title=n.title;
    return btn;
  }
  function overview(){
    panel.append(element("h3","当前范围 · "+nodes.length+" 篇论文"));
    for(const g of groups){
      const btn=button(g.name,()=>events.filter(g.key),"pg-line pg-group");
      btn.style.setProperty("--dot",g.color);
      btn.setAttribute("aria-pressed",String(filter===g.key));
      btn.append(element("b",g.members.length));
      panel.append(btn);
    }
    if(filter){
      const g=groups.find(g=>g.key===filter);
      panel.append(element("h3",g.name+" · "+g.members.length+" 篇"));
      for(const n of [...g.members].sort(byName))panel.append(paperButton(n));
      return;
    }
    panel.append(element("h3","论文关联"));
    for(const [type,label] of Object.entries(names)){
      const count=edges.filter(e=>e.type===type).length;
      const row=element("p",label,"pg-line");
      row.append(element("b",count+" 条"));
      panel.append(row);
    }
    panel.append(element("p","圆点越大，OpenAlex 被引次数越多。单击可查看最多三条关联，双击展开全部。箭头指向被引用的论文，点线条可核对依据。","pg-muted"),
      element("p",mode==="group"?"已读包括已略读、已精读和值得再读。经典论文也计入已读或待读，可单独筛选。":"优先使用推荐目录的主题标签，其余根据标题与可用摘要中的关键词归类。","pg-muted"));
    if(nodes.some(n=>n.is_public))panel.append(element("p","空心节点是平台推荐，保存题录到论文库后变成实心节点。","pg-muted"));
  }
  function detail(n){
    const refs=visibleLinks(n.id);
    const identity=element("details",undefined,"pg-identity");
    const summary=element("summary");
    summary.title=n.title;
    summary.append(element("h3",asTitle(n)));
    identity.append(summary);
    if(n.title!==asTitle(n))identity.append(element("p",n.title));
    identity.append(element("p",[n.is_public?"平台推荐":markLabel(n),n.is_classic?"经典":"",
      n.cited_by_count!=null?"OpenAlex 被引 "+n.cited_by_count+" 次":"被引次数未知"].filter(Boolean).join(" · "),"pg-muted"),
      element("p",n.reason||n.topic_reason,"pg-muted"),dates(n));
    const year=n.timeline?.conflict?"年份待核":n.timeline?.year;
    const venue=[n.venue,year&&!n.venue?.includes(String(year))?year:""].filter(Boolean).join(" ");
    const meta=element("p",[venue,n.topic].filter(Boolean).join(" · "),"pg-meta");
    const actions=element("div",undefined,"pg-actions");
    actions.append(readLink(n));
    if(n.is_public)actions.append(addButton(n));
    if(refs.length||center)actions.append(button(center?"回到分组":"聚焦此篇",()=>{
      center=center?null:n.id;
      sync(true);
    }));
    panel.append(identity,meta,actions);
    const tabs=element("div",undefined,"pg-types");
    tabs.setAttribute("role","group");
    tabs.setAttribute("aria-label","当前图谱内的关联");
    for(const [type,label] of Object.entries(directions)){
      const count=refs.filter(e=>category(e,n.id)===type).length;
      if(!count)continue;
      const tab=button(undefined,()=>filterRelations(type));
      tab.dataset.kind=type;
      tab.title="筛选当前图谱中的「"+label+"」";
      tab.append(element("b",count),element("span",label));
      tab.setAttribute("aria-pressed",String(kind===type));
      tabs.append(tab);
    }
    if(tabs.childElementCount)panel.append(tabs);
    panel.append(timeline(n,refs));
    if(!kind && refs.length){
      const preview=element("div",undefined,"pg-preview");
      for(const e of featuredLinks(n.id))preview.append(relationRow(n,e,true));
      panel.append(preview);
    }
  }
  function evidence(item){
    panel.append(button("← 返回论文",()=>{
      const previous=evidenceReturn;
      edge=null;
      sync(false);
      if(previous && previous.id===selected)restoreTimeline(previous,"button");
    },"pg-return"),element("h3","关联依据"));
    appendEvidence(panel,item,byId.get(other(item,selected)));
  }
  function appendEvidence(target,item,peer=null){
    const a=byId.get(item.source), b=byId.get(item.target);
    target.append(element("strong",asTitle(a)+" "+(item.type==="cites"?"引用了":"与")+" "+asTitle(b)),
      element("p",names[item.type]+(item.type==="similar"?" · "+item.score.toFixed(3):""),"pg-why"),
      element("p",item.reason,"pg-muted"));
    let peerRecord=null;
    for(const ref of item.evidence){
      const n=byId.get(ref.paper_id);
      const block=element("div",undefined,"pg-evidence");
      const link=readLink(n,asTitle(n)+" ↗");
      const label=ref.source==="OpenAlex · referenced_works"?"核对 OpenAlex 参考文献":ref.source;
      const url=ref.url && safeLink(label+" ↗",ref.url);
      block.append(link,element("p",ref.quote),url||element("small",ref.source));
      if(n===peer && !peerRecord){
        peerRecord=block;
        if(ref.quote!==n.title)link.textContent=n.title+" ↗";
      }
      target.append(block);
    }
    if(peer){
      if(!peerRecord){
        peerRecord=element("div",undefined,"pg-evidence");
        peerRecord.append(readLink(peer,peer.title+" ↗"));
        target.append(peerRecord);
      }
      peerRecord.append(dates(peer,item.type==="cites"?byId.get(selected):null,item.target===selected));
    }
  }
  // Each pair is a real citation. Reading order is opposite to the citation arrow.
  function relatives(id,side,used){
    const incoming=side==="in";
    return (connections.get(id)||[]).filter(e=>e.type==="cites" &&
      (incoming ? e.target : e.source)===id && matches.has(other(e,id)) && !used.has(other(e,id)))
      .map(e=>({paper:byId.get(other(e,id)),edge:e}));
  }
  function dateFlag(p,anchor,side){
    const a=anchor?.timeline, b=p.timeline;
    if(!b?.year)return "年份未知";
    if(b.conflict)return "年份待核";
    if(!a?.year || a.conflict)return "";
    if(a.year===b.year)return "同年";
    return (side==="in"?b.year<a.year:b.year>a.year) ? "顺序待核" : "";
  }
  function branches(anchor,side,used,extend){
    const list=relatives(anchor.id,side,used);
    for(const item of list){
      const p=item.paper, flag=dateFlag(p,anchor,side);
      const next=extend && relatives(p.id,side,used).some(n=>!dateFlag(n.paper,p,side));
      // Rank only verified neighbors. Prefer distinct years and a traceable next hop.
      item.rank=[flag==="同年"?1:flag?2:0, next?0:1, p.topic===anchor.topic?0:1,
        Math.abs((anchor.timeline?.year||0)-(p.timeline?.year||0)), -(p.cited_by_count||0)];
    }
    return list.sort((a,b)=>{
      for(let i=0;i<a.rank.length;i++)if(a.rank[i]!==b.rank[i])return a.rank[i]-b.rank[i];
      return byName(a.paper,b.paper);
    });
  }
  function closeTrail(){
    trail=null;
    path.hidden=true;
    path.replaceChildren();
    dialog.classList.remove("pg-tracing");
    dialog.querySelector("h2 span").textContent="知识图谱";
    trace.textContent="引用脉络";
    trace.setAttribute("aria-expanded","false");
  }
  function openTrail(saved){
    trail=saved||[{id:selected}];
    dialog.classList.add("pg-tracing");
    dialog.querySelector("h2 span").textContent="引用脉络";
    trace.textContent="← 返回图谱";
    trace.setAttribute("aria-expanded","true");
    path.hidden=false;
    renderTrail();
    trace.focus({preventScroll:true});
  }
  function renderTrail(){
    if(!trail)return;
    if(!matches.has(selected)){closeTrail();return;}
    trail=trail.filter(s=>matches.has(s.id));
    const state=trail.at(-1);
    if(!state){closeTrail();return;}
    const root=byId.get(state.id),used=new Set([root.id]);
    const sides=["out","in"], choices={}, picks={};
    for(const side of sides)choices[side]=branches(root,side,used,true);
    // Reserve both immediate neighbors before extending; reciprocal citations cannot cause cycles.
    for(const side of state.last==="in"?["in","out"]:sides){
      const available=choices[side].filter(x=>!used.has(x.paper.id));
      const pick=available.find(x=>x.paper.id===state[side])||available[0];
      if(!pick)continue;
      used.add(pick.paper.id);
      picks[side]=pick;
    }
    const steps=[{paper:root,label:"当前论文"}];
    for(const side of sides){
      const first=picks[side];
      if(!first)continue;
      const term=side==="out"?"前驱":"后继";
      const insert=item=>side==="out"?steps.unshift(item):steps.push(item);
      insert({...first,label:"直接"+term,flag:dateFlag(first.paper,root,side)});
      const more=branches(first.paper,side,used,false);
      const second=more.find(x=>x.paper.id===state[side+"2"])||more[0];
      if(!second)continue;
      used.add(second.paper.id);
      insert({...second,label:"二级"+term,flag:dateFlag(second.paper,first.paper,side)});
    }
    const head=element("div",undefined,"pg-path-head");
    const heading=element("div");
    const headline=element("h3");
    headline.append(element("span",root.title||asTitle(root)),element("span",asTitle(root)));
    heading.append(headline,dates(root));
    head.append(heading);
    if(trail.length>1)head.append(button("← 上一步",()=>{
      trail.pop();renderTrail();
      (path.querySelector(".pg-undo")||trace).focus();
    },"pg-undo"));
    head.append(readLink(root));
    const plot=element("div",undefined,"pg-path-plot");
    const line=element("div",undefined,"pg-trail");
    const lower=element("div",undefined,"pg-path-lower");
    path.replaceChildren(head,plot,lower);
    function showProof(link,control){
      line.querySelectorAll(".pg-join").forEach(b=>b.setAttribute("aria-expanded",String(b===control)));
      const proof=element("div",undefined,"pg-proof");
      const close=button("← 返回分支",()=>{
        control.setAttribute("aria-expanded","false");
        showChoices();control.focus();
      },"pg-proof-back");
      proof.append(close);
      appendEvidence(proof,link);
      lower.replaceChildren(proof);
      close.focus({preventScroll:true});
      proof.scrollIntoView({block:"nearest"});
    }
    for(const [i,step] of steps.entries()){
      const p=step.paper, current=p===root;
      if(i){
        const prev=steps[i-1].paper;
        const link=step.edge?.source===p.id?step.edge:steps[i-1].edge;
        const join=button("引用",()=>{
          if(join.getAttribute("aria-expanded")==="true")lower.querySelector(".pg-proof-back").click();
          else showProof(link,join);
        },"pg-join");
        join.title=asTitle(p)+" 引用了 "+asTitle(prev)+" · 查看证据";
        join.setAttribute("aria-label",join.title);
        join.setAttribute("aria-expanded","false");
        line.append(join);
      }
      const card=current?element("div",undefined,"pg-stop is-current"):button("",()=>{
        // Slide the window along this path, retaining the papers the reader just followed.
        trail.push({id:p.id,out:steps[i-1]?.paper.id,in:steps[i+1]?.paper.id,
          out2:steps[i-2]?.paper.id,in2:steps[i+2]?.paper.id,last:i<steps.findIndex(x=>x.paper===root)?"in":"out"});
        renderTrail();
        path.querySelector(".pg-undo").focus({preventScroll:true});
        path.scrollTop=0;
      },"pg-stop");
      card.dataset.id=p.id;
      const venue=(p.venue||"").replace(/\s*\b(19|20)\d{2}\b\s*$/,"");
      const stamp=[p.timeline?.year||"年份未知",venue].filter(Boolean).join(" · ");
      card.title=[p.title,...(p.timeline?.dates||[]).map(d=>d.value+" "+d.source),current?"":"点击以此为中心"].filter(Boolean).join("\n");
      card.append(element("small",step.label),element("span",stamp),element("strong",asTitle(p)),
        element("span",p.topic||""));
      if(step.flag && p.timeline?.year)card.append(element("em",step.flag==="同年"?"同年，不分先后":step.flag));
      line.append(card);
    }
    plot.append(line,element("p",steps.length===1?"当前图谱暂无记录":
      "箭头指向被引用的论文。点连线查证据，点其他论文继续追溯。","pg-path-hint"));
    function showChoices(){
      lower.replaceChildren();
      for(const side of sides){
        const list=choices[side], chosen=picks[side]?.paper;
        const group=element("section",undefined,"pg-branches");
        group.dataset.side=side;
        const label=side==="out"?"本文引用的工作":"引用本文的工作";
        const title=element("h4",label);
        title.append(element("small",list.length+" 篇"));
        const rows=element("div",undefined,"pg-options");
        group.append(title,rows);lower.append(group);
        if(!list.length)rows.append(element("p","当前图谱暂无记录"));
        list.sort((a,b)=>Number(b.paper===chosen)-Number(a.paper===chosen)||
          (a.paper.timeline?.year??Infinity)-(b.paper.timeline?.year??Infinity)||byName(a.paper,b.paper));
        for(const {paper:p} of list){
          const opt=button("",()=>{
            if(chosen===p)return;
            state[side]=p.id;state.last=side;
            delete state[side+"2"];
            renderTrail();
            path.querySelector('[data-side="'+side+'"] .pg-option[aria-pressed=true]').focus({preventScroll:true});
            path.scrollTop=0;
          },"pg-option");
          opt.dataset.id=p.id;
          opt.setAttribute("aria-pressed",String(chosen===p));
          opt.title=p.title;
          const flag=dateFlag(p,root,side);
          opt.append(element("span",p.timeline?.year||"未知"),element("b",asTitle(p)),
            element("small",flag||p.topic||""),element("span",chosen===p?"✓":""));
          rows.append(opt);
        }
      }
    }
    showChoices();
    lower.setAttribute("aria-label","切换引用分支");
    const hidden=connections.get(root.id).filter(e=>e.type==="cites"&&!matches.has(other(e,root.id))).length;
    path.append(element("p",(hidden?"当前筛选隐藏了 "+hidden+" 条引用关系。":"")+
      "选择列表中的论文切换分支。仅展示库内可核实的引用，引用不代表技术继承。","pg-path-note"));
  }
  function restoreTimeline(previous,selector){
    const list=panel.querySelector(previous.preview?".pg-preview":".pg-timeline");
    if(!list)return;
    const origin=[...list.querySelectorAll(".pg-peer")].find(el=>
      el.dataset.peer===previous.peer && el.dataset.kind===previous.direction);
    if(!origin)return;
    if(!previous.preview)list.open=true;
    panel.scrollTop=previous.scroll;
    const target=origin.querySelector(selector);
    target?.focus({preventScroll:true});
    revealTimelineFocus();
  }
  function revealTimelineFocus(){
    const target=document.activeElement;
    if(!dialog.open || !panel.contains(target) || !target.closest(".pg-peer"))return;
    const rect=target?.getBoundingClientRect(),bounds=panel.getBoundingClientRect();
    if(rect && (rect.top<Math.max(0,bounds.top)||rect.bottom>Math.min(innerHeight,bounds.bottom))){
      target.scrollIntoView({block:"nearest"});
    }
  }
  function renderPanel(){
    if(!edge)evidenceReturn=null;
    dialog.classList.toggle("pg-detail-mode",Boolean(selected));
    back.hidden=!(selected||filter||search.value);
    panel.replaceChildren();
    panel.scrollTop=0;
    const needle=search.value.trim().toLowerCase();
    trace.hidden=Boolean(needle || edge || !selected);
    if(trace.hidden && trail)closeTrail();
    else if(trail)renderTrail();
    if(needle){
      const found=nodes.filter(n=>matchesPaper(n,needle));
      panel.append(element("h3",found.length+" 篇匹配的论文"));
      for(const n of found.sort(byName))panel.append(paperButton(n));
    } else if(edge)evidence(edge);
    else if(selected)detail(byId.get(selected));
    else overview();
  }

  new ResizeObserver(revealTimelineFocus).observe(panel);
  let dateRequest=0;
  window.addEventListener("bibliography-saved",async ({detail})=>{
    if(root.closest("[hidden]") || box.hidden)return;
    const request=++dateRequest, current=version;
    try{
      const data=await api("/api/library/graph?scope="+scope);
      if(current!==version || request!==dateRequest)return;
      for(const paper of data.nodes){
        const existing=byId.get(paper.id);
        if(existing)existing.timeline=paper.timeline;
      }
      if(dialog.open && selected && !edge)renderPanel();
    }catch{
      if(current===version && request===dateRequest){
        const changed=byId.get(detail?.id);
        if(changed)changed.timeline=null;
        if(dialog.open && selected && !edge)renderPanel();
      }
    }
  });

  for(const b of box.querySelectorAll("[data-mode]"))b.onclick=()=>switchMode(b.dataset.mode);
  $(".pg-open").onclick=()=>expand(selected || (matches.size===1?[...matches][0]:null));
  $(".pg-foot button").onclick=()=>expand(selected||[...matches][0],true);
  back.onclick=showAll;
  trace.onclick=()=>{
    if(!trail)openTrail();
    else {closeTrail();draw();trace.focus();}
  };
  $(".pg-close").onclick=()=>dialog.close();
  dialog.addEventListener("close",()=>{
    closeTrail();
    center=hover=edge=null;
    kind=search.value="";
    sync(true);
  });
  dialog.addEventListener("click",e=>{
    if(!e.target.closest("a[href^='#source'], a[href^='#papers']") || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey)return;
    const item=e.target.closest(".pg-peer");
    if(trail)history.replaceState({...history.state,graphReturn:{
      root:root.id,route:location.hash,id:selected,center,mode,filter,trail
    }},"");
    if(item)history.replaceState({...history.state,graphReturn:{
      root:root.id,route:location.hash,id:selected,center,mode,filter,kind,peer:item.dataset.paper,
      direction:item.parentElement.dataset.direction,scroll:panel.scrollTop
    }},"");
    dialog.close();
  });
  const [minus,plus,reset]=$(".pg-controls").querySelectorAll("button");
  minus.onclick=()=>full.zoom(1/1.2);
  plus.onclick=()=>full.zoom(1.2);
  reset.onclick=()=>full.reset();
  search.oninput=renderPanel;
  root.addEventListener("keydown",e=>{
    if(e.key==="Escape" && !dialog.open)showAll();
  });
  async function load(focus=null,options={keepFilter:true}){
    const token=++version;
    try{
      const data=await api("/api/library/graph?scope="+scope);
      if(token!==version)return;
      nodes=data.nodes;
      byId=new Map(nodes.map(n=>[n.id,n]));
      edges=data.edges;
      connections=new Map(nodes.map(n=>[n.id,[]]));
      for(const e of edges){
        connections.get(e.source).push(e);
        connections.get(e.target).push(e);
      }
      for(const [id,list] of connections)list.sort((a,b)=>
        b.score-a.score || (byId.get(other(b,id)).cited_by_count||0)-(byId.get(other(a,id)).cited_by_count||0));
      if(!byId.has(selected))selected=null;
      if(focus && byId.has(focus))selected=focus;
      if (!nodes.length && scope === "reading") {
        if (dialog.open) dialog.close();
        box.hidden = true;
        placeholder.hidden = false;
        placeholder.textContent = "有本机全文后，这里会显示论文关联。";
        filter = selected = null;
        changeList();
        return;
      }
      placeholder.hidden=true;
      box.hidden=false;
      if(options.expanded && !focus)selected=null;
      const previous=history.state?.graphReturn;
      if(previous?.root===root.id && previous.route===location.hash && byId.has(previous.id)){
        const {graphReturn,...rest}=history.state;
        history.replaceState(rest,"");
        switchMode(previous.mode);
        if(groups.some(g=>g.key===previous.filter))filter=previous.filter;
        expand(previous.id,Boolean(previous.center));
        if(previous.trail)openTrail(previous.trail);
        else {
          if(Object.hasOwn(directions,previous.kind))filterRelations(previous.kind);
          restoreTimeline(previous,"a");
        }
        return;
      }
      switchMode(["topic","group"].includes(options.mode)?options.mode:mode,options.keepFilter);
      if(focus && byId.has(focus)){
        expand(focus,true);
        if(options.lineage)openTrail();
      }
      else if(options.expanded && !root.closest("[hidden]"))expand(null);
    }catch(error){
      if(token!==version)return;
      filter=selected=null;
      if(dialog.open)dialog.close();
      box.hidden=true;
      placeholder.hidden=false;
      placeholder.replaceChildren(element("span","图谱加载失败。"+error.message),button("重试",()=>load(focus,options)));
      changeList();
    }
  }
  return {
    load,
    close(){++version;if(dialog.open)dialog.close();},
    setMatches(papers){
      visible=new Set(papers.map(p=>p.id));
      if(!visible.has(selected))selected=center=edge=null;
      hover=null;
      const next=currentMatches();
      const changed=next.size!==matches.size || [...next].some(id=>!matches.has(id));
      matches=next;
      if(!box.hidden){mini.highlight();updateFooter();}
      if(dialog.open && changed){
        if(edge && !matches.has(other(edge,selected)))edge=null;
        full.highlight();
        renderPanel();
      }
    },
    updateStatus(paper){
      const n=byId.get(paper.id);
      if(!n)return;
      n.status=paper.status;
      n.group=n.is_classic?"classic":paper.status==="to_read"?"unread":"read";
      rebuildGroups();
      if(filter && !belongs(n,filter)) {
        if(selected===n.id)selected=center=edge=null;
        else if(edge && other(edge,selected)===n.id)edge=null;
      }
      if(filter)sync(true);
      else {
        draw();
        updateFooter();
        if(dialog.open)renderPanel();
      }
    },
    highlight(id){
      if(!box.hidden && !selected && !dialog.open)events.hover(id);
    },
    filterName:groupName,
    reset:showAll,
    selected:()=>selected,
    includes:id=>!filter || matches.has(id)
  };
}
