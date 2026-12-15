const SVG_NS = "http://www.w3.org/2000/svg";
const objectSelector = "[data-edit-id]";
const shapeTags = new Set(["rect", "path", "line", "circle", "ellipse", "polygon", "polyline"]);
const svgTags = new Set(["svg","g","text","tspan","title","desc","defs","use","image","clipPath","mask",
  "linearGradient","radialGradient","stop","symbol","pattern", ...shapeTags]);
const svgAttrs = new Set(("viewBox width height x y x1 y1 x2 y2 cx cy r rx ry d points transform " +
  "fill stroke stroke-width stroke-linecap stroke-linejoin opacity fill-opacity stroke-opacity " +
  "font-family font-size font-style font-weight text-anchor dominant-baseline role textLength lengthAdjust " +
  "id version preserveAspectRatio href xlink:href fill-rule clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits " +
  "stroke-dasharray stroke-dashoffset stroke-miterlimit gradientUnits gradientTransform spreadMethod offset stop-color stop-opacity " +
  "fx fy patternUnits patternContentUnits patternTransform mask-type dx dy rotate letter-spacing xml:space " +
  "data-edit-id data-edit-kind data-edit-label data-layout data-group data-series data-score data-length").split(" "));

const localRef = /^#[a-z_][\w.:-]*$/i;
const paintRef = /^url\(#[a-z_][\w.:-]*\)$/i;
function allowedAttribute(node, attr) {
  if (!svgAttrs.has(attr.name)) return false;
  if (attr.localName === "href") {
    if (node.localName === "image") return /^data:image\/(?:png|jpeg|webp);base64,[a-z\d+/=\s]+$/i.test(attr.value);
    return ["use","linearGradient","radialGradient","pattern"].includes(node.localName) && localRef.test(attr.value);
  }
  if (["clip-path","mask"].includes(attr.name)) return paintRef.test(attr.value);
  if (["fill","stroke","stop-color"].includes(attr.name)) {
    return paintRef.test(attr.value) || /^(?:#[\da-f]{3,8}|none|white|black|transparent|currentColor|rgba?\([\d\s,.%+-]+\))$/i.test(attr.value);
  }
  return true;
}

function readScene(xml) {
  const doc = new DOMParser().parseFromString(xml, "image/svg+xml");
  const root = doc.documentElement;
  if (doc.doctype || root.localName !== "svg" || root.namespaceURI !== SVG_NS || doc.querySelector("parsererror")) {
    throw new Error("图形格式有误，请重新生成预览。");
  }
  // Only the drawing vocabulary produced by the local renderer reaches the live DOM.
  for (const node of [root, ...root.querySelectorAll("*")]) {
    if (node !== root && (node.namespaceURI !== SVG_NS || !svgTags.has(node.localName))) {
      node.remove();
      continue;
    }
    for (const attr of Array.from(node.attributes)) {
      if (!allowedAttribute(node, attr)) {
        node.removeAttributeNode(attr);
      }
    }
  }
  return document.importNode(root, true);
}

function html(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}
function field(caption, control) {
  const label = html("label", caption);
  label.append(control);
  return label;
}
function action(caption) {
  const button = html("button", caption);
  button.type = "button";
  return button;
}
function textValue(node) {
  return [...node.childNodes].filter(child => child.nodeType === Node.TEXT_NODE).map(child => child.data).join("");
}
function setText(node, value) {
  let first;
  for (const child of [...node.childNodes]) {
    if (child.nodeType !== Node.TEXT_NODE) continue;
    if (!first) { first = child; first.data = value; }
    else child.remove();
  }
  if (!first) node.prepend(document.createTextNode(value));
}
function restoreAttr(node, name, value) {
  if (value === null) node.removeAttribute(name);
  else node.setAttribute(name, value);
}
function readObject(node) {
  const kind = node.dataset.editKind;
  const text = kind === "text" ? (node.localName === "text" ? node : node.querySelector("text")) : null;
  const shape = kind === "shape" ? (shapeTags.has(node.localName) ? node : node.querySelector([...shapeTags].join(","))) : null;
  const painted = text || shape;
  const paint = painted?.getAttribute("fill") === "none" && painted.hasAttribute("stroke") ? "stroke" : "fill";
  return {node, id:node.dataset.editId, label:node.dataset.editLabel || node.dataset.editId, kind,
    transform:node.getAttribute("transform"), text, originalText:text && textValue(text),
    tooltip:text?.querySelector("title"), originalTooltip:text?.querySelector("title")?.textContent,
    painted, paint, originalPaint:painted?.getAttribute(paint)};
}
function validEdit(record, value) {
  const edit = {};
  for (const key of ["x", "y"]) {
    if (Number.isFinite(value?.[key]) && value[key] !== 0) edit[key] = value[key];
  }
  if (record.text && typeof value?.text === "string" && value.text !== record.originalText) edit.text = value.text;
  if (record.painted && /^#[\da-f]{6}$/i.test(value?.color) && value.color !== record.originalPaint) edit.color = value.color;
  return edit;
}

function applyAppearance(record, edit) {
  if (edit.x || edit.y) {
    record.node.setAttribute("transform", `translate(${edit.x || 0} ${edit.y || 0}) ` + (record.transform || ""));
  } else restoreAttr(record.node, "transform", record.transform);
  if (record.text) {
    setText(record.text, edit.text ?? record.originalText);
    if (record.tooltip) record.tooltip.textContent = edit.text ?? record.originalTooltip;
  }
  if (record.painted) restoreAttr(record.painted, record.paint, edit.color ?? record.originalPaint);
}

// Cuts are saved as a sequence of fractions of the current viewport. This keeps
// the original PDF coordinates, raster resolution and editable layers intact.
const cutKey = "$canvas";
const maxCuts = 100;
function readCuts(value) {
  if (!Array.isArray(value)) return [];
  return value.slice(0,maxCuts).filter(step => {
    if (step?.kind === "remove") return typeof step.id === "string";
    const box = step?.box;
    return ["crop","erase"].includes(step?.kind) && Array.isArray(box) && box.length === 4 &&
      box.every(n=>Number.isFinite(n) && n>=0 && n<=1) && box[2]>box[0] && box[3]>box[1];
  });
}

function svgElement(name,attrs={}) {
  const node = document.createElementNS(SVG_NS,name);
  for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
  return node;
}

function applyCuts(root,steps) {
  if (!steps.length) return;
  const nodes = new Map([...root.querySelectorAll(objectSelector)].map(n=>[n.dataset.editId,n]));
  const view = root.viewBox.baseVal;
  let serial=0;
  for (const step of steps) {
    if (step.kind==="remove") { nodes.get(step.id)?.remove(); continue; }
    const {x,y,width:w,height:h} = view;
    const [left,top,right,bottom] = step.box;
    const x0=x+left*w, y0=y+top*h, x1=x+right*w, y1=y+bottom*h;
    if (x1-x0<0.01 || y1-y0<0.01) continue;
    if (step.kind==="crop") {
      root.setAttribute("viewBox",[x0,y0,x1-x0,y1-y0].join(" "));
      root.setAttribute("width",x1-x0);
      root.setAttribute("height",y1-y0);
      continue;
    }
    // Clip the drawing, not the definitions or editor overlay. Nested clipping
    // keeps overlapping erased areas transparent, including in PNG exports.
    let id;
    do { id="ve-cut-"+(++serial); } while (root.querySelector("#"+id));
    const clip=svgElement("clipPath",{id,clipPathUnits:"userSpaceOnUse"});
    const rect=(l,t,r,b)=>"M"+l+" "+t+"H"+r+"V"+b+"H"+l+"Z";
    clip.append(svgElement("path",{"clip-rule":"evenodd",d:rect(x,y,x+w,y+h)+rect(x0,y0,x1,y1)}));
    const defs=svgElement("defs"), group=svgElement("g",{"clip-path":"url(#"+id+")"});
    defs.append(clip);
    for (const child of [...root.children]) {
      if (!["defs","title","desc"].includes(child.localName)) group.append(child);
    }
    root.append(defs,group);
  }
}

function cutAction(box,keep) {
  const [l,t,r,b]=box;
  if (keep) return {kind:"crop",box};
  // A whole edge should be trimmed without leaving a blank strip.
  if (t===0 && b===1 && r===1) return {kind:"crop",box:[0,0,l,1]};
  if (t===0 && b===1 && l===0) return {kind:"crop",box:[r,0,1,1]};
  if (l===0 && r===1 && b===1) return {kind:"crop",box:[0,0,1,t]};
  if (l===0 && r===1 && t===0) return {kind:"crop",box:[0,b,1,1]};
  return {kind:"erase",box};
}

function serializeScene(root) {
  const copy = root.cloneNode(true);
  copy.querySelectorAll("[data-editor-selection]").forEach(node=>node.remove());
  const title = copy.querySelector(":scope > title");
  const visibleTitle = copy.querySelector('[data-edit-id="title"]');
  if (title && visibleTitle?.localName === "text") title.textContent = textValue(visibleTitle);
  for (const node of copy.querySelectorAll(objectSelector)) {
    for (const name of ["data-edit-id","data-edit-label","data-edit-kind"]) node.removeAttribute(name);
  }
  return new XMLSerializer().serializeToString(copy);
}

export function editedSVG(xml, edits) {
  const root = readScene(xml);
  for (const node of root.querySelectorAll(objectSelector)) {
    if (!Object.hasOwn(edits, node.dataset.editId)) continue;
    const record = readObject(node);
    applyAppearance(record, validEdit(record, edits[record.id]));
  }
  applyCuts(root,readCuts(edits[cutKey]));
  return serializeScene(root);
}

// The renderer identifies chart layers by dataset and series, never by row
// position. Value labels also contain the raw score. A changed score may take
// over a label's position and colour, but never its old, manually typed value.
export function matchChartLayers(xml, previous={}) {
  const scene = readScene(xml);
  const objects = new Map([...scene.querySelectorAll(objectSelector)].map(node=>[node.dataset.editId,node]));
  const scoreKey = id => id.slice(0,id.lastIndexOf("/"));
  const scores = new Map([...objects.keys()].filter(id=>id.startsWith("value/")).map(id=>[scoreKey(id),id]));
  const edits = {}, unmatched = [];
  for (const [id, value] of Object.entries(previous)) {
    if (id===cutKey) {
      const cuts=readCuts(value).filter(step=>{
        if (step.kind!=="remove" || objects.has(step.id)) return true;
        unmatched.push(step.id);
        return false;
      });
      if (cuts.length) edits[cutKey]=cuts;
      continue;
    }
    const key = objects.has(id) ? id : id.startsWith("value/") && scores.get(scoreKey(id));
    if (!key) {
      try { unmatched.push(decodeURIComponent(id)); }
      catch { unmatched.push(id); }
      continue;
    }
    const edit = validEdit(readObject(objects.get(key)),value);
    if (key !== id && value?.text != null) {
      delete edit.text;
      unmatched.push(objects.get(key).dataset.editLabel + "（数值已变，已采用新值）");
    }
    if (Object.keys(edit).length) edits[key] = edit;
  }
  return {edits,unmatched};
}

export function mountVectorEditor(container, {onChange} = {}) {
  const editor = html("div");
  editor.className = "ve-editor";
  const toolbar = html("div");
  toolbar.className = "ve-toolbar";
  const picker = html("select");
  const parent = action("选上一级");
  toolbar.append(field("编辑对象", picker), parent);
  const region=action("框选区域"), remove=action("删除对象"), keep=action("只保留选区");
  const undo=action("撤销"), redo=action("重做");
  region.className="ve-region";
  remove.className="ve-remove";
  keep.className="ve-keep";
  undo.title="撤销上一次删除或裁剪 (Ctrl+Z)";
  redo.title="重做删除或裁剪 (Ctrl+Shift+Z)";
  toolbar.append(region,remove,keep,undo,redo);
  const canvas = html("div");
  canvas.className = "ve-canvas";
  canvas.tabIndex = 0;
  canvas.setAttribute("role", "group");
  canvas.setAttribute("aria-label", "图形画布。选择对象后可用方向键移动，按住 Shift 快速移动。");
  const help = html("p");
  help.setAttribute("role","status");
  help.className = "ve-hint";
  const properties = html("div");
  properties.className = "ve-properties";
  const textInput = html("input"); textInput.type = "text";
  const colorInput = html("input"); colorInput.type = "color";
  const textField = field("文字内容", textInput);
  const colorField = field("颜色", colorInput);
  const reset = action("还原此对象");
  properties.append(textField, colorField, reset);
  editor.append(toolbar,help,canvas,properties);
  container.replaceChildren(editor);

  const records = new Map();
  const edits = new Map();
  let svg, outline, selected, drag;
  let source, marquee, selecting=false, box=null, cuts=[], future=[];

  function updateTools(message) {
    const full=cuts.length>=maxCuts;
    region.textContent=selecting?"取消框选":"框选区域";
    region.setAttribute("aria-pressed",String(selecting));
    canvas.classList.toggle("ve-selecting",selecting);
    remove.textContent=selecting?"删除选区":"删除对象";
    remove.disabled=full || !(selecting?box:selected);
    keep.hidden=!selecting;
    keep.disabled=full || !box;
    undo.disabled=!cuts.length;
    redo.disabled=!future.length;
    help.textContent=message || (full?"已达裁剪次数上限，请先撤销部分操作。":selecting?
      (box?"删除选区会清除框内内容。只保留选区会裁去框外内容。可重新拖动框选。":
        "拖动框选，按 Delete 删除或点「只保留选区」。框到整条边会自动裁去留白，Esc 取消。"):
      "拖动对象调整位置，双击文字改字。框选可裁剪或删除局部，撤销与重做仅用于删除和裁剪。");
  }
  function setSelecting(enabled) {
    selecting=enabled;
    box=null;
    marquee?.remove();
    select(null);
    canvas.focus({preventScroll:true});
  }
  function changeCuts(next,remaining=[]) {
    if (drag) return;
    const saved=getEdits();
    saved[cutKey]=next;
    setScene(source,saved);
    future=remaining;
    updateTools();
    canvas.focus({preventScroll:true});
    commit();
  }
  region.onclick=()=>setSelecting(!selecting);
  remove.onclick=()=>{
    if (box) changeCuts([...cuts,cutAction(box,false)]);
    else if (selected) changeCuts([...cuts,{kind:"remove",id:selected.id}]);
  };
  keep.onclick=()=>{ if (box) changeCuts([...cuts,cutAction(box,true)]); };
  undo.onclick=()=>{ if (cuts.length) changeCuts(cuts.slice(0,-1),[cuts.at(-1),...future]); };
  redo.onclick=()=>{ if (future.length) changeCuts([...cuts,future[0]],future.slice(1)); };

  function drawBox(event) {
    const {x,y,width,height}=svg.viewBox.baseVal;
    const local=new DOMPoint(event.clientX,event.clientY).matrixTransform(drag.inverse);
    const snap=(n,size)=>n<Math.min(.04,8/size)?0:n>1-Math.min(.04,8/size)?1:n;
    const px=snap((local.x-x)/width,drag.width), py=snap((local.y-y)/height,drag.height);
    drag.anchor??=[px,py];
    const [ax,ay]=drag.anchor;
    const left=Math.min(ax,px),top=Math.min(ay,py),right=Math.max(ax,px),bottom=Math.max(ay,py);
    const w=right-left,h=bottom-top;
    marquee.setAttribute("x",x+left*width);
    marquee.setAttribute("y",y+top*height);
    marquee.setAttribute("width",w*width);
    marquee.setAttribute("height",h*height);
    box=w*drag.width>=4 && h*drag.height>=4 && (w<1 || h<1)?[left,top,right,bottom]:null;
  }

  function findParent(record) {
    const node = record?.node.parentElement?.closest(objectSelector);
    return node && records.get(node.dataset.editId);
  }
  function drawOutline() {
    if (!outline) return;
    outline.removeAttribute("points");
    const screen = svg.getScreenCTM();
    const matrix = selected?.node.getScreenCTM();
    if (!matrix || !screen || !svg.isConnected) return;
    const {x,y,width,height} = selected.node.getBBox();
    const toRoot = screen.inverse().multiply(matrix);
    const points = [[x-2,y-2], [x+width+2,y-2], [x+width+2,y+height+2], [x-2,y+height+2]]
      .map(([px, py]) => new DOMPoint(px,py).matrixTransform(toRoot));
    if (points.every(p => Number.isFinite(p.x) && Number.isFinite(p.y))) {
      outline.setAttribute("points", points.map(p => p.x + "," + p.y).join(" "));
    }
  }
  function select(record) {
    selected = record;
    picker.value = selected?.id || "";
    parent.disabled = !findParent(selected);
    properties.hidden = !selected;
    textField.hidden = !selected?.text;
    colorField.hidden = !selected?.painted;
    if (selected) {
      reset.disabled = !edits.has(selected.id);
      if (selected.text) textInput.value = textValue(selected.text);
      if (selected.painted) {
        const rgb = getComputedStyle(selected.painted)[selected.paint].match(/\d+(?:\.\d+)?/g);
        colorInput.value = rgb?.length >= 3
          ? "#" + rgb.slice(0,3).map(v => Math.round(Number(v)).toString(16).padStart(2,"0")).join("")
          : "#000000";
      }
    }
    drawOutline();
    updateTools();
  }
  function apply(record, changes) {
    const edit = validEdit(record, changes);
    if (Object.keys(edit).length) edits.set(record.id, edit);
    else edits.delete(record.id);
    applyAppearance(record, edit);
    if (selected === record) {reset.disabled = !edits.has(record.id); drawOutline();}
  }
  function getEdits() {
    const result=Object.fromEntries([...edits].map(([key,value]) => [key, {...value}]));
    if (cuts.length) result[cutKey]=structuredClone(cuts);
    return result;
  }
  function commit() { if (onChange) onChange(getEdits()); }
  function editSelected(change) {
    if (!selected) return;
    apply(selected, {...edits.get(selected.id), ...change});
    commit();
  }
  picker.onchange = () => {
    const record=records.get(picker.value);
    if (selecting) setSelecting(false);
    select(record);
  };
  parent.onclick = () => {select(findParent(selected)); canvas.focus({preventScroll:true});};
  textInput.oninput = () => editSelected({text:textInput.value});
  colorInput.oninput = () => editSelected({color:colorInput.value});
  reset.onclick = () => {if (selected) {apply(selected, {}); select(selected); commit();}};

  function recordAt(target) {
    const node = target?.closest?.(objectSelector);
    return node && records.get(node.dataset.editId);
  }
  function editText() {
    if (selected?.text) {textInput.focus(); textInput.select();}
  }
  function endDrag() {
    if (!drag) return;
    if (canvas.hasPointerCapture(drag.pointer)) canvas.releasePointerCapture(drag.pointer);
    drag = null;
    canvas.classList.remove("ve-dragging");
  }
  canvas.onpointerdown = event => {
    if (event.button !== 0 || !event.isPrimary || drag) return;
    const hit = recordAt(event.target);
    canvas.focus({preventScroll:true});
    if (selecting) {
      const matrix=svg.getScreenCTM(),view=svg.viewBox.baseVal;
      if (!matrix || !view.width || !view.height) return;
      event.preventDefault();
      drag={pointer:event.pointerId,region:true,inverse:matrix.inverse(),
        width:view.width*Math.hypot(matrix.a,matrix.b),height:view.height*Math.hypot(matrix.c,matrix.d)};
      svg.append(marquee);
      drawBox(event);
      updateTools();
      canvas.setPointerCapture(event.pointerId);
      return;
    }
    if (!hit) {select(null); return;}
    const keepGroup = selected?.kind === "group" && selected.node.contains(hit.node);
    const record = keepGroup ? selected : hit;
    select(record);
    const matrix = record.node.parentElement.getScreenCTM();
    if (!matrix) return;
    event.preventDefault();
    drag = {pointer:event.pointerId, record, hit, moved:false, inverse:matrix.inverse(),
      startX:event.clientX, startY:event.clientY, before:{...edits.get(record.id)}};
    canvas.setPointerCapture(event.pointerId);
  };
  canvas.onpointermove = event => {
    if (!drag || drag.pointer !== event.pointerId) return;
    if (drag.region) {drawBox(event);return;}
    const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
    if (!drag.moved && Math.hypot(dx,dy) < 2) return;
    drag.moved = true;
    canvas.classList.add("ve-dragging");
    const delta = new DOMPoint(dx,dy,0,0).matrixTransform(drag.inverse);
    apply(drag.record, {...drag.before,
      x:Number(((drag.before.x || 0) + delta.x).toFixed(3)),
      y:Number(((drag.before.y || 0) + delta.y).toFixed(3))});
  };
  canvas.onpointerup = event => {
    if (!drag || drag.pointer !== event.pointerId) return;
    if (drag.region) {
      drawBox(event);
      endDrag();
      if (!box) marquee.remove();
      updateTools(box?null:"请框选图中的一部分，不要选整张图或过小区域。");
      return;
    }
    if (drag.moved) commit(); else select(drag.hit);
    endDrag();
  };
  canvas.onpointercancel = canvas.onlostpointercapture = event => {
    if (drag?.pointer !== event.pointerId) return;
    if (drag.region) {endDrag();setSelecting(true);}
    else {apply(drag.record, drag.before); endDrag();}
  };
  canvas.ondblclick = event => {
    if (selecting) return;
    const hit = recordAt(event.target) || recordAt(document.elementFromPoint(event.clientX, event.clientY));
    if (hit?.text) { select(hit); editText(); }
  };
  canvas.onkeydown = event => {
    if (event.key==="Escape" && selecting) {
      event.preventDefault(); event.stopPropagation();endDrag();setSelecting(false);return;
    }
    if (drag) return;
    if (["Delete","Backspace"].includes(event.key)) {
      event.preventDefault();
      if (!event.repeat && !remove.disabled) remove.click();
      return;
    }
    if ((event.ctrlKey||event.metaKey) && ["z","y"].includes(event.key.toLowerCase())) {
      event.preventDefault();
      (event.shiftKey||event.key.toLowerCase()==="y"?redo:undo).click();return;
    }
    if (!selected) return;
    if (event.key === "Escape") {event.preventDefault(); event.stopPropagation(); select(null); return;}
    if (event.key === "Enter" && selected.text) {event.preventDefault(); editText(); return;}
    const direction = {ArrowLeft:[-1,0], ArrowRight:[1,0], ArrowUp:[0,-1], ArrowDown:[0,1]}[event.key];
    if (!direction) return;
    event.preventDefault();
    const distance = event.shiftKey ? 10 : 1;
    const basis = selected.node.parentElement.getScreenCTM().inverse().multiply(svg.getScreenCTM());
    const delta = new DOMPoint(direction[0]*distance, direction[1]*distance,0,0).matrixTransform(basis);
    const edit = edits.get(selected.id) || {};
    editSelected({x:(edit.x || 0) + delta.x, y:(edit.y || 0) + delta.y});
  };
  function clear() {
    endDrag();
    source=null;box=null;selecting=false;cuts=[];future=[];marquee=null;
    svg = null; outline = null; selected = null;
    records.clear(); edits.clear();
    picker.replaceChildren(); canvas.replaceChildren();
    editor.hidden = true;
  }
  function setScene(xml, saved = {}) {
    const root = readScene(xml);
    const previousId = selected?.id;
    clear();
    source=xml;
    cuts=readCuts(saved?.[cutKey]);
    svg = root;
    canvas.append(svg);
    editor.hidden = false;
    const placeholder = html("option", "在画布上点选，或从此处选择");
    placeholder.value = "";
    picker.append(placeholder);
    for (const node of svg.querySelectorAll(objectSelector)) {
      const record = readObject(node);
      if (!record.id || records.has(record.id)) continue;
      records.set(record.id, record);
      if (saved && Object.hasOwn(saved, record.id)) apply(record, saved[record.id]);
    }
    applyCuts(svg,cuts);
    for (const record of records.values()) {
      if (!svg.contains(record.node)) continue;
      const option=html("option",record.label);
      option.value=record.id;
      picker.append(option);
    }
    const view=svg.viewBox.baseVal;
    canvas.style.setProperty("--ve-ratio",view.width/view.height || 1);
    marquee=svgElement("rect",{"data-editor-selection":"","pointer-events":"none",
      fill:"var(--accent)","fill-opacity":".16",stroke:"var(--accent)","stroke-width":"2",
      "stroke-dasharray":"6 3","vector-effect":"non-scaling-stroke"});
    outline = document.createElementNS(SVG_NS, "polygon");
    outline.dataset.editorSelection = "";
    outline.setAttribute("pointer-events","none");
    outline.setAttribute("fill","none");
    outline.setAttribute("stroke","var(--text)");
    outline.setAttribute("stroke-width","1.5");
    outline.setAttribute("stroke-dasharray","4 3");
    outline.setAttribute("vector-effect","non-scaling-stroke");
    svg.append(outline);
    const previous=records.get(previousId);
    select(previous && svg.contains(previous.node)?previous:null);
  }
  function toSVG() {
    return svg ? serializeScene(svg) : "";
  }
  clear();
  return {setScene, getEdits, toSVG, clear, destroy() {clear(); editor.remove();}};
}
