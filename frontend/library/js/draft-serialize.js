import {validateFormula} from "./formula.js";

// Pure transformations shared by materials, experiments and the writing desk.
export const escapeTeX = value => String(value ?? "").replace(/[\\{}$%&_#^~<>]/g,c=>({
  "\\":"\\textbackslash{}", "^":"\\textasciicircum{}", "~":"\\textasciitilde{}",
  "<":"\\textless{}", ">":"\\textgreater{}",
}[c] || "\\"+c));
const flat = value => String(value ?? "").replace(/\s+/g," ").trim();
// Check public-facing fields before escaping. Private row metadata and file origins
// never enter the serializer. Legacy setups could include arbitrary configuration.
export function hasPrivateSetting(text) {
  const raw=String(text ?? "");
  if (/(?:password|api[_-]?key|access[_-]?key|secret|token|私钥|密钥|密码)["']?\s*[:=]\s*\S|-----BEGIN [\w ]*PRIVATE KEY-----|https?:\/\/[^/\s@]+:[^/\s@]+@/i.test(raw)) return true;
  const value=raw.replace(/https?:\/\/[^\s<>"'，。；）]+/gi,"");
  // A colon followed by a TeX command (e.g. x:\frac{1}{2}) is not a drive.
  if (/(?:file:[\\/]|(?:^|[^\w])(?:[a-z]:\/(?!\/)|[a-z]:\\[^\\\s{}]+(?:\\|\.\w+\b)|\\\\[\w.-]+\\[^\\\s{}]))/i.test(value)) return true;
  if (/(?:^|[\s"'=,;:<>()[\]{}（【，。；：])(?:~?\/(?![./\s])[^/\s<>"'{}]+\/[^\s/]|~[\\/]\S|\/[\w.-]+\.\w+\b)/i.test(value)) return true;
  return /(?:^|[^\w./])\/(?:home|users|tmp|mnt|opt|etc|root|var|private|usr|srv|volumes|media|data|workspace|storage|scratch)\//i.test(value)
    || /(?:cwd|path|dir|目录|路径)\s*[:=]\s*["']?\/[^/\s]/i.test(value);
}

const safeLabel = value => hasPrivateSetting(value) ? "【敏感字段已略去】" : value;
const privacyMessage="含本机路径或敏感设置，请删除相关内容后重试。";

// Inspect labels and attributes, not the byte stream of an embedded raster.
function privateFigure(svg,title) {
  if (hasPrivateSetting(title)) return true;
  if (!svg) return false;
  const labels=String(svg).replace(/data:image\/[\w.+-]+;base64,[a-z0-9+/=\s]+/gi,"")
    .replace(/&#(x[\da-f]+|\d+);/gi,(_,n)=>String.fromCharCode(n[0].toLowerCase()==="x" ? parseInt(n.slice(1),16) : +n))
    .replace(/&(?:quot|apos);/g,'"');
  return hasPrivateSetting(labels) || hasPrivateSetting(labels.replace(/<[^>]*>/g,""));
}

export function assertPublicFigure(svg,title) {
  if (privateFigure(svg,title)) {
    const error=Error("图形"+privacyMessage);
    error.code="private_figure";
    throw error;
  }
}
const markdown = value => String(value ?? "").replace(/([\\\x60*[\]<>$|])/g,"\\$1")
  .replace(/^( {0,3})([#>+\-])/gm,"$1\\$2");
const heading = (title,level,tex,full=false) => {
  const depth = Math.max(1,Math.min(3,Number(level) || 1));
  return tex ? "\\" + ["section","subsection","subsubsection"][depth-1] + "{" + escapeTeX(flat(title)) + "}"
    : "#".repeat(depth + Number(full)) + " " + markdown(flat(title));
};

const figurePath = n => "figures/figure-" + String(n).padStart(3,"0");
export function figureSnippet(title,format="tex",index=1) {
  assertPublicFigure(null,title);
  const file = figurePath(index) + ".png";
  return format==="tex" ? ["\\begin{figure}[htbp]","\\centering",
    "\\includegraphics[width=0.9\\linewidth]{" + file + "}",
    "\\caption{" + escapeTeX(flat(title)) + "}","\\end{figure}"].join("\n")
    : "![" + markdown(flat(title)) + "](" + file + ")";
}

function clipSource(card) {
  const first = card.sources?.[0];
  const page = first?.page || card.page;
  const paperId = card.paper_id || first?.paper_id || "";
  const arxiv = /^arxiv:((?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]*\/[0-9]{7})(?:v[1-9][0-9]*)?)$/i.exec(paperId);
  const openreview = /^openreview:([\w-]+)$/.exec(paperId);
  const pubmed = /^pubmed:([1-9][0-9]{0,8})$/.exec(paperId);
  let url;
  try {
    const parsed = new URL(first?.source_url || card.source_url);
    if (/^https?:$/.test(parsed.protocol) && !parsed.username && !parsed.password &&
        !/^(localhost|127\.|\[::1\])/i.test(parsed.hostname)) {
      url = parsed.origin + parsed.pathname + (/^#page=\d+$/.test(parsed.hash) ? parsed.hash : "");
    }
  } catch { /* Local reading links stay inside the application. */ }
  if (arxiv) url="https://arxiv.org/abs/"+arxiv[1];
  if (openreview) url="https://openreview.net/forum?id="+openreview[1];
  if (pubmed) url="https://pubmed.ncbi.nlm.nih.gov/"+pubmed[1]+"/";
  return [card.paper_name || first?.paper_name || paperId || "论文待核对", page && "第 " + page + " 页",url].filter(Boolean).map(safeLabel).join(" · ");
}

function clipBody(card,excerpt) {
  const {original,excerpt:translation}=card.template || {};
  if (excerpt===undefined || !original?.trim() && (!excerpt.trim() || excerpt.trim()===translation?.trim())) {
    excerpt=original?.trim() ? original : (translation?.trim() ? "译文摘录（请核对原文）\n"+translation : "未提取出原文，请核对原页截图。");
  }
  // The old editor pre-filled an empty excerpt with card.note. Retain any text
  // added by the author while excluding the original note, even after editing.
  const note=card.note?.replace(/\r\n?/g,"\n").trim();
  const scrub=!original?.trim() && note && excerpt.replace(/\r\n?/g,"\n").includes(note);
  return {text:scrub ? excerpt.replace(/\r\n?/g,"\n").replaceAll(note,"【个人备注已略去】") : excerpt,scrub};
}

export function sourceClipText(card,format="md",excerpt) {
  excerpt=clipBody(card,excerpt).text;
  if (hasPrivateSetting(excerpt)) throw Error("摘录"+privacyMessage);
  const source = "摘录自 " + clipSource(card);
  if (format==="tex") return ["\\begin{quote}",escapeTeX(excerpt),"\\par " + escapeTeX(source),"\\end{quote}"].join("\n");
  if (format==="md") return markdown(excerpt).replace(/^/gm,"> ") + "\n>\n> " + markdown(source);
  return excerpt + "\n" + source;
}

const validKey = value => /^[A-Za-z][A-Za-z0-9_.:-]{0,127}$/.test(value || "");
const entryTypes = new Set(["article","inproceedings","book"]);

function bibliographyFields(citation) {
  const e=citation.entry || {};
  const authors=Array.isArray(e.authors) ? e.authors.map(flat).filter(Boolean) : [];
  const year=/^[1-9]\d{3}$/.test(e.year) ? String(e.year) : "";
  const fields={title:flat(e.title),authors,year,venue:flat(e.venue),doi:flat(e.doi),arxiv_id:flat(e.arxiv_id)};
  const missing=[];
  if (!fields.title) missing.push("题名");
  if (!authors.length) missing.push("作者");
  if (!year) missing.push("年份");
  if (!entryTypes.has(e.type)) missing.push("出版类型");
  if (!fields.venue && entryTypes.has(e.type)) missing.push("出处");
  return {...fields,type:missing.length ? "misc" : e.type,missing};
}

function bibEntry(key,e) {
  if ([e.title,e.venue,...e.authors,e.doi,e.arxiv_id].some(hasPrivateSetting)) return "";
  const venueName={article:"journal",inproceedings:"booktitle",book:"publisher",misc:"howpublished"}[e.type];
  const fields=[
    ["title",e.title && "{"+escapeTeX(e.title)+"}"],
    ["author",e.authors.map(a=>/\sand\s/i.test(a) ? "{"+escapeTeX(a)+"}" : escapeTeX(a)).join(" and ")],
    ["year",e.year],[venueName,escapeTeX(e.venue)],["doi",escapeTeX(e.doi)],
    ["eprint",escapeTeX(e.arxiv_id)],["archivePrefix",e.arxiv_id && "arXiv"],
  ].filter(([,value])=>value);
  if (!validKey(key) || !(e.title || e.doi || e.arxiv_id)) return "";
  return "@"+e.type+"{"+key+",\n"+fields.map(([name,value])=>"  "+name+" = {"+value+"}").join(",\n")+"\n}";
}

export function bibTeX(citation) {
  const bib=bibEntry(citation.citekey,bibliographyFields(citation));
  if (!bib) throw Error("请先核对引用键，并填写题名、DOI 或 arXiv 编号。");
  return bib;
}
export {bibTeX as bibtex};

function table(block,tex) {
  const rows=[block.columns,...block.cells];
  if (!tex) {
    const out=rows.map(row=>"| "+row.map(value=>markdown(flat(value))).join(" | ")+" |");
    out.splice(1,0,"| "+"--- | ".repeat(block.columns.length));
    return out.join("\n");
  }
  return ["\\begin{center}\\resizebox{\\linewidth}{!}{%",
    "\\begin{tabular}{"+"l".repeat(block.columns.length)+"}\\hline",
    ...rows.map((row,i)=>row.map(x=>escapeTeX(flat(x))).join(" & ")+" \\\\"+(i===0 ? " \\hline" : "")),
    "\\hline\\end{tabular}}\\end{center}"].join("\n");
}

// Section boundaries match the editor's flat list. The offsets remain absolute for error messages.
function selectedBlocks(scope,blocks) {
  if (scope==="full" || scope==="fragment") return {start:0,end:blocks.length};
  const start=scope?.index;
  if (!Number.isInteger(start) || !blocks[start]) throw Error("未找到选中内容，请重新打开导出面板。");
  if (scope.type==="item") return {start,end:start+1};
  if (scope.type!=="section" || blocks[start].kind!=="heading") throw Error("所选位置不是章节标题。");
  let end=start+1;
  while (end<blocks.length && (blocks[end].kind!=="heading" || blocks[end].level>blocks[start].level)) end++;
  return {start,end};
}

const materialNames = {heading:"标题",chart:"花瓣图",figure_layout:"插图",reference:"摘录",citation:"引用",
  experiment_table:"实验表",experiment_note:"实验说明",formula:"公式",experiment_idea:"旧实验思路",
  outline:"引言结构",paper_outline:"全文结构",text:"正文"};

function locatedBlocks(scope,blocks) {
  const {start,end}=selectedBlocks(scope,blocks);
  let section="正文";
  const result=[];
  for (let i=0;i<end;i++) {
    const b=blocks[i];
    if (b.kind==="heading") section=safeLabel(flat(b.title)) || "未命名章节";
    if (i<start) continue;
    const where=section+" · 第 "+(i+1)+" 块 · "+(materialNames[b.kind] || "未知内容");
    result.push({block:b,index:i,where,section});
  }
  return result;
}

function citations(items,warnings,errors) {
  const entries=new Map(),byId=new Map(),invalid=new Set();
  for (const {block:b,where} of items) {
    if (b.kind!=="citation") continue;
    const id=b.paper_id,key=b.citekey,e=bibliographyFields(b);
    const bib=bibEntry(key,e);
    if (!bib || !id) {
      invalid.add(key);
      errors.push(where+" 的引用键或题录不完整，请补充论文标识及题名、DOI 或 arXiv 编号。");
      continue;
    }
    const previous=entries.get(key);
    if ((previous && (previous.id!==id || previous.bib!==bib)) || (byId.has(id) && byId.get(id)!==key)) {
      invalid.add(key);
      if (byId.has(id)) invalid.add(byId.get(id));
      errors.push(where+" 的题录快照冲突，请核对 "+key+"。");
      continue;
    }
    if (previous) continue;
    byId.set(id,key);
    entries.set(key,{key,id,bib,e});
    if (e.missing.length) warnings.push(where+" 的 "+key+" 使用 @misc，请核对"+e.missing.join("、")+"。");
  }
  for (const key of invalid) entries.delete(key);
  return entries;
}

function mdReference({key,e}) {
  const label=[e.authors.join(", "),e.title,e.venue,e.year,e.doi && "DOI "+e.doi,e.arxiv_id && "arXiv "+e.arxiv_id]
    .filter(Boolean).join(" · ");
  return "- [@"+key+"] "+markdown(label);
}

function versionLabel(exp) {
  return exp.source==="run" ? "运行 "+(exp.run_id || exp.experiment_id)+" · 快照 "+exp.version
    : "第 "+exp.version+" 版";
}

function sourceRecords(items,warnings) {
  const records=[],versions=new Map();
  for (const {block:b,where} of items) {
    const exp=b.experiment || (b.experiment_id ? b : null);
    const src=b.kind==="heading" ? b.source : b.card;
    const manual=[b.customized && "文字手改",exp?.modified && "数据手改",
      Object.keys(b.edits || {}).length && "图层手改"].filter(Boolean).join("、");
    if (exp) {
      const list=versions.get(exp.experiment_id) || [];
      list.push({version:exp.version,label:where+" · "+safeLabel(versionLabel(exp))+(manual ? " · "+manual : "")});
      versions.set(exp.experiment_id,list);
    }
    if (!exp && !src && b.kind!=="citation") continue;
    const refs=src?.sources?.length ? src.sources : [src || {}];
    for (const ref of refs) {
      const page=ref.page || src?.page;
      const paper=ref.paper_id || src?.paper_id || b.paper_id;
      const material=src?.material_id || src?.id;
      records.push([where, ref.paper_name || src?.paper_name, paper, page && "第 "+page+" 页",
        ref.block_id || src?.block_id, material && "素材 "+material,b.kind==="citation" && b.citekey,
        exp?.experiment_id,exp && versionLabel(exp),exp?.metric,manual || (exp && "未标记手改")]
        .filter(Boolean).map(x=>markdown(flat(safeLabel(x)))).join(" · "));
    }
  }
  const mixed=[];
  for (const [id,rows] of versions) {
    if (new Set(rows.map(r=>r.version)).size<2) continue;
    mixed.push("实验 "+safeLabel(id)+" 混用版本，保留稿内快照\n"+rows.map(r=>r.label).join("\n"));
  }
  warnings.push(...mixed);
  return {sources:records.map(x=>"- "+x).join("\n"),mixed};
}

function formatDocument(title,body,tex,packages,entries) {
  if (!tex) return ["# "+markdown(title),body,entries.size && "## 参考文献",
    [...entries.values()].map(mdReference).join("\n")].filter(Boolean).join("\n\n");
  const document=["\\documentclass[UTF8]{ctexart}", ...[...packages].map(name=>"\\usepackage{"+name+"}"),
    "\\title{"+escapeTeX(title)+"}","\\date{}","\\begin{document}","\\maketitle","",body];
  if (entries.size) document.push("","\\bibliographystyle{plain}","\\bibliography{references}");
  document.push("","\\end{document}");
  return document.join("\n");
}

const captionOf = block => block.edits?.title?.text ?? block.spec?.title ?? block.card?.title ?? "插图";

function containsPrivateData(block) {
  switch (block.kind) {
    case "text":
    case "experiment_note": return hasPrivateSetting(block.text);
    case "heading": return hasPrivateSetting(block.title);
    case "reference": return hasPrivateSetting(clipBody(block.card,block.content.text).text);
    case "experiment_table":
      return hasPrivateSetting(block.name) || block.columns.some(hasPrivateSetting) ||
        block.cells.some(row=>row.some(hasPrivateSetting));
    case "outline":
    case "paper_outline": return block.content.steps.some(step=>hasPrivateSetting(step.heading) || hasPrivateSetting(step.prompt));
    case "experiment_idea": {
      const c=block.content;
      return [c.question,c.results,...c.controls,...c.metrics,...c.comparisons.flatMap(x=>[x.variant,x.change,x.measure])].some(hasPrivateSetting);
    }
    case "chart":
    case "figure_layout":
      return privateFigure(block.svg,captionOf(block)) || hasPrivateSetting(block.spec?.csv) ||
        Object.values(block.edits || {}).some(edit=>hasPrivateSetting(edit?.text));
    default: return false;
  }
}

// New blocks carry hints separately. A legacy prompt may contain the author's actual writing.
export function serialize(scope,format,snapshot,{failures=new Map(),topic="",asDocument=false}={}) {
  if (!["md","tex"].includes(format)) throw Error("请选择 Markdown 或 LaTeX。");
  const full=scope==="full" || asDocument,tex=format==="tex",clean=tex ? escapeTeX : markdown;
  const items=locatedBlocks(scope,snapshot.blocks),warnings=[],errors=[];
  const {sources,mixed}=sourceRecords(items,warnings);
  const entries=citations(items,warnings,errors);
  const cited=new Set([...entries.values()].map(row=>row.id));
  const title=safeLabel(flat(snapshot.title)) || "未命名论文";
  if (hasPrivateSetting(snapshot.title) || hasPrivateSetting(topic)) errors.push("论文标题"+privacyMessage);
  topic=safeLabel(topic);
  const parts=[],figures=[],formulas=[],packages=new Set();
  let paragraph="";
  const flush=()=>{
    if (paragraph.trim()) parts.push(paragraph);
    paragraph="";
  };
  if (topic) parts.push(tex ? "\\section*{"+clean(flat(topic))+"}" : "# "+clean(flat(topic)));
  for (const {block:b,index,where} of items) {
    const inline=b.kind==="text" || b.kind==="citation" || (b.kind==="formula" && !b.display);
    if (!inline) flush();
    if (["reference","figure_layout"].includes(b.kind) && !cited.has(b.card?.paper_id)) {
      warnings.push(where+" 尚无对应的正式引用，请核对出处。");
    }
    if (failures.has(index) || containsPrivateData(b)) {
      const reason=safeLabel(failures.get(index)) || privacyMessage;
      errors.push(where+" · "+reason);
      const marker=clean("【待补"+materialNames[b.kind]+" · "+reason+"】");
      if (inline) paragraph+=marker;
      else parts.push(marker);
      continue;
    }
    switch (b.kind) {
      case "text":
        paragraph+=clean(b.text);
        break;
      case "citation":
        paragraph+=entries.has(b.citekey) ? (tex ? "\\cite{"+b.citekey+"}" : "[@"+b.citekey+"]")
          : clean("【待补引用 · "+(safeLabel(b.paper_id) || "未识别文献")+"】");
        break;
      case "formula": {
        let latex;
        try {
          validateFormula(b.latex);
          latex=b.latex.trim();
        } catch {
          errors.push(where+" 请修改数学表达式。");
          const mark="【待补公式】";
          if (b.display) parts.push(mark);
          else paragraph+=mark;
          break;
        }
        packages.add("amsmath");
        packages.add("amssymb");
        formulas.push({index,latex,display:b.display});
        if (b.display) parts.push(tex ? "\\[\n"+latex+"\n\\]" : "$$\n"+latex+"\n$$");
        else paragraph+="$"+latex+"$";
        break;
      }
      case "heading":
        parts.push(heading(b.title,b.level,tex,full || !!topic));
        break;
      case "experiment_note":
        parts.push(clean(b.text));
        break;
      case "experiment_table":
        packages.add("graphicx");
        if (b.name) parts.push(clean(b.name));
        parts.push(table(b,tex));
        break;
      case "outline":
      case "paper_outline":
        for (const step of b.content.steps) parts.push(heading(step.heading,step.level,tex,full),clean(step.prompt));
        break;
      case "reference":
        if (clipBody(b.card,b.content.text).scrub) warnings.push(where+" 已滤除旧稿带入的个人备注，请核对摘录。");
        parts.push(sourceClipText(b.card,format,b.content.text));
        break;
      case "experiment_idea": {
        const c=b.content;
        parts.push(...[c.question,...c.comparisons.map(x=>[x.variant,x.change,x.measure].join(" · ")),
          ...c.controls,...c.metrics,c.results].filter(Boolean).map(clean));
        break;
      }
      case "figure_layout":
      case "chart": {
        const caption=captionOf(b);
        packages.add("graphicx");
        figures.push({index,path:figurePath(figures.length+1),where,caption});
        parts.push(figureSnippet(caption,format,figures.length));
        break;
      }
      default: throw Error(where+" 无法识别，请检查草稿。");
    }
  }
  flush();
  const body=parts.filter(Boolean).join("\n\n");
  const text=full ? formatDocument(title,body,tex,packages,entries)+"\n" : body;
  const bib=[...entries.values()].map(row=>row.bib).join("\n\n");
  return {text,body,title,figures,formulas,bib,keys:[...entries.keys()],sources,mixed,warnings,errors,packages:[...packages]};
}

export function serializeBlocks(blocks,format="md",options={}) {
  const result=serialize("fragment",format,{blocks},{topic:options.title});
  if (result.errors.length) throw Error(result.errors.join("\n"));
  return result.body;
}
