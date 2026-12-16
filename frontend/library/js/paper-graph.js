import {api,element,safeLink} from "./library.js";
import {addButton,paperLink} from "./discovery.js";
import {groupPapers} from "./paper-map.js";
import {makeCanvas} from "./graph-canvas.js";

const modes = '<div class="pg-modes" role="group" aria-label="图谱分组"><button data-mode="group">阅读状态</button><button data-mode="topic">论文主题</button></div>';
const title = '<h2><svg aria-hidden="true" viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M6 7l12 5-11 6z"/><circle cx="6" cy="6" r="3"/><circle cx="18" cy="12" r="3"/><circle cx="7" cy="18" r="2.5"/></svg>知识图谱</h2>';
const markup = [
  '<div class="pg-toolbar">',title,modes,
  '<button class="pg-open" aria-label="展开图谱"><svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M2 7V2h5m4 0h5v5M2 11v5h5m4 0h5v-5"/></svg>展开</button></div>',
  '<div class="pg-map"></div><div class="pg-keys" aria-label="分组筛选"></div><div class="pg-foot"><span></span><button>查看关联 ↗</button></div>',
  '<dialog class="pg-dialog" aria-label="论文知识图谱">',
  '<div class="pg-toolbar">',title,modes,'<button class="pg-back">← 返回全图</button><button class="pg-close" aria-label="关闭图谱">×</button></div>',
  '<div class="pg-body"><div class="pg-frame"><div class="pg-map"></div><div class="pg-controls">',
  '<div class="pg-legend"><span>引用</span><span>文本相似</span><span>共享组件</span></div>',
  '<div><button aria-label="缩小">−</button><output>100%</output><button aria-label="放大">＋</button><button>复位</button></div></div></div>',
  '<aside class="pg-info"><input type="search" placeholder="查找论文名称或编号" aria-label="图谱中查找论文"><div class="pg-panel"></div></aside></div></dialog>'
].join("");

const names={cites:"引用",similar:"文本相似",shares_component:"共享组件"};
const statuses={to_read:"待读",skimmed:"已略读",deep_read:"已精读",reread:"值得再读"};
const other=(e,id)=>e.source===id?e.target:e.source;
const asTitle=node=>node.short_name||node.title;

function button(text,action,cls){
  const node=element("button",text,cls);
  node.onclick=action;
  return node;
}
function relation(e,id){
  if(e.type==="cites")return e.source===id?"本篇引用":"引用本篇";
  return names[e.type];
}

export function mountPaperGraph(root,changeList,scope){
  function readLink(node,label){
    const link=paperLink(node,label);
    if(scope==="mine" && !node.is_public)link.hash+="&mode=original";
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
  const activeCanvas=()=>dialog.open ? full : mini;
  const groupKey=node=>node[mode];
  const groupName=()=>groups.find(g=>g.key===filter)?.name;
  const currentMatches=()=>new Set(nodes.filter(n=>(!visible || visible.has(n.id))&&(!filter||groupKey(n)===filter)).map(n=>n.id));
  const neighbors=id=>(connections.get(id)||[]).filter(e=>!kind||e.type===kind);
  const byName=(a,b)=>asTitle(a).localeCompare(asTitle(b),"zh");
  function featuredLinks(id) {
    const list=neighbors(id);
    if(center) return list;
    // Feature distinct neighbors and give each available relationship type a turn.
    const result=[], seen=new Set();
    const add=e=>{
      if(e && !seen.has(other(e,id)) && result.length<3){result.push(e);seen.add(other(e,id));}
    };
    for(const type of Object.keys(names)) add(list.find(e=>e.type===type&&!seen.has(other(e,id))));
    list.forEach(add);
    return result;
  }
  const events={
    state(){
      const featured=matches.size<nodes.length;
      const active=selected || hover || (featured&&matches.size===1?[...matches][0]:null);
      return {active,hover,match:matches,featured,filter,selectedEdge:edge,links:edge?[edge]:active?featuredLinks(active):[]};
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
      if(id && groupKey(byId.get(id))!==filter)filter=null;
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
      more.append(new Option(g.name+" · "+g.items.length,g.key));
      const key=button(g.name,()=>events.filter(g.key));
      key.dataset.group=g.key;
      key.style.setProperty("--dot",g.color);
      key.append(element("b",g.items.length));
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
  function switchMode(next){
    mode=next;
    root.dataset.mode=mode;
    for(const b of box.querySelectorAll("[data-mode]")) b.setAttribute("aria-pressed",String(b.dataset.mode===mode));
    groups=groupPapers(nodes,mode);
    filter=hover=edge=center=null;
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

  function paperButton(n){
    const btn=button(asTitle(n),()=>events.select(n.id),"pg-line");
    btn.append(element("small",n.venue || statuses[n.status]));
    btn.title=n.title;
    return btn;
  }
  function overview(){
    panel.append(element("h3","当前范围 · "+nodes.length+" 篇论文"));
    for(const g of groups){
      const btn=button(g.name,()=>events.filter(g.key),"pg-line pg-group");
      btn.style.setProperty("--dot",g.color);
      btn.setAttribute("aria-pressed",String(filter===g.key));
      btn.append(element("b",g.items.length));
      panel.append(btn);
    }
    if(filter){
      const g=groups.find(g=>g.key===filter);
      panel.append(element("h3",g.name+" · "+g.items.length+" 篇"));
      for(const n of [...g.items].sort(byName))panel.append(paperButton(n));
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
      element("p",mode==="group"?"已读包括已略读、已精读和值得再读。个人库的经典论文单独归组。":"优先使用推荐目录的主题标签，其余根据标题与可用摘要中的关键词归类。","pg-muted"));
    if(nodes.some(n=>n.is_public))panel.append(element("p","空心节点代表平台推荐，加入待读后会变成实心节点。","pg-muted"));
  }
  function detail(n){
    const refs=connections.get(n.id);
    const intro=element("p",[n.venue,n.is_public?"平台推荐":statuses[n.status],n.is_classic?"经典":"",n.cited_by_count!=null?"OpenAlex 被引 "+n.cited_by_count+" 次":"被引次数未知"].filter(Boolean).join(" · "),"pg-muted");
    const read=readLink(n,n.is_public?"查看原文 ↗":"打开论文 ↗");
    const actions=element("div",undefined,"pg-actions");
    actions.append(read);
    if(n.is_public)actions.append(addButton(n));
    if(refs.length)actions.append(button(center?"回到分组":"展开全部关联",()=>{
      center=center?null:n.id;
      sync(true);
    }));
    panel.append(element("h3",asTitle(n)),element("p",n.title),intro,
      element("p",n.topic+" · "+(n.reason||n.topic_reason),"pg-muted"),actions);
    if(!refs.length){
      panel.append(element("p","当前库中没有可核对的关联。","pg-muted"));
      return;
    }
    const outbound=refs.filter(e=>e.type==="cites" && e.source===n.id).length;
    const inbound=refs.filter(e=>e.type==="cites" && e.target===n.id).length;
    if(outbound+inbound)panel.append(element("p","引用库内 "+outbound+" 篇 · 被库内 "+inbound+" 篇引用","pg-stats"));
    const tabs=element("div",undefined,"pg-types");
    for(const [type,label] of Object.entries({"":"全部",...names})){
      const count=type?refs.filter(e=>e.type===type).length:refs.length;
      if(!count)continue;
      const tab=button(label+" "+count,()=>{kind=type;sync(!!center);});
      tab.setAttribute("aria-pressed",String(kind===type));
      tabs.append(tab);
    }
    panel.append(tabs);
    for(const e of neighbors(n.id)){
      const to=byId.get(other(e,n.id));
      const btn=button(asTitle(to),()=>events.edge(e,n.id),"pg-line");
      btn.append(element("small",relation(e,n.id)+(e.type==="similar"?" "+e.score.toFixed(2):"")+" ›"));
      btn.title=e.reason;
      panel.append(btn);
    }
  }
  function evidence(item){
    panel.append(button("← 返回论文",()=>{edge=null;sync(false);},"pg-return"),element("h3","关联依据"));
    const a=byId.get(item.source), b=byId.get(item.target);
    panel.append(element("strong",asTitle(a)+" "+(item.type==="cites"?"引用了":"与")+" "+asTitle(b)),
      element("p",names[item.type]+(item.type==="similar"?" · "+item.score.toFixed(3):""),"pg-why"),
      element("p",item.reason,"pg-muted"));
    for(const ref of item.evidence){
      const n=byId.get(ref.paper_id);
      const block=element("div",undefined,"pg-evidence");
      const link=readLink(n,asTitle(n)+" ↗");
      const label=ref.source==="OpenAlex · referenced_works"?"核对 OpenAlex 参考文献":ref.source;
      const url=ref.url && safeLink(label+" ↗",ref.url);
      block.append(link,element("p",ref.quote),url||element("small",ref.source));
      panel.append(block);
    }
  }
  function renderPanel(){
    back.hidden=!(selected||filter||search.value);
    panel.replaceChildren();
    panel.scrollTop=0;
    const needle=search.value.trim().toLowerCase();
    if(needle){
      const found=nodes.filter(n=>[n.short_name,n.id,n.title,n.venue].some(s=>s?.toLowerCase().includes(needle)));
      panel.append(element("h3",found.length+" 篇匹配的论文"));
      for(const n of found.sort(byName))panel.append(paperButton(n));
    } else if(edge)evidence(edge);
    else if(selected)detail(byId.get(selected));
    else overview();
  }

  for(const b of box.querySelectorAll("[data-mode]"))b.onclick=()=>switchMode(b.dataset.mode);
  $(".pg-open").onclick=()=>expand(selected || (matches.size===1?[...matches][0]:null));
  $(".pg-foot button").onclick=()=>expand(selected||[...matches][0],true);
  back.onclick=showAll;
  $(".pg-close").onclick=()=>dialog.close();
  dialog.addEventListener("close",()=>{
    center=hover=edge=null;
    kind=search.value="";
    sync(true);
  });
  dialog.addEventListener("click",e=>{if(e.target.closest("a[href^='#source']"))dialog.close();});
  const [minus,plus,reset]=$(".pg-controls").querySelectorAll("button");
  minus.onclick=()=>full.zoom(1/1.2);
  plus.onclick=()=>full.zoom(1.2);
  reset.onclick=()=>full.reset();
  search.oninput=renderPanel;
  root.addEventListener("keydown",e=>{
    if(e.key==="Escape" && !dialog.open)showAll();
  });
  async function load(focus=null,options={}){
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
      placeholder.hidden=true;
      box.hidden=false;
      if(options.expanded && !focus)selected=null;
      switchMode(["topic","group"].includes(options.mode)?options.mode:mode);
      if(focus && byId.has(focus))expand(focus,true);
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
      if(!visible.has(selected))selected=null;
      hover=null;
      matches=currentMatches();
      if(!box.hidden){mini.highlight();updateFooter();}
    },
    updateStatus(paper){
      const n=byId.get(paper.id);
      if(!n)return;
      n.status=paper.status;
      n.group=n.is_classic?"classic":paper.status==="to_read"?"unread":"read";
      groups=groupPapers(nodes,mode);
      if(filter && groupKey(n)!==filter && selected===n.id)selected=null;
      if(filter)sync(true);
      else {draw();updateFooter();}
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
