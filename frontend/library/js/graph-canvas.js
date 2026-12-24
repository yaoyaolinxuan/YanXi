import {layout, neighborhood} from "./paper-map.js";

const svg = (name, attrs={}, text) => {
  const el=document.createElementNS("http://www.w3.org/2000/svg",name);
  for (const [key,value] of Object.entries(attrs)) el.setAttribute(key,value);
  if (text !== undefined) el.textContent=text;
  return el;
};
const clamp = (v,min,max) => Math.min(max,Math.max(v,min));
const other = (e,id)=> e.source===id ? e.target : e.source;
const short = n=>n.short_name || n.title;
function control(node,label,action) {
  node.setAttribute("role","button");
  node.setAttribute("aria-label",label);
  node.setAttribute("tabindex",0);
  node.addEventListener("click",action);
  node.onkeydown=e=>{
    if(e.key==="Enter" || e.key===" "){e.preventDefault();action(e);}
  };
}

// The DOM of the paper dots stays in place while highlighting, so hover, focus
// and double-click events all refer to the same target.
export function makeCanvas(host, large, events) {
  const canvas=svg("svg",{class:"pg-svg",role:"group","aria-label":"论文关系图"});
  const scene=svg("g"), paths=svg("g"), captions=svg("g",{"pointer-events":"none"});
  // All three workspaces share a document, so SVG definitions must be unique.
  const prefix=host.closest(".pg-widget").parentElement.id + (large ? "-full-" : "-small-");
  const markerId=prefix+"arrow";
  const arrow=svg("marker",{id:markerId,viewBox:"0 0 10 10",orient:"auto",refX:9,refY:5,markerWidth:6,markerHeight:6,markerUnits:"userSpaceOnUse"});
  arrow.append(svg("path",{d:"M 0 0 L 10 5 L 0 10 Z",fill:"var(--text)"}));
  const tip=document.createElement("div");
  tip.className="pg-tip";
  tip.hidden=true;
  canvas.append(arrow,scene);
  host.append(canvas,tip);
  let current, width, height, points, els, backdrop;
  let scale=1, x=0, y=0, drag=null, moved=false;
  function transform(){
    x=clamp(x,width*(.24-scale),width*.76);
    y=clamp(y,height*(.24-scale),height*.76);
    scene.setAttribute("transform","translate("+x+" "+y+") scale("+scale+")");
    if (large) events.zoomed(Math.round(scale*100));
  }
  function zoom(factor,px=width/2,py=height/2) {
    const next=clamp(scale*factor,.55,4);
    x=px-(px-x)*next/scale;
    y=py-(py-y)*next/scale;
    scale=next;
    tip.hidden=true;
    transform();
  }
  function reset(){x=y=0;scale=1;transform();}
  if(large){
    canvas.addEventListener("wheel",e=>{
      e.preventDefault();
      const box=canvas.getBoundingClientRect();
      zoom(e.deltaY<0?1.16:1/1.16,e.clientX-box.left,e.clientY-box.top);
    },{passive:false});
    canvas.onpointerdown=e=>{
      if(e.button!==0 || drag) return;
      moved=false;
      drag={id:e.pointerId,px:e.clientX,py:e.clientY,x,y};
    };
    canvas.onpointermove=e=>{
      if(!drag || e.pointerId!==drag.id) return;
      const dx=e.clientX-drag.px,dy=e.clientY-drag.py;
      if(!moved && Math.hypot(dx,dy)<5) return;
      moved=true;
      canvas.setPointerCapture(e.pointerId);
      x=drag.x+dx;y=drag.y+dy;
      tip.hidden=true;
      transform();
    };
    canvas.onpointerup=canvas.onpointercancel=canvas.onpointerleave=()=>{drag=null;};
    canvas.addEventListener("click",e=>{
      if(moved){e.stopPropagation();moved=false;}
    },true);
  }
  canvas.addEventListener("click",e=>{
    if(!e.target.closest("[role=button]")) events.select(null);
  });
  // Lay out labels independently of dots so names never hide a clickable node.
  function overview(pos,topics){
    const layer=svg("g",{class:"pg-overview","pointer-events":"none"});
    const labels=svg("g"), occupied=[], dots=[...pos.points.values()];
    const dense=dots.length>110;
    const unit=Math.sqrt(width*height/Math.max(1,dots.length));
    const name=(x,y,text,color,size,bold=false)=>{
      const w=[...text].reduce((a,c)=>a+(c.charCodeAt(0)>255?size:size*.59),5);
      const rect={x,y,w:w/2,h:size*.65+1};
      if(x-rect.w<4||x+rect.w>width-4||y-rect.h<5||y+rect.h>height-4)return false;
      if(occupied.some(b=>Math.abs(x-b.x)<rect.w+b.w+5&&Math.abs(y-b.y)<rect.h+b.h+3))return false;
      if(dots.some(p=>Math.abs(x-p.x)<rect.w+p.r+1&&Math.abs(y-p.y)<rect.h+p.r))return false;
      labels.append(svg("text",{x,y,fill:color,"font-size":size,"font-weight":bold?650:520,
        "text-anchor":"middle","dominant-baseline":"central",class:"pg-annotation"},text));
      occupied.push(rect);
      return true;
    };
    for(const [i,island] of pos.islands.entries()){
      const id=prefix+"cloud-"+i;
      const wash=svg("radialGradient",{id});
      wash.append(svg("stop",{offset:0,"stop-color":island.color,"stop-opacity":.082}),
        svg("stop",{offset:1,"stop-color":island.color,"stop-opacity":0}));
      layer.append(wash);
      const cloudRadius=unit*Math.sqrt(island.count)*.51;
      layer.append(svg("circle",{cx:island.x,cy:island.y,r:cloudRadius*1.75,fill:"url(#"+id+")"}));
      for(const p of island.cloud)layer.append(svg("circle",{cx:p.x,cy:p.y,r:unit*.83,fill:"url(#"+id+")",opacity:.24}));
      for(let k=0;k<160;k++){
        const d=unit*.22*Math.sqrt(k), a=k*2.39996;
        if(d>cloudRadius+unit*.6)break;
        if(name(island.x+Math.cos(a)*d,island.y+Math.sin(a)*d,island.name,island.color,large?14:11,true))break;
      }
    }
    for(const {a,b,length,e} of pos.wires){
      const [mx,my]=[(a.x+b.x)/2+(a.y-b.y)*.075,(a.y+b.y)/2+(b.x-a.x)*.075];
      const wire=svg("path",{d:"M"+a.x+" "+a.y+" Q"+mx+" "+my+" "+b.x+" "+b.y,
        stroke:topics?a.color:"var(--control)","stroke-width":large?1.05:.9,fill:"none",
        opacity:Math.max(.12,(dense?.39:.52)-length/unit*.099)});
      wire.setAttribute("class","pg-wire");
      wire.onclick=ev=>{
        ev.stopPropagation();
        events.edge(e,e.source);
      };
      layer.append(wire);
    }
    const priority=p=>p.r+(p.node.is_public?0:1)+Math.log1p(p.degree)*.62;
    const limit=topics ? (large?12:dense?0:3) : (large?24:width<400?4:9);
    let count=0;
    for(const p of dots.sort((a,b)=>priority(b)-priority(a))){
      if(count>=limit)break;
      const txt=short(p.node);
      if(txt.length>20)continue;
      for(const [mx,my] of [[0,-1],[0,1],[1,0],[-1,0]]){
        const x=p.x+mx*(p.r+txt.length*(large?3.9:3.5)+6);
        if(name(x,p.y+my*(p.r+(large?12:10)),txt,"var(--muted)",large?12:10.8,true)){
          count++;break;
        }
      }
    }
    layer.append(labels);
    return layer;
  }
  function dotView(p) {
    const {x,y,r,node,color}=p;
    const dot=svg("g",{transform:"translate("+x+" "+y+")",class:"pg-point",color,"data-node":node.id});
    dot.classList.toggle("public",!!node.is_public);
    if(!node.is_public && r>(large?8:5.5)){
      dot.append(svg("circle",{r:r*1.85,fill:color,opacity:.098,"pointer-events":"none"}),
        svg("circle",{r:r*1.33,fill:color,opacity:.13,"pointer-events":"none"}));
    }
    dot.append(svg("circle",{r:Math.max(large?8:4.5,r+1),fill:"transparent"}),
      svg("circle",{r:r+2.4,class:"pg-halo",stroke:color,fill:"none"}),
      svg("circle",{r,fill:node.is_public?"var(--bg)":color,
        stroke:node.is_public?color:"var(--bg)","stroke-width":node.is_public?1:1.15}),
      svg("circle",{r:Math.max(0,r-.65),fill:color,opacity:node.is_public?.25:0}));
    control(dot,short(node)+" · "+node.title,()=>events.select(node.id));
    dot.ondblclick=e=>{e.preventDefault();events.focus(node.id);};
    dot.onpointerenter=e=>{if(!drag && e.pointerType!=="touch") events.hover(node.id);};
    dot.onpointerleave=()=>{if(!drag) events.hover(null);};
    dot.onfocus=()=>{if(dot.matches(":focus-visible"))events.hover(node.id);};
    dot.onblur=()=>events.hover(null);
    return dot;
  }
  function draw(data=current){
    const prev=current;
    current=data;
    const w=host.clientWidth,h=host.clientHeight;
    if(!w || !h || !data) return;
    width=w;height=h;
    const {groups,center,peers,topics}=data;
    const pos=center ? neighborhood(groups,center,peers,w,h) : layout(groups,w,h,large,topics,data.edges);
    const animate=points && prev && prev.topics!==topics && !center && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    const before=points;
    points=pos.points;
    els=new Map();
    scene.replaceChildren();
    backdrop=center?svg("g"):overview(pos,topics);
    if(animate)backdrop.animate([{opacity:0},{opacity:1}],{duration:520});
    scene.append(backdrop,paths);
    for(const [id,p] of points){
      const dot=dotView(p);
      if(animate && before.has(id)){
        const old=before.get(id);
        const xy=p=>"translate("+p.x+"px,"+p.y+"px)";
        dot.animate([{transform:xy(old)},{transform:xy(p)}],{duration:440,easing:"cubic-bezier(.22,.68,.24,1)"});
      }
      scene.append(dot);
      els.set(id,dot);
    }
    scene.append(captions);
    reset();
    highlight();
  }
  function highlight(){
    if(!points || !current || !host.clientWidth) return;
    const {active,match,featured,links,selectedEdge,filter,hover}=events.state();
    const nearby=new Set([active]);
    paths.replaceChildren();
    captions.replaceChildren();
    const offsets=new Map();
    for(const e of links){
      const a=points.get(e.source), b=points.get(e.target);
      if(!a || !b) continue;
      nearby.add(e.source);nearby.add(e.target);
      const id=other(e,active);
      const bend=(offsets.get(id)||0)+1;
      offsets.set(id,bend);
      const dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1;
      const offset=(bend%2?1:-1)*Math.min(60,Math.min(d*.12,20)*bend);
      const cx=(a.x+b.x)/2-dy/d*offset, cy=(a.y+b.y)/2+dx/d*offset;
      const endpoint=p=>{
        const gap=(p.r+1)/Math.max(1,Math.hypot(cx-p.x,cy-p.y));
        return (p.x+(cx-p.x)*gap)+" "+(p.y+(cy-p.y)*gap);
      };
      const path="M"+endpoint(a)+" Q"+cx+" "+cy+" "+endpoint(b);
      const edge=svg("g",{class:"pg-edge "+e.type+(selectedEdge===e?" chosen":""),"data-edge":e.type});
      const stroke=svg("path",{d:path,class:"pg-stroke"});
      if(e.type==="cites")stroke.setAttribute("marker-end","url(#"+markerId+")");
      edge.append(stroke,svg("path",{d:path,class:"pg-hit"}));
      control(edge,short(a.node)+" · "+short(b.node)+" · "+e.reason,()=>events.edge(e,active));
      paths.append(edge);
    }
    backdrop.style.opacity=active?.16:featured?.33:1;
    backdrop.classList.toggle("at-rest", !active && !featured);
    const boxed=[];
    for(const [id,el] of els){
      el.classList.toggle("active",id===active);
      el.classList.toggle("found",featured && match.has(id));
      el.classList.toggle("dim",active ? !nearby.has(id) : !match.has(id));
    }
    const label=(p,isCenter)=>{
      if(!p)return;
      const name=short(p.node),title=name.length>18 ? name.slice(0,17)+"…" : name;
      const widthText=Math.max(44,[...title].reduce((a,c)=>a+(c.charCodeAt(0)>255?12:6.95),14));
      const px=clamp(p.x,widthText/2+3,width-widthText/2-3);
      const py=p.y+(p.y>height-30?-1:1)*(p.r+15);
      if(boxed.some(box=>Math.abs(box.x-px)<(widthText+box.width)/2+3 && Math.abs(box.y-py)<21))return;
      boxed.push({x:px,y:py,width:widthText});
      captions.append(svg("rect",{x:px-widthText/2,y:py-10,width:widthText,height:20,rx:2,fill:isCenter?"var(--text)":"var(--bg)","fill-opacity":.96}),
        svg("text",{x:px,y:py+4,"text-anchor":"middle","font-size":11,fill:isCenter?"var(--bg)":"var(--text)"},title));
    };
    if(large && active){
      label(points.get(active),true);
      for(const id of nearby) if(id!==active)label(points.get(id),false);
    }
    const p=points.get(hover || (!large && active));
    tip.hidden=!p;
    if(p) {
      tip.textContent=[short(p.node),p.node.venue].filter(Boolean).join(" · ");
      const top=y+p.y*scale;
      tip.style.top=clamp(top+(top>38 ? -36 : 12),1,height-28)+"px";
      tip.style.left=clamp(x+p.x*scale-tip.offsetWidth/2,4,width-tip.offsetWidth-4)+"px";
    }
  }
  const observer=new ResizeObserver(()=>{
    if(width!==host.clientWidth || height!==host.clientHeight)draw();
  });
  observer.observe(host);
  return {draw,highlight,zoom,reset};
}
