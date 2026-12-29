import {element as el} from "./library.js";

const axisNames={pred_len:"预测长度",seq_len:"输入长度",steps:"训练步数",step:"当前步数",epoch:"当前轮次",epochs:"训练轮数"};
const number=value=>Number.isFinite(value)?Number(value.toPrecision(6)).toString():"—";
const parameters=values=>Object.entries(values).map(([k,v])=>k+"="+v).join(" · ");

function table(headings,rows,cls){
  const wrap=el("div",undefined,"exp-table "+cls);
  const scroll=el("div",undefined,"exp-scroll");
  const table=el("table"),head=table.createTHead().insertRow(),body=table.createTBody();
  for(const text of headings)head.append(el("th",text));
  for(const values of rows){
    const row=body.insertRow();
    for(const value of values)row.insertCell().append(value);
  }
  scroll.append(table);
  wrap.append(scroll);
  return wrap;
}

function svg(name,attrs={},text){
  const node=document.createElementNS("http://www.w3.org/2000/svg",name);
  for(const [key,value] of Object.entries(attrs))node.setAttribute(key,value);
  if(text!==undefined)node.textContent=text;
  return node;
}

function plot(points,metric,axis,choose){
  const valid=points.filter(p=>p.n && p.x!==null);
  const xs=[...new Set(points.map(p=>p.x).filter(x=>x!==null))].sort((a,b)=>a-b);
  if(!axis || xs.length<2 || valid.length<2)return null;
  const models=[...new Set(valid.map(p=>p.model))];
  const width=672, right=width-32, left=92, top=19, bottom=207;
  const min=Math.min(...valid.map(p=>p.value)), max=Math.max(...valid.map(p=>p.value));
  // Normalize before subtraction for values near the ends of the finite range.
  const scale=Math.max(Math.abs(min),Math.abs(max))||1;
  const y=v=>min===max?(top+bottom)/2:top+((max/scale-v/scale)/(max/scale-min/scale))*(bottom-top);
  const x=v=>left+(v-xs[0])/(xs.at(-1)-xs[0])*(right-left);
  const wrap=el("div",undefined,"cmp-chart");
  const key=el("div",undefined,"cmp-legend");
  const chart=svg("svg",{viewBox:"0 0 "+width+" 252",role:"group","aria-label":metric+" 随"+axisNames[axis]+"变化"});
  const steps=min===max?[0]:[0,.25,.5,.75,1];
  for(const ratio of steps){
    const value=ratio===1?max:ratio===0?min:(max/scale*ratio+min/scale*(1-ratio))*scale;
    chart.append(svg("line",{x1:left,x2:right,y1:y(value),y2:y(value),class:"cmp-grid"}),
      svg("text",{x:left-9,y:y(value)+5,"text-anchor":"end"},number(value)));
  }
  let last=-Infinity;
  for(const value of xs){
    if(value!==xs.at(-1) && (x(value)-last<64 || right-x(value)<64))continue;
    last=x(value);
    chart.append(svg("text",{x:x(value),y:234,"text-anchor":"middle"},value));
  }
  const markers=[];
  for(const [index,model] of models.entries()){
    const series=svg("g",{class:"cmp-series cmp-series-"+index%4});
    const label=el("span",undefined,"cmp-series-"+index%4);
    label.append(el("i"),model);
    key.append(label);
    const byX=new Map(points.filter(p=>p.model===model).map(p=>[p.x,p]));
    let segment=[];
    function finish(){
      if(segment.length>1)series.append(svg("polyline",{points:segment.join(" ")}));
      segment=[];
    }
    for(const value of xs){
      const point=byX.get(value);
      if(!point?.n){finish();continue;}
      const cx=x(point.x),cy=y(point.value);
      segment.push(cx+","+cy);
      const title=model+" · "+axisNames[axis]+" "+point.x+" · "+metric+" "+number(point.value)+" · n="+point.n;
      const mark=svg("g",{role:"button",tabindex:0,"aria-label":title,class:"cmp-mark cmp-series-"+index%4});
      mark.append(svg("title",{},title),svg("circle",{cx,cy,r:12,class:"cmp-hit"}),
        svg("circle",{cx,cy,r:5,class:"cmp-dot"}));
      mark.onclick=()=>choose(point);
      mark.onkeydown=e=>{
        if(e.key==="Enter" || e.key===" "){e.preventDefault(); choose(point);}
      };
      markers.push(mark);
    }
    finish();
    chart.append(series);
  }
  chart.append(...markers);
  const canvas=el("div",undefined,"cmp-plot");
  canvas.append(chart);
  wrap.append(key,canvas);
  return wrap;
}

// A mark represents one measured row, never a mean across runs. Use the same
// checked snapshots as the table, including historical versions and exclusions.
const errorMetrics=["MSE","MAE"];
const windowKey=row=>JSON.stringify([row.dataset,row.params.seq_len,row.params.pred_len]);
async function errorSeries(data,records,load){
  if(!errorMetrics.includes(data.metric) || (data.axis && data.axis!=="pred_len"))return [];
  const models=new Map();
  let paired=false;
  for(const row of data.rows){
    if(!row.dataset || !row.model || !(row.params.pred_len>0))continue;
    const key=windowKey(row);
    if(models.has(key) && models.get(key)!==row.model){paired=true;break;}
    models.set(key,row.model);
  }
  if(!paired)return [];
  const other=errorMetrics.find(m=>m!==data.metric && data.metrics.includes(m));
  if(!other)return [data];
  const peer=await load({records,metric:other,axis:data.axis});
  // The server emits measurements in selection order for either metric.
  if(peer.rows.length!==data.rows.length || peer.rows.some((r,i)=>{
    const a=data.rows[i];
    return r.id!==a.id || r.version!==a.version || r.row!==a.row || r.model!==a.model || windowKey(r)!==windowKey(a);
  }))throw Error("实验结果已变化，请刷新后重新选择。");
  return data.metric==="MSE"?[data,peer]:[peer,data];
}

const validError=r=>Number.isFinite(r.value) && r.value>=0;

// Round the displayed bounds outwards, leaving the measurements untouched.
function errorScale(min,max){
  if(min===max)return {ticks:[min],y:()=>50};
  const target=(max-min)/3;
  const power=10**Math.floor(Math.log10(target));
  const step=power*[1,2,5,10].find(n=>n*power>=target);
  const low=Math.floor(min/step)*step, high=Math.ceil(max/step)*step;
  const count=Math.round((high-low)/step);
  if(!Number.isFinite(high) || !(count>0 && count<=5)){
    return {ticks:[max,min],y:v=>(max-v)/(max-min)*100};
  }
  const ticks=Array.from({length:count+1},(_,i)=>low+i*step);
  return {ticks,y:v=>(high-v)/(high-low)*100};
}

// A discrete position belongs to a source row, including repeated model names.
// Both metrics share the same plot and record order. Missing values break
// only the series they belong to.
function modelPlot(indices,columns,connected,mark){
  const plot=el("div",undefined,"cmp-model-chart");
  const legend=el("div",undefined,"cmp-model-legend");
  const separate=columns.length===2 && columns[0].unit!==columns[1].unit;
  const shared=!separate && errorScale(Math.min(...columns.map(c=>c.min)),Math.max(...columns.map(c=>c.max)));
  const scales=columns.map(({min,max})=>separate?errorScale(min,max):shared);
  columns.forEach(({metric,unit},j)=>{
    const key=el("span",metric+(unit?" · "+unit:"")+(separate?(j?" · 右轴":" · 左轴"):""));
    key.dataset.metric=metric;
    key.prepend(el("i"));
    legend.append(key);
  });
  legend.classList.toggle("dots-only",!connected);
  const scroll=el("div",undefined,"cmp-model-plot");
  scroll.tabIndex=0;
  scroll.setAttribute("role","group");
  scroll.setAttribute("aria-label","比较对象实测值，按原始记录顺序排列");
  const canvas=el("div",undefined,"cmp-model-canvas");
  canvas.classList.toggle("two-axes",separate);
  const track=el("div",undefined,"cmp-model-track");
  function makeAxis(j){
    const axis=el("div",undefined,"cmp-model-axis");
    if(separate)axis.dataset.metric=columns[j].metric;
    if(j)axis.classList.add("right");
    const {ticks,y}=scales[j];
    for(const tick of ticks){
      const label=el("span",number(tick));
      label.style.top=y(tick)+"%";
      axis.append(label);
      if(!j){
        const rule=el("i");
        rule.style.top=label.style.top;
        track.append(rule);
      }
    }
    return axis;
  }
  canvas.append(makeAxis(0),track);
  if(separate)canvas.append(makeAxis(1));
  const drawing=svg("svg",{viewBox:"0 0 "+indices.length+" 100",preserveAspectRatio:"none","aria-hidden":"true"});
  track.append(drawing);
  columns.forEach(({metric,rows},j)=>{
    const path=svg("g",{"data-metric":metric});
    drawing.append(path);
    let segment=[];
    function finish(){
      if(connected && segment.length>1)path.append(svg("polyline",{points:segment.join(" "),"vector-effect":"non-scaling-stroke"}));
      segment=[];
    }
    indices.forEach((i,x)=>{
      const row=rows[i];
      const point=mark(metric,row,i,"cmp-model-point");
      point.style.left=((x+.5)/indices.length*100)+"%";
      const other=columns[1-j]?.rows[i];
      const peer=other && validError(other)?scales[1-j].y(other.value):null;
      if(validError(row)){
        const top=scales[j].y(row.value);
        segment.push((x+.5)+","+top);
        point.style.top=top+"%";
        // Keep labels on opposite sides, even when the two values coincide.
        point.classList.toggle("below",peer===null?top>50:top>peer || (top===peer && j===0));
        if(peer!==null && Math.abs(top-peer)<3)point.classList.add("near");
      }else{
        finish();
        point.dataset.metric=metric;
        point.textContent=metric+" —";
        point.style.top=peer>50?"0%":"100%";
      }
      track.append(point);
    });
    finish();
  });
  const labels=el("div",undefined,"cmp-model-labels");
  for(const i of indices){
    const label=el("span",columns[0].rows[i].model);
    label.prepend(el("small","#"+(i+1)));
    labels.append(label);
  }
  canvas.append(el("small","比较对象","cmp-model-axis"),labels);
  if(separate)canvas.append(el("small","","cmp-model-axis right"));
  scroll.append(canvas);
  scroll.style.setProperty("--count",indices.length);
  if(indices.length>2)scroll.classList.add("has-more");
  plot.append(legend,scroll);
  return plot;
}

function modelComparison(series,data,condition,ui,choose,view){
  if(!series.length)return null;
  const index=data.rows.findIndex(r=>r.group===condition.number);
  const reference=data.rows[index], key=windowKey(reference);
  const {seq_len,pred_len}=reference.params;
  if(!reference.dataset || !(pred_len>0) || data.rows.some(r=>r.group===condition.number && windowKey(r)!==key))return null;
  let indices=data.rows.flatMap((r,i)=>r.model && windowKey(r)===key && series.some(s=>validError(s.rows[i]))?[i]:[]);
  // Never put different units on a shared scale. A missing measurement is
  // still shown as a dash alongside its other metric.
  for(const {rows} of series){
    const anchor=validError(rows[index])?index:indices.find(i=>validError(rows[i]));
    if(anchor!==undefined)indices=indices.filter(i=>!validError(rows[i]) || rows[i].unit===rows[anchor].unit);
  }
  if(new Set(indices.map(i=>data.rows[i].model)).size<2)return null;
  const columns=series.flatMap(({metric,rows})=>{
    const values=indices.map(i=>rows[i]).filter(validError);
    if(!values.length)return [];
    return [{metric,rows,unit:values[0].unit,min:values.reduce((m,r)=>Math.min(m,r.value),Infinity),
      max:values.reduce((m,r)=>Math.max(m,r.value),0)}];
  });
  if(!columns.some(c=>new Set(indices.filter(i=>validError(c.rows[i])).map(i=>c.rows[i].model)).size>=2))return null;
  const chart=el("section",undefined,"cmp-model");
  const title=[reference.dataset,seq_len?"输入 "+seq_len+" 步":"输入长度未知","预测 "+pred_len+" 步"].join(" · ");
  const switches=el("div",undefined,"cmp-model-switch");
  switches.setAttribute("role","group");
  switches.setAttribute("aria-label","对比图类型");
  const frame=el("div",undefined,"cmp-model-frame"), caption=ui.hint("");
  chart.append(ui.group(el("h3",title),switches),frame,caption);
  const unverified=columns.some(c=>!c.unit);
  const mixed=columns.some(c=>new Set(indices.map(i=>c.rows[i].group)).size>1);
  const note=unverified?"单位未核实，原始值不合并、不排名。":
    mixed?"不同配置或版本分开展示，不合并、不排名。":"每条记录单独显示。";
  function mark(metric,row,i,cls){
    if(!validError(row)){
      const missing=el("span","—","cmp-model-missing");
      missing.title=row.value===null?"缺少 "+metric:metric+" 超出有效范围";
      return missing;
    }
    const label=row.model+" · 原始记录 "+(i+1)+" · "+metric+" "+row.value;
    const button=ui.button("",()=>choose(metric,row),cls);
    button.append(el("span",number(row.value)));
    button.dataset.metric=metric;
    button.title=label;
    button.setAttribute("aria-label",label+"，查看来源");
    return button;
  }
  function render(){
    const bars=view.type==="bars", connected=view.type==="line";
    for(const button of switches.children)button.setAttribute("aria-pressed",String(button.dataset.view===view.type));
    chart.classList.toggle("cmp-bars",bars);
    chart.setAttribute("aria-label",title+" 实测值对比");
    frame.replaceChildren(bars?modelBars(indices,columns,mark,ui):modelPlot(indices,columns,connected,mark));
    caption.textContent=(connected?"按记录顺序连线，仅辅助对照。":"")+"点击数值查看来源。"+note;
  }
  for(const [type,label] of [["line","折线图"],["dots","点图"],["bars","柱状图"]]){
    const button=ui.button(label,()=>{view.type=type;render();});
    button.dataset.view=type;
    switches.append(button);
  }
  render();
  return chart;
}

function modelBars(indices,columns,mark,ui){
  const grid=el("div",undefined,"cmp-bar-grid");
  grid.style.setProperty("--metrics",columns.length);
  const header=el("div",undefined,"cmp-bar-head");
  header.append(el("span","比较对象 / 原始序号"));
  for(const {metric,unit,max} of columns){
    const label=el("span",metric+(unit?" · "+unit:""));
    label.append(el("small",max?"0 – "+number(max):"0"));
    header.append(label);
  }
  grid.append(header);
  for(const i of indices){
    const row=columns[0].rows[i], line=el("div",undefined,"cmp-bar-row");
    const name=el("span",row.model,"cmp-bar-name");
    name.append(el("small","#"+(i+1)));
    name.title=row.name+" · "+ui.versionLabel(row);
    line.append(name);
    for(const {metric,rows,max} of columns){
      const r=rows[i];
      const bar=mark(metric,r,i,"cmp-bar");
      if(validError(r))bar.style.setProperty("--amount",(max?r.value/max*100:0)+"%");
      line.append(bar);
    }
    grid.append(line);
  }
  return grid;
}

function resultView(data,ui,controls,series){
  const {hint,button,group,select,field,url,versionLabel,sourceType}=ui;
  const content=el("div",undefined,"cmp-content");
  const heading=el("h3");
  const result=el("div",undefined,"cmp-result");
  const validCount=g=>g.points.filter(p=>p.n>0).length;
  const which=select(data.groups.map(g=>[g.number,"第 "+g.number+" 组 · "+(g.dataset||"研究分组未知")+" · "+
    (g.unit||"单位未知")+" · "+validCount(g)+" 个有效点"]));
  which.name="condition";
  which.value=[...data.groups].sort((a,b)=>validCount(b)-validCount(a))[0].number;
  if(data.groups.length>1)controls.bar.append(field(series.length?"汇总表分组":"可比条件",which));
  function source(row){
    const a=el("a",row.name+" · "+versionLabel(row)+" ↗");
    a.href=url(row);
    a.onclick=event=>{if(!event.metaKey && !event.ctrlKey && !event.shiftKey)ui.modal.close();};
    return a;
  }
  function trace(row){
    const item=el("div",undefined,"cmp-source");
    item.append(source(row),hint(sourceType(row)+" · "+row.file+" · 记录 "+row.row),hint(parameters(row.params)||"可显示的参数未记录"));
    return item;
  }
  function show(){
    const condition=data.groups[Number(which.value)-1];
    const {points,unit,params,reason,dataset,comparable}=condition;
    const axis=data.axis, metric=data.metric, direction=controls.direction.value;
    const title=[dataset||"研究分组未知",metric,unit||"单位未知"].join(" · ");
    const fixed=parameters(params);
    const origin=el("div",undefined,"cmp-origin");
    origin.setAttribute("role","status");
    function sources(name,value,rows,tied=false){
      origin.replaceChildren(el("strong",name+" "+number(value)+" · "+(tied?"同值记录":"数据来源")));
      for(const row of rows){
        const item=trace(row);
        item.prepend(el("span",row.model+" · "+name+" "+number(row.value)+"　"));
        origin.append(item);
      }
      const bounds=origin.getBoundingClientRect(),modal=ui.modal.getBoundingClientRect();
      if(bounds.top<modal.top || bounds.bottom>modal.bottom)origin.scrollIntoView({block:"nearest"});
    }
    function choose(point){
      stats.after(origin);
      const ties=points.filter(p=>p.n && p.value===point.value && p.x===point.x);
      sources(metric,point.value,ties.flatMap(p=>p.rows).map(i=>data.rows[i]),ties.length>1);
    }
    const chart=plot(points,metric,axis,choose);
    const models=!chart && modelComparison(series,data,condition,ui,(name,row)=>{
      models.after(origin);
      sources(name,row.value,[row]);
    },controls.view);
    heading.hidden=Boolean(models);
    heading.textContent="描述性汇总";
    const ranked=new Map();
    for(const p of points){
      if(!p.n || !direction || !comparable)continue;
      const best=ranked.get(p.x);
      if(!best){ranked.set(p.x,{count:1,tied:1,value:p.value});continue;}
      best.count++;
      if(p.value===best.value)best.tied++;
      else if(direction==="lower"?p.value<best.value:p.value>best.value){
        best.value=p.value;
        best.tied=1;
      }
    }
    const rows=points.map(p=>{
      const best=ranked.get(p.x);
      let note=p.note;
      if(p.n && best?.count>1 && p.value===best.value)note=best.tied>1?"并列最优":"最优";
      const value=p.n?button(number(p.value),()=>choose(p),"cmp-value"):"—";
      if(p.n)value.setAttribute("aria-label",p.model+" "+number(p.value)+" 查看来源");
      return [p.model||"未知",...(axis?[String(p.x??"—")]:[]),value,String(p.n),number(p.sd),
        note.includes("最优")?el("strong",note,"exp-first"):note||(p.n===1?"实测值":"均值")];
    });
    const stats=table(["比较对象",...(axis?[axisNames[axis]]:[]),metric,"有效 n","样本标准差","说明"],rows,"cmp-stats");
    const summary=models && data.groups.length>1?"第 "+condition.number+" 组 · "+title:title;
    const first=group(el("h3",summary),el("span",direction==="lower"?"越小越好 ↓":direction==="higher"?"越大越好 ↑":"未设指标方向","exp-overline"));
    result.replaceChildren();
    if(models)result.append(models);
    result.append(first,hint(fixed),hint(reason));
    if(chart)result.append(chart,hint("横轴为"+axisNames[axis]+"，纵轴为 "+metric+"。点击数据点或下表数值核对来源。"));
    else if(!models)result.append(hint(!comparable?"本组单独显示实测值。点击数值核对来源。":
      axis?"本组有序数据不足，表中保留实际值。":"有多个可比点时，可选横轴查看折线。点击数值核对来源。"));
    result.append(stats,origin);
    if(!data.axes.length)result.append(hint("未记录可用于横轴的有序参数。"));
  }
  which.onchange=controls.direction.onchange=show;
  show();
  const raw=table(["序号","组","实验与版本","比较对象","研究分组",data.metric,"单位","参数与来源","说明"],data.rows.map((row,i)=>
    [String(i+1),String(row.group),source(row),row.model||"未知",row.dataset||"未知",String(row.value??"—"),
      row.unit||"未知",[parameters(row.params),row.file].filter(Boolean).join(" · "),row.note||"—"]),"cmp-raw");
  content.append(heading,result,el("h3","原始结果 · "+data.rows.length+" 条"),raw);
  if(data.excluded.length)content.append(hint("另有 "+data.excluded.length+" 条未完成或无实测数据，已排除。"));
  return content;
}

export function openComparison(cards,opened,ui){
  const {modal,button,field,select,group,hint,versionLabel,sourceType,defaultDirection,load}=ui;
  modal.classList.add("exp-analysis");
  const body=el("div",undefined,"cmp-layout"),picker=el("aside"),main=el("div",undefined,"cmp-main");
  const list=el("div",undefined,"cmp-list"),count=hint(""),status=hint("");
  const help=el("details",undefined,"cmp-help");
  help.append(el("summary","如何准备可比结果？"),
    hint("每条结果标明比较对象（model）、分组（dataset）、单位和固定参数。不同随机种子可作为独立重复。每个文件可单独导入成一条记录。"),
    el("code","model,dataset,accuracy,unit,split,seed"),
    el("code","Baseline,GroupA,85.2,%,test,1"),
    hint("多指标 JSON 可在 config.units 中按指标注明单位。不同版本单独展示，未记录单位或关键配置时不合并。"));
  const intro=el("div",undefined,"cmp-intro");
  intro.append(el("h3","描述性汇总"),hint("选择记录，再点「生成对比」。按研究分组、单位和参数汇总。点击表格中的数值可查看原始记录和版本。"),help);
  const controls=el("div",undefined,"cmp-controls");
  const content=el("div");
  const picked=new Map(),latest=[];
  const view={type:"line"};
  let token=0;
  const submit=button("生成对比",()=>calculate(),"primary");
  status.setAttribute("role","status");
  function selectionChanged(){
    token++;
    count.textContent="已选 "+picked.size+" 条";
    submit.disabled=!picked.size || picked.size>64;
    status.textContent=picked.size>64?"一次最多比较 64 条记录。":"";
    controls.replaceChildren();
    intro.append(help);
    content.replaceChildren(intro);
  }
  function option(card,version){
    const label=el("label",undefined,"cmp-option"),input=el("input");
    const current=version===card.version;
    const key=card.id+"@"+version;
    input.type="checkbox";
    input.value=key;
    input.record={id:card.id,version};
    if(current)latest.push(input);
    const title=el("span");
    if(current)title.append(el("strong",card.name));
    title.append(el("small",[sourceType(card),versionLabel({...card,version})].join(" · ")));
    label.append(input,title);
    input.onchange=()=>{
      if(input.checked)picked.set(key,input.record);
      else picked.delete(key);
      selectionChanged();
    };
    if(card.id===opened?.id && version===opened.version){
      input.checked=true;
      picked.set(key,input.record);
    }
    return label;
  }
  for(const card of cards){
    if(card.source!=="import" || card.status!=="completed" || !card.rows.length)continue;
    const item=el("div",undefined,"cmp-entry");
    item.append(option(card,card.version));
    if(card.version>1){
      const history=el("details",undefined,"cmp-history");
      history.append(el("summary","选择历史版本"));
      for(let v=card.version-1;v>0;v--)history.append(option(card,v));
      history.open=Boolean(history.querySelector(":checked"));
      item.append(history);
    }
    list.append(item);
  }
  function chooseAll(all){
    picked.clear();
    for(const input of list.querySelectorAll("input"))input.checked=false;
    if(all)for(const input of latest){
      input.checked=true;
      picked.set(input.value,input.record);
    }
    selectionChanged();
  }
  async function calculate(metric="",axis="",keepDirection=null){
    const id=++token;
    submit.disabled=true;
    status.textContent="正在核对版本和参数…";
    try{
      const records=[...picked.values()];
      const data=await load({records,metric,axis});
      if(!modal.open || id!==token)return;
      const series=await errorSeries(data,records,load);
      if(!modal.open || id!==token)return;
      const metricInput=select(data.metrics.map(m=>[m,m]));
      const direction=select([["","不排序"],["lower","越小越好 ↓"],["higher","越大越好 ↑"]]);
      const axisInput=select([["","按条件汇总"],...data.axes.map(k=>[k,axisNames[k]])]);
      direction.name="direction";
      metricInput.name="metric";
      axisInput.name="axis";
      metricInput.value=data.metric;
      direction.value=keepDirection??defaultDirection(data.metric);
      axisInput.value=data.axis;
      metricInput.onchange=()=>calculate(metricInput.value,axisInput.value);
      axisInput.onchange=()=>calculate(metricInput.value,axisInput.value,direction.value);
      controls.replaceChildren(field("实测指标",metricInput),field("指标方向",direction),field("横轴",axisInput));
      content.replaceChildren(resultView(data,ui,{bar:controls,direction,view},series),
        hint("n 为有效实测数。仅同条件且种子不同的独立重复计算均值和样本标准差。单次显示实测值，缺值保留为空。"),help);
      status.textContent="";
      if(matchMedia("(max-width:760px)").matches)main.scrollIntoView({block:"start"});
    }catch(error){
      if(id===token){controls.replaceChildren();intro.append(help);content.replaceChildren(intro);status.textContent=error.message;}
    }finally{
      if(id===token)submit.disabled=false;
    }
  }
  picker.append(group(el("h3","选择记录"),count),group(button("全选最新",()=>chooseAll(true)),button("清空",()=>chooseAll(false))),
    list,hint("仅列出已完成且有实测值的实验。"),submit);
  if(!latest.length)list.append(hint("暂无可用结果。请先导入研究数据。"));
  main.append(status,controls,content);
  body.append(picker,main);
  modal.append(body);
  selectionChanged();
}
