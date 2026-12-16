// Even indices are text. Heading operations therefore move complete pairs.
export const newText = text => ({kind:"text",text});
export const inline = block => block?.kind==="citation" || (block?.kind==="formula" && !block.display);

export function sectionEnd(blocks,index) {
  const level=blocks[index].level;
  let end=index+2;
  while (end<blocks.length && !(blocks[end].kind==="heading" && blocks[end].level<=level)) end+=2;
  return end;
}

export function sibling(blocks,index,delta) {
  const level=blocks[index].level;
  for (let i=index+delta*2;i>=1 && i<blocks.length;i+=delta*2) {
    if (blocks[i].kind!=="heading" || blocks[i].level>level) continue;
    return blocks[i].level===level ? i : -1;
  }
  return -1;
}

export function moveSection(blocks,index,delta) {
  const other=sibling(blocks,index,delta);
  if (other<0) return index;
  const a=Math.min(index,other), b=Math.max(index,other), end=sectionEnd(blocks,b);
  const before=blocks.slice(a,b),after=blocks.slice(b,end);
  blocks.splice(a,end-a,...after,...before);
  return delta<0?a:a+after.length;
}

export function outlinePairs(card,steps,topic="",asBody=[]) {
  const adapt=value=>topic ? (value || "").replaceAll("［我的研究主题］",()=>topic) : value || "";
  function origin(item) {
    const info={};
    for (const key of ["block_id","reader_url","source_url","paper_id"]) {
      if (item?.[key]) info[key]=String(item[key]);
    }
    if (Number(item?.page)>0) info.page=Number(item.page);
    return info;
  }
  return steps.flatMap((step,i)=>{
    const refs=card.sources || [];
    const ref=refs.find(r=>r.block_id && r.block_id===step.block_id) || refs[i] || refs[0];
    const source={...origin(card),...origin(ref),...origin(step),material_id:card.id,
      original_title:step.original_title || step.source_heading || ref?.title || step.heading || ""};
    source.url=source.source_url || source.reader_url || "";
    if (card.type==="outline" && refs.length>1) source.sources=refs.map(origin);
    const prompt=adapt(step.prompt);
    return [{kind:"heading",level:Math.max(1,Math.min(3,Number(step.level)||1)),
      title:adapt(step.heading),hint:asBody[i]?"":prompt,source},newText(asBody[i]?prompt:"")];
  });
}

// Translate a DOM range into text runs and atomic inline objects. KaTeX's
// nested HTML and accessible MathML must never enter the user's plain text.
function runs(root) {
  const parts=[""];
  function visit(node) {
    if (node.nodeType===Node.TEXT_NODE) parts[parts.length-1]+=node.data;
    else if (node.hasAttribute?.("data-token")) parts.push(Number(node.dataset.token),"");
    else if (node.nodeName==="BR") {
      if (node.nextSibling) parts[parts.length-1]+="\n";
    } else {
      if (node.nodeName==="DIV" && node.previousSibling) parts[parts.length-1]+="\n";
      node.childNodes.forEach(visit);
    }
  }
  root.childNodes.forEach(visit);
  return parts;
}
function logicalPoint(box,node,offset) {
  if (!box.contains(node)) return null;
  const r=new Range();
  r.setStart(box,0);r.setEnd(node,offset);
  const pieces=runs(r.cloneContents());
  return {index:Number(box.dataset.index)+pieces.length-1,offset:pieces.at(-1).length};
}

export function focusText(root,{index,offset}) {
  const box=Array.from(root.querySelectorAll(".paragraph")).find(n=>+n.dataset.index<=index && +n.dataset.end>=index);
  if (!box) return;
  box.focus({preventScroll:true});
  const r=new Range();
  let current=+box.dataset.index;
  r.setStart(box,0);
  for (const node of box.childNodes) {
    if (current===index) {
      if (node.nodeType===Node.TEXT_NODE) {
        if (offset<=node.length) {r.setStart(node,offset);break;}
        offset-=node.length;
      } else break;
    }
    if (node.hasAttribute?.("data-token")) current+=2;
    r.setStartAfter(node);
  }
  r.collapse(true);
  const sel=getSelection();sel.removeAllRanges();sel.addRange(r);
}

export function paragraph({blocks,start,end,token,onCaret,onInput,onReshape}) {
  const box=document.createElement("div");
  box.className="paragraph";
  box.dataset.index=start;box.dataset.end=end;
  box.contentEditable="plaintext-only";box.setAttribute("role","textbox");
  box.setAttribute("aria-multiline","true");
  box.setAttribute("aria-label","正文段落 "+(start+1));
  box.dataset.placeholder=start?"继续写作…":"从这里开始写作…";
  for (let i=start;i<=end;i++) {
    if (i%2===0) { if (blocks[i].text) box.append(blocks[i].text); }
    else {
      const node=token(blocks[i],i);
      node.dataset.token=i;node.dataset.index=i;node.contentEditable="false";
      box.append(node);
    }
  }
  function remember() {
    if (!box.isConnected) return;
    const sel=getSelection();
    if (!sel.rangeCount) return;
    const r=sel.getRangeAt(0);
    const from=logicalPoint(box,r.startContainer,r.startOffset);
    const to=logicalPoint(box,r.endContainer,r.endOffset);
    if (from && to) onCaret(to,sel.isCollapsed?null:{from,to});
    else if (from || to) onCaret(to || from,{cross:true});
  }
  box.addEventListener("selectionchange",remember);
  for (const name of ["focus","keyup","mouseup","blur"]) box.addEventListener(name,remember);
  box.ondrop=e=>e.preventDefault();
  box.oninput=()=>{
    const pieces=runs(box);
    remember();
    if (pieces.length!==end-start+1 || pieces.some((part,j)=>j%2 && part!==start+j)) {
      const replacement=pieces.map((part,j)=>j%2 ? blocks[part] : newText(part));
      onReshape(start,end,replacement);
    } else {
      for (let i=start;i<=end;i+=2) blocks[i].text=pieces[i-start];
      onInput();
    }
  };
  // Clicking immediately beside a formula can place the native cursor on
  // the outer editable element. Resolve that boundary before deletion.
  box.onbeforeinput=e=>{
    if (e.isComposing || !["deleteContentBackward","deleteContentForward"].includes(e.inputType)) return;
    const s=getSelection();
    if (!s.isCollapsed) return;
    const p=logicalPoint(box,s.anchorNode,s.anchorOffset);
    if (!p) return;
    const back=e.inputType==="deleteContentBackward";
    if (back ? p.index>start && !p.offset : p.index<end && p.offset===blocks[p.index].text.length) {
      e.preventDefault();
      const left=back?p.index-2:p.index;
      onCaret({index:left,offset:blocks[left].text.length},null);
      onReshape(left,left+2,[newText(blocks[left].text+blocks[left+2].text)]);
    }
  };
  return box;
}
