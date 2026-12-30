// Deterministic seeds keep positions stable when the user reopens the library.
const TAU=2*Math.PI;
const colors=["var(--pg-read)","var(--pg-unread)","var(--pg-classic)","var(--pg-public)"];
const shelves={unread:"未读",to_read:"待读",skimmed:"略读",deep_read:"精读"};
const markColors={unread:"var(--pg-unread)", to_read:"var(--pg-classic)", skimmed:"var(--pg-public)", deep_read:"var(--pg-read)"};
export function groupPapers(nodes,mode){
  const keys=mode==="topic" ? [...new Set(nodes.map(n=>n.topic))].sort((a,b)=>a.localeCompare(b,"zh"))
    : Object.keys(shelves);
  return keys.map((key,i)=>({key,name:mode==="topic"?key:shelves[key],color:mode==="topic"?colors[i%colors.length]:markColors[key],
    items:nodes.filter(n=>(mode==="group"?n.status:n.topic)===key).sort((a,b)=>a.id.localeCompare(b.id))}));
}

function hash(s){
  let v=2166136261;
  for(const c of s)v=Math.imul(v^c.charCodeAt(0),16777619);
  return (v>>>0)/4294967296;
}

export function paperSize(node,large){
  const size=Math.min(1,Math.log1p(node.cited_by_count||0)/11);
  return (large?4:2.7) + (large?10:6.7)*size**2;
}

// Choose centers far apart, in the actual aspect ratio of the available space.
function centers(count,w,h){
  const result=[];
  for(let i=0;i<count;i++){
    let best,score=-Infinity;
    for(let j=0;j<110;j++){
      const x=w*(.12+.76*((j*.618034+.455)%1));
      const y=h*(.18+.64*((j*.3811+j*j*.13+.47)%1));
      const d=result.length ? Math.min(...result.map(p=>Math.hypot(p.x-x,p.y-y))) : 0;
      const s=d-.19*Math.hypot(x-.5*w,y-.5*h);
      if(s>score){best={x,y};score=s;}
    }
    result.push(best);
  }
  return result;
}

export function layout(groups,w,h,large,topics,edges){
  const nodes=groups.flatMap(g=>g.items.map(node=>({node,color:g.color})));
  const total=nodes.length, spacing=Math.sqrt(w*h/Math.max(1,total));
  const scale=Math.min(1,spacing/(large?51:37));
  const topicsBySize=new Map();
  for(const p of nodes)topicsBySize.set(p.node.topic,(topicsBySize.get(p.node.topic)||0)+1);
  const names=[...topicsBySize.keys()].sort((a,b)=>topicsBySize.get(b)-topicsBySize.get(a)||a.localeCompare(b,"zh"));
  const targets=centers(names.length,w,h);
  const points=new Map();
  for(const p of nodes){
    const {node}=p, index=names.indexOf(node.topic),anchor=targets[index];
    const seed=hash(node.id), angle=hash(node.id+"!a")*TAU;
    const r=Math.sqrt(seed)*spacing*Math.sqrt(topicsBySize.get(node.topic))*.48;
    p.r=paperSize(node,large)*scale*(node.is_public?.64:1);
    p.x=anchor.x+Math.cos(angle)*r;
    p.y=anchor.y+Math.sin(angle)*r;
    p.tx=topics ? anchor.x : .68*anchor.x+.32*(w*.5+w*.51*Math.cos(angle));
    p.ty=topics ? anchor.y : .68*anchor.y+.32*(h*.5+h*.45*Math.sin(angle));
    p.degree=0;
    points.set(node.id,p);
  }
  const links=[];
  for(const e of edges){
    const a=points.get(e.source),b=points.get(e.target);
    if(!a||!b)continue;
    a.degree++;b.degree++;
    links.push({a,b,e});
  }
  // Weak springs for actual citations, stronger for shared methods. Pairwise
  // repulsion has a short cutoff and a final collision pass for readable dots.
  const reach=spacing*(topics?1.38:1.66);
  for(let step=0;step<56;step++){
    const cool=(56-step)/56;
    for(const p of nodes){
      const pull=(topics?.09:.038)*cool;
      p.x+=(p.tx-p.x)*pull;
      p.y+=(p.ty-p.y)*pull;
    }
    for(const {a,b,e} of links){
      const dx=b.x-a.x,dy=b.y-a.y,d=Math.sqrt(dx*dx+dy*dy)||1;
      const strength=(e.type==="cites"?.014:.034)*(topics?.19:1);
      const f=(d-spacing*.98)/d*strength*cool;
      const fa=f/Math.sqrt(1+a.degree),fb=f/Math.sqrt(1+b.degree);
      a.x+=dx*fa;a.y+=dy*fa;b.x-=dx*fb;b.y-=dy*fb;
    }
    const sweep=nodes.slice().sort((a,b)=>a.x-b.x);
    for(let i=0;i<total;i++){
      const a=sweep[i];
      for(let j=i+1;j<total;j++){
        const b=sweep[j],dx=b.x-a.x,dy=b.y-a.y;
        if(dx>reach)break;
        const dd=dx*dx+dy*dy;
        if(dd>reach*reach)continue;
        const d=Math.sqrt(dd)||.1;
        const min=a.r+b.r+Math.min(spacing*.22,large?13:8);
        const shift=(Math.max(0,min-d)*.48 + .087*(reach-d)*cool)/d;
        a.x-=dx*shift;a.y-=dy*shift;b.x+=dx*shift;b.y+=dy*shift;
      }
    }
    for(const p of nodes){
      const px=w*.06,py=h*.09;
      p.x+=.27*(Math.max(px,Math.min(w-px,p.x))-p.x);
      p.y+=.27*(Math.max(py,Math.min(h-py,p.y))-p.y);
    }
  }
  // Fit the settled cloud to this canvas rather than cropping it at a box.
  for(const [axis,size] of [["x",w],["y",h]]){
    const pad=Math.max(17,Math.min(size*.073,large?48:37));
    const lo=Math.min(...nodes.map(p=>p[axis])),hi=Math.max(...nodes.map(p=>p[axis]));
    const stretch=Math.min(2.8,(size-pad*2)/Math.max(1,hi-lo));
    for(const p of nodes)p[axis]=size/2+(p[axis]-(hi+lo)/2)*stretch;
  }
  const islands=topics ? names.map((name,i)=>{
    const g=groups.find(g=>g.key===name), cloud=g.items.map(n=>points.get(n.id));
    const x=cloud.reduce((s,p)=>s+p.x,0)/cloud.length;
    const y=cloud.reduce((s,p)=>s+p.y,0)/cloud.length;
    return {name,color:g.color,x,y,cloud,count:cloud.length};
  }):[];
  // Only a sparse subset of real relations is shown at rest.
  const wires=[], used=new Map();
  for(const link of links)link.length=Math.hypot(link.a.x-link.b.x,link.a.y-link.b.y);
  for(const link of links.sort((a,b)=>a.length-b.length)){
    const {a,b,length}=link;
    if(length>spacing*3.4 || ((used.get(a)||0)>=3 && (used.get(b)||0)>=2))continue;
    if((used.get(a)||0)>5 || (used.get(b)||0)>5)continue;
    used.set(a,(used.get(a)||0)+1);
    used.set(b,(used.get(b)||0)+1);
    wires.push(link);
  }
  return {points,islands,wires};
}

export function neighborhood(groups,center,peers,w,h) {
  const inks = new Map(groups.flatMap(g=>g.items.map(n=>[n.id,g.color])));
  const points=new Map([[center.id,{node:center,x:w/2,y:h/2,r:13,color:inks.get(center.id)}]]);
  const rings=Math.ceil(peers.length / Math.max(12,Math.floor(Math.min(w,h)/23)));
  let offset=0;
  for(let ring=1;ring<=rings;ring++){
    const n=Math.round((peers.length-offset)*ring*2/((rings+ring)*(rings-ring+1)));
    const scale = rings===1 ? 1 : .22+.78*ring/rings;
    for(let i=0;i<n;i++){
      const node=peers[offset++];
      const a=TAU*i/n-Math.PI/2+ring*.25;
      points.set(node.id,{node,color:inks.get(node.id),r:paperSize(node,true),
        x:w/2+Math.cos(a)*w*.414*scale, y:h/2+Math.sin(a)*h*.411*scale});
    }
  }
  return {points,islands:[],wires:[]};
}
